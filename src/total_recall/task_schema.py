"""The task schema, written down, and a linter that checks it.

One shape for every card in every project. The schema is data (the constants below) so the board, the `tr` tool, the harness and
the tests all read the same lists; ``lint`` returns what is wrong with a card, each problem tagged an error (the card cannot be
worked as it stands) or a warning (it can, but it should be mended).

Model tiers: every work card says which kind of model should run it, so a short repeatable card can go to a small local model
and a design card never does.

* ``local``    short, mechanical, one place to change, checkable by running a command; no judgement about what to build.
* ``capable``  a clear specification that takes some reasoning and several files; a good hosted or large local model.
* ``frontier`` design, security, anything across repositories, anything whose Accept line needs judgement.

A card with no tier is treated as ``frontier``: it is never offered to a weaker model by accident.
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable, Iterable

SPRINTS = ("S1", "S2", "later")
PRIORITY_BANDS = {"S1": (1, 99), "S2": (100, 199), "later": (200, 10**9)}   # lower is sooner; the band follows the sprint
BADGES = ("no-regret", "big-ticket", "fork", "bug")
SIZES = ("S", "M", "L")
KINDS = ("decide", "map", "prompt", "you")  # you: a step only a person can take; never handed to an agent
HORIZONS = ("now", "next", "later", "park")  # where a card stands on the roadmap; none: it has no place there yet
VALUES = (1, 2, 3, 4, 5)  # what it is worth, 5 the most; value_line says in one sentence who gains
TIERS = ("local", "capable", "frontier")  # weakest first
STATUSES = ("todo", "in-progress", "needs-review", "done", "rejected")
TIER_RANK = {t: i for i, t in enumerate(TIERS)}

# A card for a local model has to be small enough to hold in one prompt and to check without judgement.
LOCAL_MAX_DESCRIPTION = 3500


def tier_of(task: dict[str, Any]) -> str:
    """The card's recommended tier; a card that names none (or a tier that does not exist) needs a frontier model."""
    t = (task.get("metadata") or {}).get("model_tier")
    return t if t in TIERS else "frontier"


def tier_may_run(agent_tier: str, task: dict[str, Any]) -> bool:
    """An agent of ``agent_tier`` may take a card whose recommended tier is at or below its own."""
    return TIER_RANK.get(tier_of(task), 2) <= TIER_RANK.get(agent_tier, 2)


def _section_text(desc: str, word: str) -> str:
    """What is written in the description's section called ``word``, without the label; "" when there is none."""
    m = re.search(rf"(?im)(?:^\s*#+\s*|\*\*\s*){word}\b", desc or "")
    if m is None:
        return ""
    rest = re.split(r"\n\s*(?:#+\s|\*\*[A-Z])", (desc or "")[m.end():], maxsplit=1)[0]
    return re.sub(r"^[\s.:*#\-]+", "", rest).strip()


def _section(desc: str, word: str) -> bool:
    """Whether the description has a section called ``word`` (a bold or heading label such as **Do.** or ## Accept) with something written in it.
    A label with nothing after it, or a placeholder in brackets, does not count: an empty Accept line is no Accept line."""
    rest = _section_text(desc, word)
    return len(rest) >= 8 and not rest.startswith("(")


def wait_circle(start: str, waits_for: Callable[[str], Iterable[str]]) -> list[str] | None:
    """A way from ``start`` back to itself through cards that wait for each other, as ids, or None. ``waits_for(id)`` is what a card waits
    for: nothing for a closed one."""
    stack, seen = [(start, [start])], set()
    while stack:
        at, path = stack.pop()
        for n in waits_for(at):
            if n == start:
                return path
            if n not in seen:
                seen.add(n)
                stack.append((n, path + [n]))
    return None


