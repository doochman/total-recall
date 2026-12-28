"""Pull requests on cards: how a link is written, what state a card's pull requests are in, and the merge queue in stack order.

A card carries ``metadata.prs``: a list of ``{repo, number, url, title, state, checks, review, base, head, draft, mergeable, merged_at}``.
People and agents add links (``tr link``); ``tools/pr_sync.py`` keeps the rest current from GitHub. This module has no network code:
it reads links and the cards' stored state, so the Hive, the Explorer and the board see the same queue.
"""
from __future__ import annotations

import re
from typing import Any

_URL = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
_SHORT = re.compile(r"^([\w.-]+/[\w.-]+)#(\d+)$")
# The order a card's pull requests are judged in: one red PR makes the card red.
SEVERITY = ("red", "conflict", "review", "green", "open", "draft", "merged", "closed")


def parse_ref(ref: Any) -> dict[str, Any] | None:
    """A pull request link from a URL, ``owner/repo#12``, or a dict with repo and number. None when it is not one."""
    if isinstance(ref, dict):
        repo, num = ref.get("repo"), ref.get("number")
        try:
            num = int(num)
        except (TypeError, ValueError):
            return None
        if not isinstance(repo, str) or "/" not in repo:
            return None
        out = dict(ref, repo=repo, number=num)
        out.setdefault("url", f"https://github.com/{repo}/pull/{num}")
        return out
    if not isinstance(ref, str):
        return None
    ref = ref.strip()
    m = _URL.search(ref) or _SHORT.match(ref)
    if not m:
        return None
    return {"repo": m.group(1), "number": int(m.group(2)), "url": f"https://github.com/{m.group(1)}/pull/{m.group(2)}"}


def key(ref: Any) -> tuple[str, int] | None:
    """What makes two links the same pull request: the repository, whatever its case, and the number."""
    p = parse_ref(ref)
    return (p["repo"].lower(), p["number"]) if p else None


def clean(prs: Any) -> list[dict[str, Any]] | Any:
    """Normalise ``metadata.prs`` into a list of link dicts, one per pull request (later entries win). Unreadable input is left alone."""
    if isinstance(prs, (str, dict)):
        prs = [prs]
    if not isinstance(prs, list):
        return prs
    out: dict[tuple[str, int], dict[str, Any]] = {}
    for p in prs:
        if isinstance(p, str):
            parts = [x for x in re.split(r"[\s,]+", p) if x]
        else:
            parts = [p]
        for x in parts:
            ref = parse_ref(x)
            if ref:
                key = (ref["repo"].lower(), ref["number"])
                out[key] = {**out.get(key, {}), **ref}
    return list(out.values())


# ``metadata.waits_for_pr``: the pull requests a card cannot start before, not necessarily its own. A list of {repo, number, url};
# tools/pr_sync.py takes one away, with a note, when it is merged or closed.
_REPO = re.compile(r"^[\w.-]+/[\w.-]+$")


def _wait_refs(value: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """What a ``waits_for_pr`` value names, and the parts of it that are no pull request."""
    parts: list[Any] = []
    for v in value if isinstance(value, list) else [value]:
        parts += [x for x in re.split(r"[\s,]+", v) if x] if isinstance(v, str) else [v] if v is not None else []
    good, bad = {}, []
    for x in parts:
        ref = parse_ref(x)
        if ref and _REPO.match(ref["repo"]) and ref["number"] > 0:        # the address is made here: a link from a card is never followed blindly
            good[key(ref)] = {"repo": ref["repo"], "number": ref["number"], "url": f"https://github.com/{ref['repo']}/pull/{ref['number']}"}
        else:
            bad.append(" ".join(str(x).split())[:60])
    return list(good.values()), bad


def waits(meta: Any) -> list[dict[str, Any]]:
    """The pull requests a card still waits for. What cannot be read keeps nobody waiting; the linter reports it."""
    return _wait_refs(meta.get("waits_for_pr"))[0] if isinstance(meta, dict) else []


def waits_problem(value: Any) -> str:
    """Why a ``waits_for_pr`` value cannot be stored, or ""."""
    bad = _wait_refs(value)[1]
    return (f"waits_for_pr is a pull request's link, owner/repo#12, or a list of them; not one: {', '.join(bad[:3])}" if bad else "")


def card_state(prs: list[dict[str, Any]]) -> str | None:
    """One word for a card's pull requests: the most urgent open state, else merged/closed."""
    states = [p.get("state") for p in prs if isinstance(p, dict) and p.get("state")]
    if not states:
        return None
    open_ones = [s for s in states if s not in ("merged", "closed")]
    pool = open_ones or states
    return min(pool, key=lambda s: SEVERITY.index(s) if s in SEVERITY else len(SEVERITY))


def queue(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every open pull request linked from a card, in the order to merge: by repository, and within one, a PR whose base is another
    open PR's branch comes after that PR (a stack). Each entry names its card and says what it waits on."""
    rows = []
    for c in cards:
        meta = c.get("metadata") or {}
        for p in meta.get("prs") or []:
            if isinstance(p, dict) and p.get("state") not in ("merged", "closed") and p.get("repo") and p.get("number"):
                rows.append({**p, "card": c["id"], "card_title": c.get("title"), "project": meta.get("project")})
    out: list[dict[str, Any]] = []
    for repo in sorted({r["repo"] for r in rows}, key=str.lower):
        mine = sorted([r for r in rows if r["repo"] == repo], key=lambda r: r["number"])
        heads = {r.get("head"): r for r in mine if r.get("head")}
        placed: set[int] = set()

        def place(r, depth=0):
            if r["number"] in placed or depth > 20:
                return
            parent = heads.get(r.get("base"))
            if parent is not None and parent is not r:
                place(parent, depth + 1)
                r = {**r, "after": parent["number"]}
            placed.add(r["number"])
            out.append(r)
        for r in mine:
            place(r)
    for r in out:
        st = r.get("state")
        r["needs"] = ("merge it" if st == "green" else "fix the checks" if st == "red" else "resolve the conflict" if st == "conflict"
                      else "a review" if st == "review" else "its checks to finish" if st == "open" else "to leave draft" if st == "draft" else "")
        if r.get("after"):
            r["needs"] = f"#{r['after']} first, then " + r["needs"]
    return out
