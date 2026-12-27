"""Many cards changed at once, with a dry run, a reason on every card, and an undo.

Two things come this way, and nothing else:

* **changes**: a list of ``{id, status?, priority?, metadata?, reason}``, for a triage of a whole backlog. A decision or a person
  step is never closed here (they are a person's), a request from another team neither, and a card somebody holds is left alone.
* **an attribution**: an admin says that the cards from one import, made up to a date, are a person's. The date is needed: a later
  import belongs to nobody until someone says so again. A card whose own record already names a person is never changed.

Without ``apply`` nothing is written: the answer says what would change and what would be left out, and why. Applied, it is one
batch in one transaction: all of it or none. ``undo`` puts each card back unless somebody changed that same field since; those stay
as they are and are named. Card text is never touched. Tables ``bulk_batches`` and ``bulk_items`` hold what each card was before.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from . import task_events, task_notes, task_ops, who

MAX = 5000
STATUSES = ("todo", "done", "rejected")          # a bulk change never claims a card or hands one in
# Fields with rules of their own (a claim, a decision, a request, a signed prompt, the board a card is on) are not for bulk.
CLOSED_KEYS = {"claimed_by", "claimed_at", "lease_expires", "released", "kind", "options", "recommended", "decision", "request", "project",
               "trashed", "created_by", "accept_cmd", "for"}


class BulkError(ValueError):
    """The batch was refused; the message says why."""


def _db(db_path: str) -> sqlite3.Connection:
    task_notes._conn(db_path).close()            # the timeline's table and its columns, before a transaction needs them
    conn = sqlite3.connect(db_path, timeout=15)
    conn.execute("CREATE TABLE IF NOT EXISTS bulk_batches (id TEXT PRIMARY KEY, at REAL NOT NULL, kind TEXT NOT NULL, by TEXT NOT NULL, "
                 "reason TEXT NOT NULL, cards INTEGER NOT NULL, undone_at REAL, undone_by TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS bulk_items (batch TEXT NOT NULL, card TEXT NOT NULL, before TEXT NOT NULL, after TEXT NOT NULL, "
                 "PRIMARY KEY (batch, card))")
    task_events.ensure(conn)
    who.ensure(conn)
    conn.commit()
    return conn


def _reason(value: Any) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        raise BulkError("say why: a reason is written on every card this changes")
    return text[:1000]


def _open(conn: sqlite3.Connection, kind: str, by: str, reason: str, cards: int) -> str:
    batch = uuid.uuid4().hex[:12]
    conn.execute("INSERT INTO bulk_batches(id, at, kind, by, reason, cards) VALUES (?,?,?,?,?,?)", (batch, time.time(), kind, by[:80], reason, cards))
    return batch


def _held(card: Mapping[str, Any]) -> bool:
    m = card["metadata"]
    return card["status"] == "in-progress" and bool(m.get("claimed_by")) and (who._num(m.get("lease_expires")) or 0) > time.time()


def _plan(conn: sqlite3.Connection, change: Any) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """(the change as it would be written, or None; the row that says so)."""
    if not isinstance(change, dict):
        return None, {"id": "", "left_out": "each change is an object with an id"}
    ref = str(change.get("id") or "")
    try:
        full = task_ops.resolve_id(conn, ref)
    except task_ops.Ambiguous as exc:
        return None, {"id": ref, "left_out": str(exc)}
    card = task_ops.get(conn, full) if full else None
    if card is None:
        return None, {"id": ref, "left_out": "no such card"}
    m, row = card["metadata"], {"id": card["id"], "title": card["title"]}

    def no(why: str) -> tuple[None, dict[str, Any]]:
        return None, {**row, "left_out": why}
    extra = set(change) - {"id", "status", "priority", "metadata", "reason"}
    if extra:
        return no(f"a bulk change sets status, priority and metadata, not {', '.join(sorted(extra))}")
    status, prio, meta = change.get("status"), change.get("priority"), change.get("metadata") or {}
    if status is not None and status not in STATUSES:
        return no(f"status is one of {', '.join(STATUSES)}")
    if prio is not None and (isinstance(prio, bool) or not isinstance(prio, int) or prio < 1):
        return no("priority is a whole number from 1 (lower is sooner)")
    if not isinstance(meta, dict):
        return no("metadata is an object")
    if CLOSED_KEYS & set(meta):
        return no(f"{', '.join(sorted(CLOSED_KEYS & set(meta)))} cannot be changed in bulk")
    if _held(card):
        return no(f"held by {m['claimed_by']}: it is theirs until they give it back")
    if status in ("done", "rejected") and status != card["status"]:
        if m.get("kind") in ("decide", "you", "person", "prompt") or card["title"].startswith("DECIDE"):
            return no("a decision or a person step is a person's to close")
        if isinstance(m.get("request"), dict):
            return no("a request from another team is closed by hand: they are told")
    meta = task_ops.clean_metadata(conn, dict(meta))
    after: dict[str, Any] = {"metadata": {k: v for k, v in meta.items() if m.get(k) != v}}
    if status is not None and status != card["status"]:
        after["status"] = status
    if prio is not None and prio != card["priority"]:
        after["priority"] = prio
    if not after["metadata"] and len(after) == 1:
        return no("nothing would change")
    before = {k: card[k] for k in after if k != "metadata"}
    if status == "rejected" and "status" in after:      # as Trash does, so Restore on the card works too
        after["metadata"]["trashed"] = {"by": "bulk", "at": time.time(), "from": card["status"], "reason": str(change.get("reason") or "")[:200]}
    if "status" in after and m.get("lease_expires") is not None:
        after["metadata"]["lease_expires"] = None       # a lease that ran out ends with the move
    before["metadata"] = {k: m.get(k) for k in after["metadata"]}
    shown = {k: {"from": before[k], "to": after[k]} for k in after if k != "metadata"}
    keys = [k for k in after["metadata"] if k not in ("trashed", "lease_expires")]
    return {"id": card["id"], "before": before, "after": after, "reason": " ".join(str(change.get("reason") or "").split())[:1000]}, {
        **row, "change": {**shown, **({"metadata": keys} if keys else {})}}


def _write(conn: sqlite3.Connection, card: str, fields: Mapping[str, Any], by: str) -> None:
    task_ops.update(conn, card, status=fields.get("status"), priority=fields.get("priority"), metadata=fields.get("metadata") or None,
                    editor=by, commit=False)


def changes(db_path: str, items: Any, reason: str, by: str, apply: bool = False) -> dict[str, Any]:
    """Plan a list of changes, and with ``apply`` write them as one batch."""
    if not isinstance(items, list) or not items:
        raise BulkError("changes is a list of {id, status?, priority?, metadata?, reason}")
    if len(items) > MAX:
        raise BulkError(f"at most {MAX} cards in one batch")
    reason = _reason(reason)
    conn = _db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        plans, rows, seen = [], [], set()
        for item in items:
            plan, row = _plan(conn, item)
            if plan and plan["id"] in seen:
                plan, row = None, {**{k: row[k] for k in ("id", "title")}, "left_out": "named twice: the first one counts"}
            if plan:
                seen.add(plan["id"])
                plans.append(plan)
            rows.append(row)
        batch = None
        if apply and plans:
            batch, now = _open(conn, "changes", by, reason, len(plans)), time.time()
            for p in plans:
                _write(conn, p["id"], p["after"], by)
                conn.execute("INSERT INTO bulk_items VALUES (?,?,?,?)", (batch, p["id"], json.dumps(p["before"]), json.dumps(p["after"])))
                moved = f" Moved to **{p['after']['status']}**." if "status" in p["after"] else ""
                task_notes.add_event(conn, p["id"], f"**Changed in bulk** ({batch}).{moved} {p['reason'] or reason}", by, now)
            conn.commit()
        else:
            conn.rollback()
        return _answer(rows, batch, bool(batch))
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _answer(rows: list[dict[str, Any]], batch: str | None, applied: bool, **more: Any) -> dict[str, Any]:
    left = [r for r in rows if "left_out" in r]
    return {"applied": applied, "batch": batch, "count": len(rows) - len(left), "cards": [r for r in rows if "left_out" not in r], "left_out": left, **more}


def until_ts(value: Any) -> float:
    """The last moment that counts: the end of a day in UTC (2026-12-24), or a moment (2026-12-24T13:00:00Z; no zone means UTC)."""
    text = str(value or "").strip()
    try:
        day = bool(re.fullmatch(r"\d{4}-\d\d-\d\d", text))
        at = datetime.fromisoformat(re.sub(r"[zZ]$", "+00:00", text))
        at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
        return (at + timedelta(days=1)).timestamp() - 1e-3 if day else at.timestamp()
    except ValueError:
        raise BulkError("until is needed, as a date (2026-12-24): a later import is not this person's until someone says so") from None


def attribute(db_path: str, source: str, until: Any, person: str, reason: str, by: str, apply: bool = False) -> dict[str, Any]:
    """An admin says whose the cards of one import are. ``source`` is the importer's name without its "-sync" (``trello``).
    The answer also counts the cards that only carry a link to that source: they were made here, so they are not the import's."""
    source, reason, end = str(source or "").strip().lower(), _reason(reason), until_ts(until)
    if not source:
        raise BulkError("say which import: source=trello")
    if end > time.time() + 86400:
        raise BulkError("until is in the future: a later import is not this person's until someone says so")
    name, key = who._stated_person(db_path, person)
    if not name:
        raise BulkError("say whose they are: a name, or the login of someone on the People page")
    conn = _db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        names, rows, plans, linked, later = who.Names(conn), [], [], 0, 0
        for card, title, created, raw in conn.execute("SELECT id, title, created_at, metadata_json FROM tasks").fetchall():
            m = json.loads(raw or "{}")
            if who.source_of(m.get("created_by")) != source:
                linked += bool(m.get(f"{source}_id"))
                continue
            if created > end:
                later += 1
                continue
            row, was = {"id": card, "title": title}, who.read(conn, card, "made")
            already = who.face(was, names, source).get("person") if was else None
            if already:
                rows.append({**row, "left_out": f"its record already names {already}"})
                continue
            rows.append({**row, "change": {"person": {"from": None, "to": name}}})
            plans.append((card, was))
        batch = None
        if apply and plans:
            batch, now = _open(conn, "attribution", by, reason, len(plans)), time.time()
            new = {"person": name, "pid": key, "ai": "", "agent": f"{source}-sync", "basis": who.ADMIN_SAID, "hand": False, "note": reason, "at": now}
            for card, was in plans:
                who.write(conn, card, "made", new)
                conn.execute("INSERT INTO bulk_items VALUES (?,?,?,?)", (batch, card, json.dumps(was), json.dumps(new)))
                task_notes.add_event(conn, card, f"**{name}'s card**, imported from {source.title()}: an admin said so ({batch}). {reason}", by, now)
                task_events.record(conn, "attributed", card, by, {"person": name, "source": source, "batch": batch}, at=now)
            conn.commit()
        else:
            conn.rollback()
        return _answer(rows, batch, bool(batch), person=name, on_people_page=bool(key), imported_later=later, only_linked=linked)
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def batches(db_path: str, limit: int = 50) -> list[dict[str, Any]]:
    conn = _db(db_path)
    try:
        rows = conn.execute("SELECT id, at, kind, by, reason, cards, undone_at, undone_by FROM bulk_batches ORDER BY at DESC LIMIT ?", (limit,))
        return [dict(zip(("id", "at", "kind", "by", "reason", "cards", "undone_at", "undone_by"), r)) for r in rows]
    finally:
        conn.close()