def lint(task: dict[str, Any], known_ids: set[str] | None = None) -> list[dict[str, str]]:
    """What is wrong with one card. Each problem is ``{level, field, message}``; an empty list is a card in good order."""
    out: list[dict[str, str]] = []
    err = lambda f, m: out.append({"level": "error", "field": f, "message": m})  # noqa: E731
    warn = lambda f, m: out.append({"level": "warning", "field": f, "message": m})  # noqa: E731
    meta = task.get("metadata") or {}
    title, desc, status = str(task.get("title") or "").strip(), str(task.get("description") or ""), task.get("status")
    kind = meta.get("kind")
    closed = status in ("done", "rejected")

    if not title:
        err("title", "a card needs a title")
    elif len(title) > 160:
        warn("title", "the title is over 160 characters: one line, imperative, naming the thing that changes")
    if status not in STATUSES:
        err("status", f"status must be one of {', '.join(STATUSES)}")
    if not isinstance(task.get("priority"), int):
        err("priority", "priority must be a whole number (lower is sooner)")
    if not meta.get("project"):
        err("metadata.project", "a card belongs to a project")
    if meta.get("sprint") not in SPRINTS:
        warn("metadata.sprint", f"sprint should be one of {', '.join(SPRINTS)}")
    band = PRIORITY_BANDS.get(meta.get("sprint"))
    prio = task.get("priority")
    if band and isinstance(prio, int) and not closed and kind != "map" and not (band[0] <= prio <= band[1]):
        warn("priority", f"priority {prio} is outside the {meta.get('sprint')} band ({band[0]}-{band[1] if band[1] < 10**9 else 'up'}): "
                         "the board shows the card in one sprint while next takes it in another")
    if meta.get("badge") not in BADGES and kind not in ("map", "prompt"):
        warn("metadata.badge", f"badge should be one of {', '.join(BADGES)}")
    if kind not in (None, *KINDS):
        err("metadata.kind", f"kind is absent (work), or one of {', '.join(KINDS)}")
    if meta.get("size") not in (None, *SIZES):
        err("metadata.size", f"size is one of {', '.join(SIZES)}")

    for field in ("blocked_by", "vision", "options"):
        if meta.get(field) is not None and not isinstance(meta[field], list):
            err(f"metadata.{field}", f"{field} must be a list (it is a {type(meta[field]).__name__}); readers that expect a list fail on it")
    if known_ids is not None and isinstance(meta.get("blocked_by"), list):
        for b in meta.get("blocked_by") or []:
            if b not in known_ids:
                warn("metadata.blocked_by", f"{str(b)[:8]} is not a card (it is ignored)")
    horizon, value = meta.get("horizon"), meta.get("value")
    if horizon not in (None, *HORIZONS):
        warn("metadata.horizon", f"horizon is one of {', '.join(HORIZONS)}: with another word the card is not on the roadmap")
    if value is not None and (isinstance(value, bool) or value not in VALUES):
        warn("metadata.value", "value is a whole number from 1 to 5 (5 is the most)")
    for field in ("value_line", "audience"):
        if meta.get(field) is not None and not isinstance(meta[field], str):
            warn(f"metadata.{field}", f"{field} is a line of text")
    if horizon in ("now", "next") and not closed and kind not in ("map", "prompt") and not (meta.get("value") and meta.get("value_line")):
        warn("metadata.value_line", "a card in now or next says what it is worth (value, 1 to 5) and who gains (value_line, one sentence)")
    if meta.get("waits_for_pr") is not None:
        from .task_prs import waits_problem
        if waits_problem(meta["waits_for_pr"]):
            err("metadata.waits_for_pr", waits_problem(meta["waits_for_pr"]))
    if closed:
        return out

    if kind == "decide":
        options, rec = meta.get("options"), meta.get("recommended")
        keys = [str(o.get("key", "")) for o in options if isinstance(o, dict)] if isinstance(options, list) else []
        if len(keys) < 2 or len(set(keys)) != len(keys) or "" in keys:
            err("metadata.options", "a decision needs two or more options, each with its own key")
        elif rec not in keys:
            err("metadata.recommended", "a decision recommends one of its options")
        return out
    if kind in ("map", "prompt"):  # a note, or a prompt sent from the loop page: neither is work for the queue
        return out
    if kind == "you":  # a person step: a person knows when it is done, so it needs no Accept line, size or model tier (card 959f14a9)
        return out

    # A work card: what makes it workable.
    if not _section(desc, "accept"):
        err("description", "no Accept line: nobody can tell when it is done")
    if status == "in-progress":
        lease = meta.get("lease_expires")
        if not meta.get("claimed_by"):
            warn("status", "in progress, but nobody holds it: claim it, or put it back to todo")
        elif isinstance(lease, (int, float)) and lease < time.time():
            warn("status", "in progress, but the lease of its holder ran out: it is free to take")
    if meta.get("size") is None:
        warn("metadata.size", "size is S (days), M (about a week) or L (weeks)")
    tier = meta.get("model_tier")
    if tier is None:
        warn("metadata.model_tier", f"no recommended model; treated as frontier. One of {', '.join(TIERS)}")
    elif tier not in TIERS:
        err("metadata.model_tier", f"model_tier is one of {', '.join(TIERS)}")
    elif tier == "local":
        if meta.get("size") not in (None, "S"):
            warn("metadata.model_tier", "a local-model card should be size S")
        if len(desc) > LOCAL_MAX_DESCRIPTION:
            warn("metadata.model_tier", f"a local-model card should fit in one prompt: its description is {len(desc)} characters (limit {LOCAL_MAX_DESCRIPTION})")
        if not meta.get("accept_cmd") and not closed:
            # an error, not a warning: a local model's word is never trusted, so without a check it must not be offered (decision 27ec1b17)
            err("metadata.accept_cmd", "a local-model card needs a check it can run: metadata.accept_cmd, one plain command that exits 0 when the card is done")
        if not meta.get("files"):
            warn("metadata.files", "a local-model card should name the files it is about (metadata.files), so the runner can show them to the model")
    return out


