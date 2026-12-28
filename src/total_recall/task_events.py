"""The ledger: one append-only table of everything that happened to the backlog, by whom, in order.

Comments are for people; this is for the record. Every state change in the Hive writes one row here, in the same transaction as
the change it records, so the ledger and the cards cannot disagree. loopd, the runner and the night shift post their own lines
through ``POST /api/events``. Insights, the trust ladder and an audit export read it.

    events(id, at, actor, card, kind, data)      kind: created · status · claimed · released · lease_expired · priority · edited ·
                                                 meta · comment · decided · deleted · redacted · joined · join_undone, plus any 'source.action' from a tool
                                                 (loopd.start)
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any

from . import who

_KIND = re.compile(r"^[a-z][a-z0-9_.-]{1,60}$")


def ensure(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, actor TEXT NOT NULL, "
                 "card TEXT, kind TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}')")
    conn.execute("CREATE INDEX IF NOT EXISTS events_card ON events(card, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS events_kind ON events(kind, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS events_at ON events(at)")   # a week of it, for the leaderboard (leaders.py)
    who.add_column(conn, "events")


def record(conn: sqlite3.Connection, kind: str, card: str | None = None, actor: str = "hive", data: dict[str, Any] | None = None,
           at: float | None = None) -> None:
    """Append one row on this connection; the caller's commit makes it durable with the change it records."""
    if not _KIND.match(kind or ""):
        raise ValueError("an event kind is lower case letters, digits, '.', '_' or '-', 2 to 61 characters")
    ensure(conn)
    conn.execute("INSERT INTO events(at, actor, card, kind, data, who) VALUES (?,?,?,?,?,?)",
                 (time.time() if at is None else at, str(actor or "hive")[:80], card, kind, json.dumps(data or {}, sort_keys=True)[:4000],
                  who.stamp()))


def changes(before: dict[str, Any], after: dict[str, Any], status_from: str | None, status_to: str | None,
            prio_from: int | None, prio_to: int | None, text_changed: bool) -> list[tuple[str, dict[str, Any]]]:
    """The events one card update is made of, in a fixed order."""
    out: list[tuple[str, dict[str, Any]]] = []
    if before.get("claimed_by") != after.get("claimed_by") and after.get("claimed_by"):
        out.append(("claimed", {"by": after.get("claimed_by"), "lease_expires": after.get("lease_expires")}))
    if after.get("released") and after.get("released") != before.get("released"):
        r = after["released"] if isinstance(after["released"], dict) else {}
        out.append(("lease_expired" if r.get("reason") == "the lease ran out" else "released", {"by": r.get("by"), "reason": r.get("reason")}))
    if status_to is not None and status_to != status_from:
        out.append(("status", {"from": status_from, "to": status_to}))
    if prio_to is not None and prio_to != prio_from:
        out.append(("priority", {"from": prio_from, "to": prio_to}))
    if text_changed:
        out.append(("edited", {}))
    skip = {"claimed_by", "claimed_at", "lease_expires", "released"}
    keys = sorted(k for k in set(before) | set(after) if k not in skip and before.get(k) != after.get(k))
    if keys:
        out.append(("meta", {"keys": keys}))
    return out


def list_(db_path: str, card: str | None = None, kind: str | None = None, since_id: int = 0, limit: int = 500) -> list[dict[str, Any]]:
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        ensure(conn)
        where, args = ["id > ?"], [since_id]
        if card:
            where.append("card = ?")
            args.append(card)
        if kind:
            where.append("(kind = ? OR kind LIKE ?)")
            args += [kind, kind + ".%"]
        rows = conn.execute(f"SELECT id, at, actor, card, kind, data, who FROM events WHERE {' AND '.join(where)} ORDER BY id LIMIT ?",
                            (*args, max(1, min(limit, 10_000)))).fetchall()
        names = who.Names(conn)
    finally:
        conn.close()
    return [{"id": r[0], "at": r[1], "actor": r[2], "card": r[3], "kind": r[4], "data": json.loads(r[5] or "{}"),
             "who": who.line(r[6], r[2], names)} for r in rows]


def post(db_path: str, kind: str, card: str | None, actor: str, data: dict[str, Any] | None) -> dict[str, Any]:
    """A line from a tool (loopd, the runner, the night shift). Its kind must say where it came from: 'source.action'."""
    if "." not in (kind or ""):
        raise ValueError("a posted event's kind names its source: 'loopd.start', 'runner.attempt', 'nightshift.night'")
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        if card and conn.execute("SELECT 1 FROM tasks WHERE id = ?", (card,)).fetchone() is None:
            raise ValueError("no such card")
        record(conn, kind, card, actor, data)
        conn.commit()
        rid = conn.execute("SELECT max(id) FROM events").fetchone()[0]
    finally:
        conn.close()
    return {"id": rid, "kind": kind, "card": card}


_MOVED = re.compile(r"^Moved to \*\*([a-z-]+)\*\*")
_CLAIMED = re.compile(r"^(?:Claimed|Started) by \*\*([^*]+)\*\*")


def backfill(db_path: str) -> int:
    """Once, when the ledger is empty: rebuild it from what the timeline already says (created, claimed, moved, given back, decided),
    each row marked backfilled. Returns the rows written; 0 when the ledger already has rows or there is nothing to read."""
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        ensure(conn)
        if conn.execute("SELECT 1 FROM events LIMIT 1").fetchone():
            return 0
        try:
            tasks = conn.execute("SELECT id, created_at, metadata_json FROM tasks").fetchall()
        except sqlite3.OperationalError:
            return 0
        rows: list[tuple] = []
        status: dict[str, str] = {}
        for tid, created, meta_json in tasks:
            try:
                meta = json.loads(meta_json or "{}")
            except ValueError:
                meta = {}
            rows.append((created or 0, str(meta.get("created_by") or "api"), tid, "created", {"project": meta.get("project"), "backfilled": True}))
            d = meta.get("decision")
            if isinstance(d, dict) and d.get("at"):
                rows.append((float(d["at"]), str(d.get("by") or "person"), tid, "decided", {"choice": d.get("choice"), "label": d.get("label"), "backfilled": True}))
        try:
            notes = conn.execute("SELECT task_id, at, author, kind, body FROM task_comments ORDER BY at").fetchall()
        except sqlite3.OperationalError:
            notes = []
        for tid, at, author, kind, body in notes:
            body = body or ""
            m = _MOVED.match(body) if kind == "event" else None
            c = _CLAIMED.match(body) if kind == "event" else None
            if c:
                rows.append((at, c.group(1), tid, "claimed", {"backfilled": True}))
                rows.append((at, "hive", tid, "status", {"from": status.get(tid, "todo"), "to": "in-progress", "backfilled": True}))
                status[tid] = "in-progress"
            elif m:
                rows.append((at, author or "hive", tid, "status", {"from": status.get(tid, "todo"), "to": m.group(1), "backfilled": True}))
                status[tid] = m.group(1)
            elif kind == "question" and body.startswith("**Given back.**"):
                rows.append((at, author or "agent", tid, "released", {"reason": body[15:120].strip(), "backfilled": True}))
                status[tid] = "todo"
            elif kind != "event":
                rows.append((at, author or "api", tid, "comment", {"kind": kind, "backfilled": True}))
        rows.sort(key=lambda r: r[0])
        conn.executemany("INSERT INTO events(at, actor, card, kind, data) VALUES (?,?,?,?,?)",
                         [(r[0], r[1][:80], r[2], r[3], json.dumps(r[4], sort_keys=True)) for r in rows])
        conn.commit()
        return len(rows)
    finally:
        conn.close()
