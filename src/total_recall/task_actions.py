"""Every card that waits on a person is a choice: two to four options, one recommended, "something else" in words, and Trash.

The inbox (task_inbox.py) gives each item ``choices`` and ``recommended`` from here, so the board, a phone, the API and the
Trello window all offer the same thing. A card that carries its own ``metadata.options`` (an agent asked something and gave
options, as the harness says it must) uses those. A decision is still answered with decide (task_decisions.py); everything
else is answered with :func:`act`.

Actions, each written to the card's timeline with who and why:

* ``back``     back to the agents: to do, unheld, the give-back cleared (it is offered again in its normal place)
* ``later``    onto the later shelf (it leaves the inbox and the agents' queue until someone unshelves it)
* ``done``     a person's step is done
* ``trash``    no longer relevant: rejected, with the reason; ``restore`` undoes it
* ``other``    something else, in words: a note on the card; for work the agents hold or gave back, it also goes back to them
* ``accept``   a request from another team's board becomes work for this team's agents (teams.py)
* ``decline``  a request from another team is closed, with the reason, which goes back to the asking card as a question
"""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

ACTIONS = ("back", "later", "done", "trash", "restore", "other", "undecide", "accept", "decline")
UNDO_SECONDS = 600   # a decision can be taken back by the person who made it for ten minutes (card 1e93a5aa); after that, a new card

# What each kind of inbox item offers, and which one is recommended: (choices, recommended key).
_CHOICES: dict[str, tuple[list[dict[str, str]], str]] = {
    "merge": ([{"key": "pr", "label": "Review and merge the pull request", "detail": "Opens it on GitHub; the card closes itself when it merges"},
               {"key": "back", "label": "Send it back to the agents", "detail": "Write what to change below", "needs_text": "1"},
               {"key": "later", "label": "Not now: the later shelf"}], "pr"),
    "red": ([{"key": "back", "label": "Back to the agents to fix the build", "detail": "The failing check is on the card"},
             {"key": "pr", "label": "Look at the pull request first"},
             {"key": "later", "label": "Not now: the later shelf"}], "back"),
    "question": ([{"key": "other", "label": "Answer, and give it back to the agents", "detail": "Write your answer below", "needs_text": "1"},
                  {"key": "back", "label": "Back to the agents as it is", "detail": "They try again with what is on the card"},
                  {"key": "later", "label": "Not now: the later shelf"}], "other"),
    "returned": ([{"key": "back", "label": "Back to the agents as it is", "detail": "Its reason has gone (an environment fixed, a blocker closed)"},
                  {"key": "other", "label": "Tell the agents something, then give it back", "detail": "Write it below", "needs_text": "1"},
                  {"key": "later", "label": "Not now: the later shelf"}], "back"),
    "stalled": ([{"key": "back", "label": "Back to the agents", "detail": "The lease ran out; another run takes it"},
                 {"key": "later", "label": "Not now: the later shelf"}], "back"),
    "you": ([{"key": "done", "label": "Done: I did it"},
             {"key": "later", "label": "Not now: the later shelf"}], "done"),
    "request": ([{"key": "accept", "label": "Accept: it becomes work for our agents", "detail": "The asking team sees it accepted"},
                 {"key": "decline", "label": "Decline, with the reason", "detail": "The reason goes back to the asking team",
                  "needs_text": "1"},
                 {"key": "later", "label": "Not now: the later shelf"}], "accept"),
}

# A give-back whose reason names something a person must do is better parked than retried at once.
_NEEDS_A_PERSON = ("only chris", "only a person", "a person's", "needs a person", "your phone", "his phone", "on his", "decision",
                   "decide", "approval", "credentials", "key and token")


