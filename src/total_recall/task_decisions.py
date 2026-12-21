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


# A suggestion is a comment in one fixed form, written by the board for a guest and by the Trello bridge:
#     Suggests <key>: <label>. <their words>          or          Suggests another answer. <their words>
_SUGGESTS = "Suggests "


def suggestion_body(choice: str, label: str = "", words: str = "") -> str:
    """The comment that records a suggestion, in the one form :func:`suggestions` reads back."""
    choice = str(choice or "").strip()
    head = "another answer" if choice in ("", "other") else choice
    return f"{_SUGGESTS}{head}{': ' + label if label and head != 'another answer' else ''}.{' ' + words.strip() if words.strip() else ''}"


def suggestions(comments: list[dict[str, Any]], options: Any) -> list[dict[str, Any]]:
    """Who suggested what on a decision, newest suggestion per person, oldest person first.

    Each item is ``{"by", "choice", "label", "text", "at"}``; ``choice`` is an option's key or ``other``. A comment that names a key
    the card does not have is skipped, so a stale suggestion never shows against the wrong option."""
    labels = {str(o.get("key")): str(o.get("label", "")) for o in (options if isinstance(options, list) else []) if isinstance(o, dict)}
    latest: dict[str, dict[str, Any]] = {}
    for c in comments:
        body = str(c.get("body") or "").strip()
        if c.get("kind") not in (None, "note") or not body.startswith(_SUGGESTS):
            continue
        rest = body[len(_SUGGESTS):]
        if rest.startswith(("another answer", "other.", "other:")):
            head = "another answer" if rest.startswith("another answer") else "other"
            choice, label, words = "other", "Something else", rest[len(head):]
        else:
            key = rest.split(":", 1)[0].split(".", 1)[0].strip()
            if key not in labels:
                continue
            choice, label = key, labels[key]
            words = rest[len(key):]
            if words.startswith(":"):
                words = words[1:].lstrip()
                words = words[len(label):] if label and words.startswith(label) else words.split(".", 1)[-1]
        words = words.lstrip(".").strip()
        if words.endswith("(from Trello)"):
            words = words[: -len("(from Trello)")].rstrip()
        by = str(c.get("author") or "someone")
        latest.pop(by, None)   # a person's newer suggestion replaces their older one, and moves to the end
        latest[by] = {"by": by, "choice": choice, "label": label, "text": words, "at": c.get("at")}
    return list(latest.values())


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


# Everything that waits on a person is a choice (Chris, 21 Dec 2026: "I always want options presented to me"). The Hive refuses
# a card for a person that brings none, and a question that brings none, so no agent can forget; the board adds "something
# else" in words and Trash to every one.
HOW = ("Send metadata.options, two to four of {key, label, detail}, and metadata.recommended, one of the keys; the board adds "
       "'something else' and Trash. See https://doochman.github.io/total-recall/docs/api.html#cards")


def for_a_person(title: Any, meta: dict[str, Any] | None) -> bool:
    """A decision not yet answered, as the store counts one: kind 'decide', or a title written DECIDE in capitals. A person's
    step (kind 'you') already comes with its choice, Done or Not now, so it is not held to this."""
    meta = meta or {}
    return not meta.get("decision") and (meta.get("kind") == "decide" or str(title or "").startswith("DECIDE"))


def person_card_problem(title: Any, meta: dict[str, Any] | None) -> str | None:
    """Why this card may not reach a person as it is, or None: a card for a person must offer options and recommend one."""
    if not for_a_person(title, meta):
        return None
    try:
        check_options((meta or {}).get("options"), (meta or {}).get("recommended"))
    except DecisionError as exc:
        return f"A decision always gives the person a choice, and this one does not ({exc}). {HOW}"
    return None


def asks(text: Any) -> bool:
    """A give-back that asks a person something: it ends with a question mark (a URL's ?query in the middle does not count)."""
    return str(text or "").rstrip().endswith("?")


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
        try:   # what partners had suggested when it was decided, so the record shows whether the decision went with them
            rows = conn.execute("SELECT at, author, kind, body FROM task_comments WHERE task_id = ? ORDER BY at", (task_id,)).fetchall()
        except sqlite3.OperationalError:   # no comment was ever written
            rows = []
        offered = suggestions([dict(zip(("at", "author", "kind", "body"), r)) for r in rows], options)
        if offered:
            meta["decision"]["suggestions"] = [{"by": o["by"], "choice": o["choice"]} for o in offered]
        conn.execute("UPDATE tasks SET metadata_json = ?, status = 'done', updated_at = ? WHERE id = ?", (json.dumps(meta), now, task_id))
        from . import task_events
        task_events.record(conn, "decided", task_id, by[:80], {"choice": choice, "label": label,
                                                                "followed_recommendation": meta["decision"]["followed_recommendation"]}, at=now)
        conn.commit()
    finally:
        conn.close()
    body = f"**Decided: {label}.**" + (f"\n\n{text}" if text else "")
    task_notes.add(db_path, task_id, body, by, "decision")
    if meta.get("asked_on"):   # the card that asked: the next agent reads the answer there, not only on the decision
        try:
            task_notes.add(db_path, str(meta["asked_on"]), f"**Answered in {task_id[:8]}: {label}.**" + (f"\n\n{text}" if text else ""),
                           by, "note")
        except task_notes.CommentError:
            pass   # that card was deleted: the decision stands on its own
    return meta["decision"]
