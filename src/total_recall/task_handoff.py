"""The hand-in note: when a card is closed, what the session did is written into memory, linked to the card.

One memory of ``memory_type: handoff`` per hand-in, tagged ``card:<id8>``, ``epic:<x>`` and ``project:<p>``; the same summary goes on the
card's timeline as a ``handover`` note that starts with ``Hand-in note.``, which is what the context pack (task_context.py) looks for
in a card's blockers and in the done cards of the same epic. A card closed without a summary has no hand-in note and says so.
"""
from __future__ import annotations

from typing import Any

MARK = "Hand-in note."
MAX_SUMMARY = 6000


class HandoffError(ValueError):
    """The hand-in was refused; the message says why."""


def _lines(items: Any) -> list[str]:
    if isinstance(items, str):
        items = [items]
    if not isinstance(items, (list, tuple)):
        return []
    return [str(i).strip() for i in items if str(i).strip()]


def tags_for(task: dict[str, Any]) -> list[str]:
    meta = task.get("metadata") or {}
    tags = [f"card:{task['id'][:8]}"]
    if meta.get("epic"):
        tags.append(f"epic:{meta['epic']}")
    if meta.get("project"):
        tags.append(f"project:{meta['project']}")
    return tags


def decisions_for(task: dict[str, Any], blockers: list[dict[str, Any]]) -> list[str]:
    """The decisions answered on this card (its own, and those it waited on), one line each."""
    out = []
    for c in [task, *blockers]:
        d = (c.get("metadata") or {}).get("decision")
        if isinstance(d, dict):
            out.append(f"{c['id'][:8]} {c.get('title', '')}: {d.get('label')}" + (f" ({str(d.get('text'))[:200]})" if d.get("text") else ""))
    return out


def body(task: dict[str, Any], blockers: list[dict[str, Any]], summary: str, files: Any = None, checks: Any = None, by: str = "agent") -> str:
    """The text of the note, as it goes on the timeline and into memory (without the tag line)."""
    summary = str(summary or "").strip()
    if not summary:
        raise HandoffError("a hand-in note needs a summary")
    if len(summary) > MAX_SUMMARY:
        raise HandoffError(f"a summary is at most {MAX_SUMMARY} characters")
    parts = [f"{MARK} {task['id'][:8]} {task.get('title', '')} (by {by})", "", f"Summary: {summary}"]
    f, c, d = _lines(files), _lines(checks), decisions_for(task, blockers)
    if f:
        parts += ["", "Files changed:", *[f"- {x}" for x in f]]
    if c:
        parts += ["", "Checks run and their result:", *[f"- {x}" for x in c]]
    if d:
        parts += ["", "Decisions answered:", *[f"- {x}" for x in d]]
    return "\n".join(parts)


def memory_text(note: str, tags: list[str]) -> str:
    """The memory's text: the note, then the tags on a line of their own so a keyword search for ``card:<id8>`` finds it."""
    return f"{note}\n\nTags: {' '.join(tags)}"