def choices_for(kind: str, meta: dict[str, Any] | None, why: str = "") -> tuple[list[dict[str, str]], str | None]:
    """The options a person gets for an inbox item of this kind, and the recommended one."""
    meta = meta or {}
    own = [o for o in (meta.get("options") or []) if isinstance(o, dict) and o.get("key")]
    if own and kind != "decide":                       # the card brought its own choices (an agent's question with options)
        rec = meta.get("recommended") if any(o["key"] == meta.get("recommended") for o in own) else own[0]["key"]
        return [*own, {"key": "later", "label": "Not now: the later shelf"}], rec
    if kind not in _CHOICES:
        return [], None
    options, rec = [dict(o) for o in _CHOICES[kind][0]], _CHOICES[kind][1]
    if kind == "merge" and not _has_pr(meta):          # finished work with no pull request: accept it here, or send it back
        options = [{"key": "done", "label": "Accept: it is done", "detail": "The evidence is on the card"},
                   *[o for o in options if o["key"] != "pr"]]
        rec = "done"
    if kind == "returned" and (why or "").rstrip().endswith("?"):
        rec = "other"                                  # a question is answered with words, not by sending it back as it is
    elif kind == "returned" and any(w in (why or "").lower() for w in _NEEDS_A_PERSON):
        rec = "later"                                  # retrying at once would only hand it back again
    return options, rec


def _has_pr(meta: dict[str, Any]) -> bool:
    return bool(meta.get("pr") or any(isinstance(p, dict) and p.get("number") for p in meta.get("prs") or []))


class ActionError(ValueError):
    pass


