"""Two cards that are the same work become one: the first is joined into the one that stays, and it can be undone.

    join(db, source, into, by, ...)   the source's title and text go under the text of the card that stays; what the source waited
                                      for, the pull requests on it and its files (by link, no copy of the bytes) move over; every
                                      card that waited for the source waits for the card that stays instead; both timelines say so;
                                      the source closes as joined. One transaction: all of it or none.
    undo(db, source, by, ...)         takes back exactly that. What somebody changed since stays as it is, and is named.

Refused, each with a sentence: the card that stays is closed (work joined into it would be lost), the join would make a circle
(of joins, or of cards that wait for each other), somebody else holds either card, the two cards are on different boards (text would
move to other readers), and a decision, a prompt, a map or another team's request (those are answered, not joined).

``dry_run`` answers what would happen and writes nothing; the board shows it before a person says yes. Table ``task_joins`` keeps
what an undo needs.
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from typing import Any, Mapping

from . import people, task_events, task_files, task_notes, task_ops, task_prs, who
from .redact import redact_text

CLOSED = ("done", "rejected")


class JoinError(ValueError):
    """The join was refused; the message says why. ``code`` is the HTTP status that fits: 404, 409 or 422."""

    def __init__(self, message: str, code: int = 409):
        super().__init__(message)
        self.code = code


def _db(db_path: str) -> sqlite3.Connection:
    task_notes._conn(db_path).close()            # the tables this writes to, made before the transaction needs them
    task_files._conn(db_path).close()
    conn = sqlite3.connect(db_path, timeout=15)
    conn.execute("CREATE TABLE IF NOT EXISTS task_joins (id TEXT PRIMARY KEY, at REAL NOT NULL, by TEXT NOT NULL, source TEXT NOT NULL, "
                 "target TEXT NOT NULL, before TEXT NOT NULL, undone_at REAL, undone_by TEXT)")
    conn.execute("CREATE INDEX IF NOT EXISTS task_joins_source ON task_joins(source)")
    task_events.ensure(conn)
    who.ensure(conn)
    conn.commit()
    return conn


def _find(conn: sqlite3.Connection, ref: Any, viewer: Mapping[str, Any] | None) -> dict[str, Any]:
    """The card a full or short id names. A card on a board the caller does not see is "no card", as everywhere."""
    ref = str(ref or "").strip()
    try:
        full = task_ops.resolve_id(conn, ref)
    except task_ops.Ambiguous as exc:
        raise JoinError(str(exc)) from None
    card = task_ops.get(conn, full) if full else None
    if card is None or (viewer is not None and not people.sees(viewer, card["metadata"].get("project"))):
        raise JoinError(f"no card {ref[:36] or 'given'}" + ("" if len(ref) >= 6 else ": give its id, or its first 6 or more characters"), 404)
    return card


def _name(card: Mapping[str, Any]) -> str:
    return f"{str(card['id'])[:8]} ({str(card['title'])[:60]})"


def _blockers(card: Mapping[str, Any]) -> list[str]:
    b = card["metadata"].get("blocked_by")
    return [x for x in b if isinstance(x, str)] if isinstance(b, list) else []


def _not_held_by_another(conn: sqlite3.Connection, card: Mapping[str, Any], me: Mapping[str, Any] | None, anyway: str) -> None:
    problem = who.hold_problem(conn, card, me, anyway)
    if problem is None or anyway:
        return
    w, row, by = me or {}, who.read(conn, card["id"], "held") or {}, str(card["metadata"].get("claimed_by"))
    if who.is_theirs(w, row, by) or (w.get("hand") and w.get("person") and w["person"] == row.get("person")):
        return                                   # their own agent's hold, or a person at the board whose agent holds it
    until = time.strftime("%H:%M UTC", time.gmtime(float(card["metadata"].get("lease_expires") or 0)))
    raise JoinError(f"{_name(card)} is held by {by} until {until}. Joining would change work in someone else's hands: wait until they "
                    "hand it in or let it go." + ("" if w.get("hand") else " If the holder is you, say who you are (X-TR-Agent, or TR_AGENT for tr-board)."))


def _joined_into(conn: sqlite3.Connection, card: str) -> str | None:
    r = conn.execute("SELECT target FROM task_joins WHERE source = ? AND undone_at IS NULL ORDER BY at DESC LIMIT 1", (card,)).fetchone()
    return r[0] if r else None


def _wait_circle(conn: sqlite3.Connection, start: str, waits: Mapping[str, list[str]]) -> list[str] | None:
    """A way from ``start`` back to itself through open cards that wait for each other; ``waits`` overrides what is stored."""
    stack, seen = [(start, [start])], set()
    while stack:
        at, path = stack.pop()
        if at in waits:
            nexts = waits[at]
        else:
            card = task_ops.get(conn, at)
            nexts = _blockers(card) if card and card["status"] not in CLOSED else []
        for n in nexts:
            if n == start:
                return path
            if n not in seen:
                seen.add(n)
                stack.append((n, path + [n]))
    return None


def _check(conn: sqlite3.Connection, src: dict[str, Any], dst: dict[str, Any], me: Mapping[str, Any] | None, anyway: str) -> None:
    if src["id"] == dst["id"]:
        raise JoinError("a card cannot be joined into itself", 422)
    was = _joined_into(conn, src["id"])
    if src["status"] in CLOSED:
        raise JoinError(f"{_name(src)} is joined into {was[:8]} already" if was and src["status"] == "rejected"
                        else f"{_name(src)} is {src['status']} already: there is nothing left to join")
    at, hops = dst["id"], 0
    while (at := _joined_into(conn, at) or "") and hops < 100:         # was the card that stays once joined into this one?
        if at == src["id"]:
            raise JoinError(f"that is a circle: {_name(dst)} was joined into {_name(src)}. Undo that join first")
        hops += 1
    if dst["status"] in CLOSED:
        on = _joined_into(conn, dst["id"])
        raise JoinError(f"the card that stays is closed: {_name(dst)} is {dst['status']}. "
                        + (f"It was joined into {on[:8]}: join into that one instead." if on and dst["status"] == "rejected"
                           else "Work joined into it would be lost: reopen it, or join the other way round."))
    for card, part in ((src, "joined"), (dst, "added to")):
        kind = card["metadata"].get("kind")
        if kind == "decide" or card["title"].startswith("DECIDE"):
            raise JoinError(f"{_name(card)} is a decision: it is answered or trashed by a person, not {part}", 422)
        if kind in ("prompt", "map") or (kind in ("you", "person") and card is src and not (me or {}).get("hand")):
            raise JoinError(f"{_name(card)} is {'a person’s step' if kind in ('you', 'person') else 'a ' + kind}, not work that can be {part} here", 422)
    if isinstance(src["metadata"].get("request"), dict):
        raise JoinError(f"{_name(src)} is another team's request: accept or decline it, so that they are told", 422)
    here, there = src["metadata"].get("project"), dst["metadata"].get("project")
    if here != there:
        raise JoinError(f"the cards are on different boards ({here or 'none'} and {there or 'none'}), which different people may read. "
                        "Move one of them first, if its text may go there", 422)
    for card in (src, dst):
        _not_held_by_another(conn, card, me, anyway)


def _plan(conn: sqlite3.Connection, src: dict[str, Any], dst: dict[str, Any]) -> dict[str, Any]:
    """What the join changes besides the text: the waiting of both, and of every open card that waited for the source."""
    status = {}
    for b in _blockers(src):
        r = conn.execute("SELECT status FROM tasks WHERE id = ?", (b,)).fetchone()
        status[b] = r[0] if r else "done"        # a blocker that is gone blocks nothing
    kept = [b for b in _blockers(dst) if b != src["id"]]
    moved = [b for b in _blockers(src) if status[b] not in CLOSED and b != dst["id"] and b not in kept]
    waiting = []
    for (cid,) in conn.execute("SELECT t.id FROM tasks t, json_each(CASE WHEN json_type(t.metadata_json, '$.blocked_by') = 'array' THEN "
                               "json_extract(t.metadata_json, '$.blocked_by') ELSE '[]' END) b WHERE b.value = ? AND t.status NOT IN ('done', 'rejected')",
                               (src["id"],)).fetchall():
        if cid != dst["id"]:
            had = _blockers(task_ops.get(conn, cid) or {"metadata": {}})
            waiting.append((cid, had, list(dict.fromkeys(dst["id"] if b == src["id"] else b for b in had))))
    circle = _wait_circle(conn, dst["id"], {dst["id"]: kept + moved, **{c: new for c, _, new in waiting}})
    if circle and not _wait_circle(conn, dst["id"], {}):               # one that was there before is the linter's to report
        cards = [task_ops.get(conn, i) for i in circle[1:]]
        raise JoinError("that is a circle: after the join " + _name(dst) + " would wait for " + ", which waits for ".join(_name(c) for c in cards if c)
                        + ", which waits for it. Take one of those waits away first")
    return {"kept": kept, "moved": moved, "waiting": waiting}


def _day(at: float) -> str:
    t = time.gmtime(at)
    return f"{t.tm_mday} {time.strftime('%B %Y', t)}"


def join(db_path: str, source: str, into: str, by: str, me: Mapping[str, Any] | None = None, viewer: Mapping[str, Any] | None = None,
         reason: str = "", anyway: str = "", dry_run: bool = False) -> dict[str, Any]:
    """Join ``source`` into ``into``. ``me`` is the writer (who.CURRENT), ``viewer`` the person whose boards count (None: all)."""
    reason = " ".join(str(reason or "").split())[:500]
    conn = _db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        src, dst = _find(conn, source, viewer), _find(conn, into, viewer)
        _check(conn, src, dst, me, anyway)
        plan = _plan(conn, src, dst)
        now, s8, d8 = time.time(), src["id"][:8], dst["id"][:8]
        files = task_files.link_to(conn, src["id"], dst["id"], by, now)
        text = src["description"] or ""
        for old, new in files.items():           # a picture in the text keeps working when the first card is deleted one day
            text = text.replace(f"/attachments/{old}", f"/attachments/{new}")
        forced = bool(anyway) and any(who.hold_problem(conn, c, me) for c in (src, dst))
        block = f"\n\n---\n\n**From `{s8}`: {src['title']}** (joined {_day(now)})" + (f"\n\n{text.strip()}" if text.strip() else "")
        block = redact_text(block) or ""         # an old card may hold what is taken out on every write now; undo looks for this exact text
        change: dict[str, Any] = {}
        if plan["moved"] or src["id"] in _blockers(dst):
            change["blocked_by"] = plan["kept"] + plan["moved"]
        had_prs = [p for p in dst["metadata"].get("prs") or [] if isinstance(p, dict)]
        keys = {task_prs.key(p) for p in had_prs}
        prs = [p for p in src["metadata"].get("prs") or [] if isinstance(p, dict) and task_prs.key(p) and task_prs.key(p) not in keys]
        if prs:
            change["prs"] = had_prs + prs
            change["pr_state"] = task_prs.card_state(change["prs"])
        had_waits = task_prs.waits(dst["metadata"])
        waits = [p for p in task_prs.waits(src["metadata"]) if p not in had_waits]
        if waits:
            change["waits_for_pr"] = had_waits + waits
        said = {"id": src["id"], "into": dst["id"], "title": src["title"], "into_title": dst["title"], "blockers_moved": len(plan["moved"]),
                "now_waiting": len(plan["waiting"]), "files_linked": len(files), "prs_moved": len(prs), "no_longer_waits": src["id"] in _blockers(dst)}
        if dry_run:
            conn.rollback()
            return {**said, "joined": False, "dry_run": True}
        task_ops.update(conn, dst["id"], description=(dst["description"] or "") + block, metadata=change or None, editor=by, commit=False)
        task_ops.update(conn, src["id"], status="rejected", metadata={"joined_into": dst["id"]}, editor=by, commit=False)
        for cid, _, new in plan["waiting"]:
            task_ops.update(conn, cid, metadata={"blocked_by": new}, editor=by, commit=False)
            task_notes.add_event(conn, cid, f"Now waits for {d8} instead of {s8}: the two were joined.", by, now)
        why = f" {reason}" if reason else ""
        held = f" Changed while held by someone else: {anyway}" if forced else ""
        task_notes.add_event(conn, src["id"], f"**Joined into {d8}: {dst['title']}.** Its text is there now; this timeline stays here.{why}{held}", by, now)
        moved = [f"{len(v)} {w}" for v, w in ((plan["moved"], "it waited for"), (files, "attached"), (prs, "pull request(s)")) if v]
        task_notes.add_event(conn, dst["id"], f"**{s8} joined into this card: {src['title']}.** Its text is at the end of the description."
                             + (f" Moved over: {', '.join(moved)}." if moved else "") + why + held, by, now)
        jid = uuid.uuid4().hex[:12]
        before = {"status": src["status"], "block": block, "moved": plan["moved"], "dropped": src["id"] in _blockers(dst),
                  "waiting": [[c, had, new] for c, had, new in plan["waiting"]], "files": list(files.values()),
                  "prs": [list(task_prs.key(p) or ()) for p in prs], "waits_for_pr": waits}
        conn.execute("INSERT INTO task_joins(id, at, by, source, target, before) VALUES (?,?,?,?,?,?)",
                     (jid, now, by[:80], src["id"], dst["id"], json.dumps(before)))
        task_events.record(conn, "joined", src["id"], by, {"into": dst["id"], "join": jid}, at=now)
        conn.commit()
        return {**said, "joined": True, "join": jid}
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def undo(db_path: str, source: str, by: str, me: Mapping[str, Any] | None = None, viewer: Mapping[str, Any] | None = None,
         anyway: str = "") -> dict[str, Any]:
    """Take the last join of ``source`` back. ``kept`` names what somebody changed since, which stays as it is."""
    conn = _db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        src = _find(conn, source, viewer)
        row = conn.execute("SELECT id, target, before FROM task_joins WHERE source = ? AND undone_at IS NULL ORDER BY at DESC LIMIT 1",
                           (src["id"],)).fetchone()
        if row is None:
            raise JoinError(f"{_name(src)} is not joined into another card")
        jid, target, was = row[0], row[1], json.loads(row[2])
        dst, now, s8, kept = task_ops.get(conn, target), time.time(), src["id"][:8], []
        on = _joined_into(conn, target)
        if on and dst and dst["status"] == "rejected":
            raise JoinError(f"{_name(dst)} was itself joined into {on[:8]} since: undo that join first")
        for card in (src, dst):
            if card:
                _not_held_by_another(conn, card, me, anyway)
        if dst is None:
            kept.append("the card it was joined into was deleted: its text and links are gone with it")
        else:
            change: dict[str, Any] = {}
            text = None
            if was["block"] in (dst["description"] or ""):
                text = dst["description"].replace(was["block"], "", 1)
            else:
                kept.append(f"the joined text in {target[:8]}: somebody changed it since")
            blocked = [b for b in _blockers(dst) if b not in was["moved"]] + ([src["id"]] if was["dropped"] and src["id"] not in _blockers(dst) else [])
            if blocked != _blockers(dst):
                change["blocked_by"] = blocked or None
            moved = {tuple(k) for k in was["prs"]}
            if moved:
                change["prs"] = [p for p in dst["metadata"].get("prs") or [] if task_prs.key(p) not in moved] or None
                change["pr_state"] = task_prs.card_state(change["prs"] or [])
            if was.get("waits_for_pr"):
                change["waits_for_pr"] = [p for p in task_prs.waits(dst["metadata"]) if p not in was["waits_for_pr"]] or None
            task_ops.update(conn, target, description=text, metadata=change or None, editor=by, commit=False)
            task_files.unlink(conn, target, was["files"])
            task_notes.add_event(conn, target, f"**The join of {s8} was undone.** Its text, and what came with it, went back.", by, now)
        for cid, had, new in was["waiting"]:
            c = task_ops.get(conn, cid)
            if c is None or c["status"] in CLOSED:
                continue
            if _blockers(c) == new:
                task_ops.update(conn, cid, metadata={"blocked_by": had}, editor=by, commit=False)
                task_notes.add_event(conn, cid, f"Waits for {s8} again: its join was undone.", by, now)
            else:
                kept.append(f"what {cid[:8]} waits for: somebody changed it since")
        if src["status"] == "rejected":
            gone = {"claimed_by": None, "claimed_at": None} if was["status"] == "in-progress" else {}          # the hold ended with the join
            task_ops.update(conn, src["id"], status="todo" if gone else was["status"], metadata={"joined_into": None, **gone}, editor=by, commit=False)
        else:
            kept.append(f"{s8} is {src['status']}: somebody moved it since")
        task_notes.add_event(conn, src["id"], f"**The join into {target[:8]} was undone.**" + (f" Left as it is: {'; '.join(kept)}." if kept else ""), by, now)
        conn.execute("UPDATE task_joins SET undone_at = ?, undone_by = ? WHERE id = ?", (now, by[:80], jid))
        task_events.record(conn, "join_undone", src["id"], by, {"into": target, "join": jid}, at=now)
        conn.commit()
        return {"id": src["id"], "was_in": target, "undone": True, "kept": kept}
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
