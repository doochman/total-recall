"""Decisions: a card that only a person settles, offered as choices.

A decision card carries ``metadata.options`` (``[{key, label, detail}]``) and ``metadata.recommended`` (a key), written by
whoever raises it, so the person answers by picking one, or by writing something else. The answer is stored in
``metadata.decision``, written to the card's timeline, and closes the card, which unblocks whatever waited for it.
"""
from __future__ import annotations

import json
import sqlite3
import time
from typing import Any

from . import task_notes


class DecisionError(ValueError):
    """The answer was refused; the message says why."""


def check_options(options: Any, recommended: Any) -> None:
    """What a well-formed decision looks like: two or more options with distinct keys and labels, and a recommendation among them."""
    if not isinstance(options, list) or len(options) < 2:
        raise DecisionError("a decision needs at least two options")
    keys = [str(o.get("key", "")).strip() if isinstance(o, dict) else "" for o in options]
    if any(not k for k in keys) or len(set(keys)) != len(keys):
        raise DecisionError("every option needs its own key")
    if any(not str(o.get("label", "")).strip() for o in options):
        raise DecisionError("every option needs a label")
    if recommended not in keys:
        raise DecisionError("the recommendation must be one of the options")


def decide(db_path: str, task_id: str, choice: str, text: str = "", by: str = "the host") -> dict[str, Any]:
    """Record the answer. ``choice`` is an option's key, or ``other`` with ``text`` saying what instead."""
    choice, text = str(choice or "").strip(), str(text or "").strip()
    from .redact import redact_text
    text = redact_text(text) or ""
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        row = conn.execute("SELECT metadata_json, title FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise DecisionError("no such task")
        meta = json.loads(row[0] or "{}")
        options = meta.get("options") or []
        if meta.get("kind") != "decide" and not options and not str(row[1] or "").startswith(("DECIDE", "YOU")):
            # Without this, choice "other" with any text closed an ordinary work card as done.
            raise DecisionError("this card is not a decision: its kind is not 'decide' and it has no options")
        picked = next((o for o in options if isinstance(o, dict) and str(o.get("key")) == choice), None)
        if choice == "other":
            if not text:
                raise DecisionError("choosing something else needs a sentence saying what")
            label = "Something else"
        elif picked is None:
            raise DecisionError("that is not one of this card's options" if options else "this card has no options: answer with choice 'other' and text")
        else:
            label = str(picked.get("label", choice))
        now = time.time()
        meta["decision"] = {"choice": choice, "label": label, "text": text, "by": by[:80], "at": now,
                            "followed_recommendation": choice == meta.get("recommended")}
        conn.execute("UPDATE tasks SET metadata_json = ?, status = 'done', updated_at = ? WHERE id = ?", (json.dumps(meta), now, task_id))
        from . import task_events
        task_events.record(conn, "decided", task_id, by[:80], {"choice": choice, "label": label,
                                                                "followed_recommendation": meta["decision"]["followed_recommendation"]}, at=now)
        conn.commit()
    finally:
        conn.close()
    body = f"**Decided: {label}.**" + (f"\n\n{text}" if text else "")
    task_notes.add(db_path, task_id, body, by, "decision")
    return meta["decision"]
