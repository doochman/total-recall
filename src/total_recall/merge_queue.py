"""The merge queue that keeps itself: every open pull request, in the order to merge, with or without a card.

tools/pr_sync.py leaves here what GitHub said after each pass (``save``); ``read`` puts it together with the links on the cards. A link
whose pull request is not open any more drops out at once, so nobody is asked to merge what was merged. The answer says when GitHub
was last asked: a queue that is not being refreshed says so instead of looking current.
"""
from __future__ import annotations

import time
from typing import Any

from . import board_settings, task_prs


class QueueError(ValueError):
    """The caller's mistake, in a sentence for them."""


PRS = "open_prs"
_KEEP = ("repo", "number", "url", "title", "state", "base", "head")


def save(db_path: str, body: Any, by: str) -> dict[str, Any]:
    repos, prs = (body.get("repos"), body.get("prs")) if isinstance(body, dict) else (None, None)
    if not isinstance(repos, list) or not all(isinstance(r, str) and r for r in repos) or not isinstance(prs, list) or len(prs) > 2000:
        raise QueueError("send {repos: [owner/name, ...], prs: [{repo, number, url, title, state, base, head}, ...]}")
    kept = []
    for p in prs:
        if not isinstance(p, dict) or p.get("repo") not in repos or not str(p.get("number") or "").isdigit() or p.get("state") not in task_prs.SEVERITY:
            raise QueueError("each pull request has a repo from repos, a number and a state")
        if p.get("url") and not str(p["url"]).startswith("https://"):
            raise QueueError("a pull request's url starts with https://")
        kept.append({**{k: str(p.get(k) or "")[:300] for k in _KEEP}, "number": int(p["number"])})
    board_settings.put(db_path, PRS, {"at": time.time(), "repos": repos, "prs": kept}, by)
    return {"saved": len(kept), "repos": len(repos)}


def read(db_path: str, cards: list[dict[str, Any]], everything: bool = False, now: float | None = None) -> dict[str, Any]:
    """The queue, corrected by the last pass. ``everything`` adds the pull requests that no card names: for whoever sees every board."""
    snap = board_settings.get(db_path, PRS) or {}
    rows = task_prs.queue(cards, snap, everything)
    at = float(snap.get("at") or 0)
    return {"queue": rows, "ready": sum(r.get("ready") is True for r in rows), "checked_at": at or None, "repos": snap.get("repos") or [],
            "stale": bool(rows) and (now or time.time()) - at > 3600}