def undo(db_path: str, batch: str, by: str) -> dict[str, Any]:
    """Put a batch's cards back. A field somebody changed since stays as it is, and its card is named in ``left_out``."""
    conn = _db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        b = conn.execute("SELECT kind, undone_at FROM bulk_batches WHERE id = ?", (batch,)).fetchone()
        if b is None:
            raise BulkError("no such batch")
        if b[1]:
            raise BulkError("this batch was undone already")
        rows, now = [], time.time()
        for card, before, after in conn.execute("SELECT card, before, after FROM bulk_items WHERE batch = ?", (batch,)).fetchall():
            t, was, new = task_ops.get(conn, card), json.loads(before), json.loads(after)
            if t is None:
                rows.append({"id": card, "left_out": "the card was deleted"})
                continue
            row = {"id": card, "title": t["title"]}
            if b[0] == "attribution":
                cur = who.read(conn, card, "made") or {}
                if (cur.get("person"), cur.get("at")) != (new["person"], new["at"]):
                    rows.append({**row, "left_out": "somebody said otherwise since"})
                    continue
                who.write(conn, card, "made", was) if was else who.drop(conn, card, "made")
                task_events.record(conn, "attributed", card, by, {"person": None, "undone": batch}, at=now)
            else:
                kept = [k for k in new if k != "metadata" and t[k] != new[k]] + [k for k, v in new["metadata"].items() if t["metadata"].get(k) != v]
                if _held(t):
                    kept = kept or ["its holder's work"]
                if kept:
                    rows.append({**row, "left_out": f"changed since: {', '.join(kept)}"})
                    continue
                _write(conn, card, was, by)
            task_notes.add_event(conn, card, f"**Bulk change {batch} undone.** The card is as it was before it.", by, now)
            rows.append({**row, "change": "put back"})
        conn.execute("UPDATE bulk_batches SET undone_at = ?, undone_by = ? WHERE id = ?", (now, by[:80], batch))
        conn.commit()
        return _answer(rows, batch, True)
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