def may_let_go(db_path: str, task_id: str, caller: dict[str, Any] | None, admin: bool) -> str | None:
    """Why this caller may not end the hold on a card, or None. Its holder's person may, with any of their agents, and an admin."""
    from . import who
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        row = conn.execute("SELECT status, metadata_json FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise ActionError("no such task")
        by = str(json.loads(row[1] or "{}").get("claimed_by") or "")
        if row[0] != "in-progress":
            raise ActionError(f"it is {row[0]}: nobody holds it")
        if admin or not by or who.is_theirs(caller, who.read(conn, task_id, "held"), by):
            return None
        return f"Held by {by}: they or an admin can let it go."
    finally:
        conn.close()


def let_go(db_path: str, task_id: str, by: str, reason: str = "") -> dict[str, Any]:
    """End the hold on a card in progress: back to the queue, in its normal place, free for anyone. Whose hold it was stays on the
    timeline. Unlike a release it asks nobody anything."""
    from . import task_events, task_notes, who
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        row = conn.execute("SELECT status, metadata_json FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise ActionError("no such task")
        if row[0] != "in-progress":
            raise ActionError(f"it is {row[0]}: nobody holds it")
        meta, now = json.loads(row[1] or "{}"), time.time()
        was = meta.get("claimed_by")
        for k in ("claimed_by", "claimed_at", "lease_expires", "released"):
            meta.pop(k, None)
        conn.execute("UPDATE tasks SET status = 'todo', metadata_json = ?, updated_at = ? WHERE id = ?", (json.dumps(meta), now, task_id))
        who.drop(conn, task_id, "held")
        task_events.record(conn, "act.let-go", task_id, by, {"from": "in-progress", "to": "todo", "held_by": was, "text": reason[:200]}, at=now)
        conn.commit()
    finally:
        conn.close()
    task_notes.event(db_path, task_id, "**Let go.** " + (f"It was held by {was}. " if was else "Nobody held it. ") + "Free to take." + (f" {reason}" if reason else ""), by)
    return {"action": "let-go", "status": "todo", "was_held_by": was}


def act(db_path: str, task_id: str, action: str, text: str = "", by: str = "a person") -> dict[str, Any]:
    """Do what a person chose for a card. Returns {"action", "status"}; the timeline says who and why."""
    from . import task_notes
    action, text, by = str(action or "").strip(), str(text or "").strip(), (by or "a person")[:80]
    if action not in ACTIONS:
        raise ActionError(f"action is one of {', '.join(ACTIONS)}")
    if action in ("accept", "decline"):
        from . import teams
        try:
            r = teams.triage(db_path, task_id, action == "accept", text, by)
        except ValueError as exc:
            raise ActionError(str(exc)) from None
        return {"action": action, "status": r["status"]}
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        row = conn.execute("SELECT status, metadata_json FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise ActionError("no such task")
        status, meta = row[0], json.loads(row[1] or "{}")
        now = time.time()
        unheld = {"claimed_by": None, "claimed_at": None, "lease_expires": None, "released": None}
        if action == "back" or (action == "other" and status in ("todo", "in-progress", "needs-review") and
                                (meta.get("released") or meta.get("claimed_by") or status == "needs-review")):
            new_status, meta = "todo", {**meta, **unheld, "shelf": None}
            line = "**Back to the agents.**" if action == "back" else "**Something else, and back to the agents.**"
        elif action == "later":
            new_status, meta = ("todo" if status == "in-progress" else status), {**meta, **unheld, "shelf": "later"}
            line = "**On the later shelf.**"
        elif action == "done":
            from . import teams
            problem = teams.update_problem(meta, "done")
            if problem:
                raise ActionError(problem)
            new_status, line = "done", "**Done.**"
        elif action == "trash":
            if status == "rejected":
                raise ActionError("this card is already in the trash")
            new_status, meta = "rejected", {**meta, **unheld, "trashed": {"by": by, "at": now, "from": status, "reason": text}}
            line = "**Trashed:** no longer relevant."
        elif action == "undecide":
            made = meta.get("decision") if isinstance(meta.get("decision"), dict) else None
            if not made:
                raise ActionError("this card has no decision to undo")
            if made.get("by") != by:
                raise ActionError(f"only {made.get('by')}, who decided it, can undo it")
            if now - float(made.get("at") or 0) > UNDO_SECONDS:
                raise ActionError("a decision can be undone for ten minutes; to change it now, raise a new decision card")
            new_status, meta = "todo", {**meta, "decision": None, "undone": {"by": by, "at": now, "was": made.get("label")}}
            line = f"**Decision undone:** {made.get('label')} is withdrawn; it waits for an answer again."
        elif action == "restore":
            if not isinstance(meta.get("trashed"), dict):
                raise ActionError("this card is not in the trash")
            new_status, meta = meta["trashed"].get("from") or "todo", {**meta, "trashed": None}
            line = "**Restored from the trash.**"
        else:                                          # other, on a card nobody holds: a note, nothing else changes
            if not text:
                raise ActionError("something else needs a sentence saying what")
            new_status, line = status, "**Something else.**"
        if action == "back" and status == "needs-review" and not text:
            raise ActionError("say what to change, so the agents know")
        if action == "other" and not text:
            raise ActionError("something else needs a sentence saying what")
        meta = {k: v for k, v in meta.items() if v is not None}
        conn.execute("UPDATE tasks SET status = ?, metadata_json = ?, updated_at = ? WHERE id = ?", (new_status, json.dumps(meta), now, task_id))
        from . import task_events, who
        if not meta.get("claimed_by"):
            who.drop(conn, task_id, "held")
        task_events.record(conn, f"act.{action}", task_id, by, {"from": status, "to": new_status, "text": text[:200]}, at=now)
        conn.commit()
    finally:
        conn.close()
    task_notes.add(db_path, task_id, line + (f"\n\n{text}" if text else ""), by, "note")
    if action == "done" and status != "done":
        from . import teams
        teams.on_closed(db_path, {"id": task_id, "status": "done", "metadata": meta}, by)
    if action == "undecide" and meta.get("asked_on"):   # the card that asked had the answer written on it: withdraw it there too
        try:
            task_notes.add(db_path, str(meta["asked_on"]), f"**Answer withdrawn in {task_id[:8]}:** {meta['undone']['was']} no longer "
                                                          "stands; wait for the decision.", by, "note")
        except task_notes.CommentError:
            pass
    return {"action": action, "status": new_status}