STOCK = 5            # an Accept line on this many open cards of one board is a stock phrase, not a test of any of them


def _between(tasks: list[dict[str, Any]], every: list[dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
    """What is wrong between cards, which no card shows by itself: {id: problems}. Other cards are named by id only: the reader may not
    be allowed to open them."""
    out: dict[str, list[dict[str, str]]] = {}

    def add(card: str, level: str, field: str, message: str) -> None:
        out.setdefault(card, []).append({"level": level, "field": field, "message": message})
    live = {t["id"]: t for t in every if t.get("status") not in ("done", "rejected")}

    def waits(i: str) -> list[str]:
        b = (live[i].get("metadata") or {}).get("blocked_by") if i in live else None
        return [x for x in b if isinstance(x, str) and x in live] if isinstance(b, list) else []
    lines: dict[tuple[Any, str], list[str]] = {}
    for t in live.values():
        meta = t.get("metadata") or {}
        line = " ".join(_section_text(str(t.get("description") or ""), "accept").split()).lower()
        if len(line) >= 8 and meta.get("kind") not in KINDS:
            lines.setdefault((meta.get("project"), line), []).append(t["id"])
    for same in lines.values():
        if len(same) >= STOCK:
            for i in same:
                add(i, "warning", "description", f"its Accept line stands word for word on {len(same)} open cards of this board: say what is true when this one is done")
    for t in tasks:
        i, meta = t["id"], t.get("metadata") or {}
        if i not in live:
            continue
        path = wait_circle(i, waits)
        if path:
            add(i, "error", "metadata.blocked_by", "it waits for itself, so nobody can ever start it: " + " waits for ".join(str(x)[:8] for x in [*path, i]))
        if meta.get("horizon") == "now":
            for b in waits(i):
                other = (live[b].get("metadata") or {}).get("horizon")
                if other in ("later", "park"):
                    add(i, "warning", "metadata.horizon", f"it is in now, but waits for {b[:8]}, which is in {other}: move one of the two")
    return out


def lint_all(tasks: list[dict[str, Any]], every: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Lint a backlog: the problems per card, and counts. ``every`` are all the cards there are, so that a blocker on another board is
    not a dangling pointer and a circle through one is seen; it defaults to the cards given."""
    every = tasks if every is None else every
    ids, between = {t["id"] for t in every}, _between(tasks, every)
    cards, errors, warnings = [], 0, 0
    for t in tasks:
        problems = lint(t, ids) + between.get(t["id"], [])
        if problems:
            errors += sum(p["level"] == "error" for p in problems)
            warnings += sum(p["level"] == "warning" for p in problems)
            cards.append({"id": t["id"], "title": t.get("title"), "project": (t.get("metadata") or {}).get("project"), "problems": problems})
    return {"cards": len(tasks), "with_problems": len(cards), "errors": errors, "warnings": warnings, "problems": cards}


def schema() -> dict[str, Any]:
    """The schema as data, for the board's drop-downs and for an agent that wants to know what is allowed."""
    return {"sprints": list(SPRINTS), "badges": list(BADGES), "sizes": list(SIZES), "kinds": list(KINDS), "model_tiers": list(TIERS), "horizons": list(HORIZONS), "values": list(VALUES),
            "statuses": list(STATUSES), "local_max_description": LOCAL_MAX_DESCRIPTION}
