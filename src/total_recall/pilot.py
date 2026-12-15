"""The pilot report: six numbers that say whether Total Recall is working for a squad (docs/ARCHITECTURE.md, "How we know it works").

    decisions     how long decisions wait for a person (median hours)
    throughput    cards closed per day
    first_try     the share of closed work that passed first time: no give-back, no lease run out, not reopened (the trust ladder's "pass")
    struggled     cards given back or reopened
    inbox_minutes the minutes a day each person spends in the inbox (median over person-days with any)
    join_minutes  from an invitation to that person's agent's first claim (median)

Everything comes from what the board already records (the timeline, the ledger, the people table), plus a light heartbeat the board
sends while a person has the inbox open (``note_presence``: at most one write a minute per person). Read only otherwise.
"""
from __future__ import annotations

import json
import re
import sqlite3
import statistics
import time
from collections import defaultdict
from typing import Any

from . import task_events, task_trust

_CLAIM = re.compile(r"^(?:Claimed|Started) by \*\*([^*]+)\*\*")


def _presence(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS board_presence (person TEXT NOT NULL, day TEXT NOT NULL, minutes INTEGER NOT NULL, "
                 "last REAL NOT NULL, PRIMARY KEY (person, day))")


def note_presence(db_path: str, person: str, now: float | None = None) -> int:
    """Count one more minute of inbox time for a person today, at most once a minute. Returns today's minutes."""
    now = time.time() if now is None else now
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    person = (person or "someone")[:80]
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        _presence(conn)
        row = conn.execute("SELECT minutes, last FROM board_presence WHERE person = ? AND day = ?", (person, day)).fetchone()
        if row and now - row[1] < 55:
            return row[0]
        minutes = (row[0] if row else 0) + 1
        conn.execute("INSERT INTO board_presence(person, day, minutes, last) VALUES (?,?,?,?) "
                     "ON CONFLICT(person, day) DO UPDATE SET minutes = excluded.minutes, last = excluded.last", (person, day, minutes, now))
        conn.commit()
        return minutes
    finally:
        conn.close()


def _median(xs: list[float]) -> float | None:
    xs = [x for x in xs if x is not None and x >= 0]
    return statistics.median(xs) if xs else None


def report(db_path: str, project: str | None = None, since: float | None = None, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    since = now - 14 * 86400 if since is None else since
    days = max(1.0, (now - since) / 86400)
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        cards: dict[str, dict[str, Any]] = {}
        for cid, title, status, created, meta_json in conn.execute("SELECT id, title, status, created_at, metadata_json FROM tasks"):
            try:
                meta = json.loads(meta_json or "{}")
            except ValueError:
                meta = {}
            if not isinstance(meta, dict) or (project and meta.get("project") != project):
                continue
            cards[cid] = {"title": title or "", "status": status, "created": created or 0, "meta": meta}
        claims_by_name: dict[str, float] = {}
        try:
            for tid, at, kind, body in conn.execute("SELECT task_id, at, kind, body FROM task_comments ORDER BY at"):
                m = _CLAIM.match(body or "") if kind == "event" and tid in cards else None
                if m:
                    who = re.search(r"\(([^()]+)\)\s*$", m.group(1))      # "claude (Maya)": the person behind the agent
                    if who:
                        claims_by_name.setdefault(who.group(1).strip().lower(), at)
        except sqlite3.Error:
            pass
        people = []
        try:
            people = conn.execute("SELECT name, created_at FROM board_people").fetchall()
        except sqlite3.Error:
            pass
        presence = []
        try:
            _presence(conn)
            presence = [m for (m,) in conn.execute("SELECT minutes FROM board_presence WHERE day >= ?",
                                                   (time.strftime("%Y-%m-%d", time.localtime(since)),))]
        except sqlite3.Error:
            pass
    finally:
        conn.close()

    # decisions and throughput, from the cards themselves
    waits, closed = [], 0
    for c in cards.values():
        d = c["meta"].get("decision")
        if isinstance(d, dict) and d.get("at") and float(d["at"]) >= since:
            waits.append((float(d["at"]) - c["created"]) / 3600)
    # first try, struggles: the trust ladder's outcomes from the ledger
    events = [e for e in task_events.list_(db_path, limit=10_000) if e["at"] >= since]
    work = {cid: c for cid, c in cards.items() if c["meta"].get("kind") not in ("decide", "you", "map", "prompt")}
    tally: dict[str, int] = defaultdict(int)
    for outs in task_trust.outcomes(work, events).values():
        for _, outcome, _ in outs:
            tally[outcome] += 1
    closed = tally["pass"] + tally["struggle"]
    attempts = closed + tally["escape"]
    joins = [(claims_by_name[n.lower()] - made) / 60 for n, made in people if n and n.lower() in claims_by_name and claims_by_name[n.lower()] >= made]
    med = _median(waits)
    return {
        "project": project, "since": since, "until": now, "days": round(days, 1),
        "decisions": {"median_wait_hours": round(med, 1) if med is not None else None, "answered": len(waits), "target_hours": 4},
        "throughput": {"closed": closed, "per_day": round(closed / days, 1), "target": "up on the period before"},
        "first_try": {"rate": round(tally["pass"] / attempts, 2) if attempts else None, "passed": tally["pass"], "of": attempts, "target": 0.6},
        "struggled": {"given_back_or_reopened": tally["struggle"] + tally["escape"] + tally["fail"], "reopened": tally["escape"]},
        "inbox_minutes": {"median_per_person_day": _median(presence), "person_days": len(presence), "target": 15},
        "join_minutes": {"median": round(_median(joins), 1) if joins else None, "people": len(joins), "target": 10},
    }
