"""Done means proven, and nothing hangs loose.

``problem``     why an AI may not close this card yet: nothing on it shows that it is done
``loose_ends``  the cards whose status is probably not true any more, in three groups, each with what to do about it
``tidy``        do that for a group (or some of its cards) as one bulk change, which one call undoes

Proof is an evidence comment, an attached file, or a linked pull request that was merged. Only an AI that says who it is is held to it;
people close what they like, and our own automation reports what already happened. An admin can switch the rule off (Settings › Loop).
"""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Mapping

from . import board_settings, bulk, people

SETTING = "proof"
QUIET_AFTER, LOOK_BACK = 24 * 3600, 14 * 86400
GROUPS = {
    "landed": {"name": "Merged, but still open", "status": "done", "fix": "Close them",
               "say": "Every pull request on these cards was merged, and the cards did not follow.",
               "why": "Every pull request on it was merged."},
    "unheld": {"name": "In progress, but nobody holds them", "status": "todo", "fix": "Put them back in To do",
               "say": "No agent or person has held these for a day or more, and no pull request is open for them.",
               "why": "Nobody held it for a day or more."},
    "unproven": {"name": "Closed by an AI without proof", "status": None, "fix": "",
                 "say": "Closed in the last 14 days with no evidence, file or merged pull request. Open one to check it."},
}


class ProofError(ValueError):
    """The caller's mistake, in a sentence for them."""


def is_on(db_path: str) -> bool:
    return (board_settings.get(db_path, SETTING) or {}).get("on", True) is not False


def _has(conn: sqlite3.Connection, table: str, where: str, args: tuple[Any, ...]) -> bool:
    try:
        return conn.execute(f"SELECT 1 FROM {table} WHERE {where} LIMIT 1", args).fetchone() is not None
    except sqlite3.OperationalError:                       # a store where nobody commented or attached anything yet
        return False


def _prs(meta: Mapping[str, Any]) -> list[str]:
    got = meta.get("prs")
    return [str(p.get("state") or "") for p in got if isinstance(p, dict)] if isinstance(got, list) else []


def proven(conn: sqlite3.Connection, card: str, meta: Mapping[str, Any]) -> bool:
    return ("merged" in _prs(meta) or _has(conn, "task_comments", "task_id = ? AND kind = 'evidence'", (card,))
            or _has(conn, "task_attachments", "task_id = ?", (card,)))


def problem(db_path: str, card: Mapping[str, Any] | None, w: Mapping[str, Any] | None, given: Mapping[str, Any] | None = None) -> str | None:
    """The sentence that refuses, or None. ``given`` is the metadata sent with the same call: a merge may arrive with the close."""
    if not card or not w or w.get("hand") or not w.get("ai") or card.get("status") in ("done", "rejected"):
        return None
    meta = {**(card.get("metadata") or {}), **(given or {})}
    if meta.get("kind") in ("map", "prompt") or not is_on(db_path):
        return None
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        if proven(conn, str(card["id"]), meta):
            return None
    finally:
        conn.close()
    return (f"Nothing on {str(card['id'])[:8]} shows that it is done. Say what you checked and what you did not: a comment of kind evidence, "
            "or an attached file (tr-board done <id> \"what you checked\" --close does both). To close it all the same, send X-TR-Anyway "
            "with the reason (tr-board: --anyway \"why\"); it goes on the timeline.")


def _live(meta: Mapping[str, Any], now: float) -> bool:
    try:
        return bool(meta.get("claimed_by")) and float(meta.get("lease_expires") or 0) > now
    except (TypeError, ValueError):
        return False


def _closed_by_ai(conn: sqlite3.Connection, since: float) -> set[str]:
    """Cards whose last move to done, since then, was an AI's."""
    last: dict[str, bool] = {}
    try:
        rows = conn.execute("SELECT card, data, who FROM events WHERE kind = 'status' AND at >= ? ORDER BY id", (since,)).fetchall()
    except sqlite3.OperationalError:
        return set()
    for card, data, w in rows:
        try:
            to, by = json.loads(data or "{}").get("to"), json.loads(w or "{}")
        except (ValueError, AttributeError):
            continue
        last[card] = to == "done" and bool(by.get("ai")) and not by.get("hand")
    return {c for c, yes in last.items() if yes}


def loose_ends(db_path: str, project: str | None = None, person: Mapping[str, Any] | None = None, now: float | None = None) -> dict[str, Any]:
    now = now or time.time()
    found: dict[str, list[dict[str, Any]]] = {k: [] for k in GROUPS}
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        by_ai = _closed_by_ai(conn, now - LOOK_BACK)
        for cid, title, status, at, raw in conn.execute(
                "SELECT id, title, status, updated_at, metadata_json FROM tasks WHERE status IN ('todo','in-progress','needs-review','done') "
                "ORDER BY priority, created_at").fetchall():
            meta = json.loads(raw or "{}")
            if (project and meta.get("project") != project) or not people.sees(person or {}, meta.get("project")):
                continue
            row = {"id": cid, "title": title, "project": str(meta.get("project") or ""), "updated_at": at}
            if status == "done":
                if cid in by_ai and meta.get("kind") not in ("map", "prompt") and not proven(conn, cid, meta):
                    found["unproven"].append(row)
                continue
            if meta.get("kind") or str(title).startswith("DECIDE") or isinstance(meta.get("request"), dict) or _live(meta, now):
                continue
            prs = _prs(meta)
            if status != "todo" and "merged" in prs and all(s in ("merged", "closed") for s in prs):
                found["landed"].append(row)
            elif status == "in-progress" and all(s in ("merged", "closed") for s in prs) and now - float(at or 0) > QUIET_AFTER:
                found["unheld"].append(row)
    finally:
        conn.close()
    return {"groups": [{"key": k, "name": g["name"], "say": g["say"], "fix": g["fix"], "count": len(found[k]), "cards": found[k]}
                       for k, g in GROUPS.items() if found[k]],
            "count": sum(map(len, found.values())), "rule_on": is_on(db_path)}


def tidy(db_path: str, key: Any, by: str, ids: Any = None, project: str | None = None, person: Mapping[str, Any] | None = None,
         apply: bool = False) -> dict[str, Any]:
    """Move a group's cards as they are now: a card that stopped being a loose end since the list was read is left alone."""
    group = GROUPS.get(str(key))
    if group is None or not group["status"]:
        raise ProofError(f"key is one of {', '.join(k for k, g in GROUPS.items() if g['status'])}")
    if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)):
        raise ProofError("ids is a list of card ids")
    now = next((g["cards"] for g in loose_ends(db_path, project, person)["groups"] if g["key"] == key), [])
    cards = [c for c in now if ids is None or c["id"] in ids]
    if not cards:
        raise ProofError("none of these is a loose end any more")
    return bulk.changes(db_path, [{"id": c["id"], "status": group["status"], "reason": group["why"]} for c in cards[:bulk.MAX]],
                        f"Loose ends: {group['name'].lower()}", by, apply)
