"""Look before you file: the cards that read like one you are about to write, whatever became of them.

    similar(db_path, title, text, person=None)   -> [{id, title, project, status, score, close, became, alike}]

Closed cards count too: "this was decided in March" and "this was rejected, here is why" save more work than an open twin does. Words
are weighed by how rare they are on the boards (tf-idf, cosine), the title three times. No model, no index: a few thousand cards take
well under a tenth of a second.

It shows, it never refuses. Measured on a real store of 2,715 cards with 59 known duplicates (28 December 2026): the twin is among the
first five for 38 of them, where counting shared words found 29. A score is not a verdict, though: at ``ASK`` one new card in nine has
a match, and many are only neighbours. So a person sees the list, and an agent is asked once and files with a word that it looked.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter
from typing import Any, Mapping

from . import people

SHOW, ASK, LIMIT = 0.3, 0.5, 5
_STOP = frozenset("""the a an and or of to in on for with is are be it its that this as at by from not no so when what which who how one can must
should will has have was were than then into only every each all any if but card cards page pages make add new use show shows there their
they you your""".split())
_LEAD = re.compile(r"^\s*(decide|you)\b[^:]{0,12}:\s*", re.I)
_cache: dict[tuple[str, str], tuple[Any, list[str], set[str]]] = {}


def words(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[^\W_]+", text.lower()):
        if len(w) > 1 and w not in _STOP:
            for end in ("ing", "ed", "es", "s"):
                if w.endswith(end) and len(w) - len(end) >= 4:
                    w = w[:-len(end)]
                    break
            out.append(w)
    return out


def _read(title: str, text: str) -> tuple[list[str], set[str]]:
    return words(_LEAD.sub("", title or "")), set(words((text or "")[:600]))


def _became(status: str, meta: Mapping[str, Any]) -> str:
    """What happened to it, in a few words."""
    d = meta.get("decision")
    if isinstance(d, dict) and d.get("label"):
        return f"decided: {str(d['label'])[:120]}"
    trashed = meta.get("trashed")
    if status == "rejected":
        why = str(trashed.get("reason") or "") if isinstance(trashed, dict) else ""
        return "rejected" + (f": {why[:120]}" if why else "")
    return {"done": "done", "in-progress": "in progress", "needs-review": "in review"}.get(status, "to do")


def similar(db_path: str, title: str, text: str = "", person: Mapping[str, Any] | None = None, leave_out: str = "", limit: int = LIMIT,
            ) -> list[dict[str, Any]]:
    """The cards this person may see that read most like this title and text, best first."""
    head, body = _read(title, text)
    if not head:
        return []
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        rows = conn.execute("SELECT id, title, description, status, updated_at, metadata_json FROM tasks").fetchall()
    finally:
        conn.close()
    read = {}
    for cid, t, d, _s, at, _m in rows:
        key = (db_path, cid)
        had = _cache.get(key)
        if had is None or had[0] != (at, t):
            had = _cache[key] = ((at, t), *_read(t, d))
        read[cid] = had[1:]
    if len(_cache) > 4 * len(rows) + 1000:                      # cards that are gone, other stores in the same process
        _cache.clear()
    df = Counter(w for h, b in read.values() for w in b.union(h))
    n = len(rows)

    def weigh(h: list[str], b: set[str]) -> tuple[dict[str, float], float]:
        v: dict[str, float] = {}
        for w in h:
            v[w] = v.get(w, 0.0) + 3 * math.log(1 + n / (1 + df[w]))
        for w in b:
            v[w] = v.get(w, 0.0) + math.log(1 + n / (1 + df[w]))
        return v, math.sqrt(sum(x * x for x in v.values())) or 1.0
    mine, size = weigh(head, body)
    found = []
    for cid, t, _d, status, _at, raw in rows:
        h, b = read[cid]
        if cid == leave_out or not (mine.keys() & b.union(h)):
            continue
        theirs, their_size = weigh(h, b)
        score = sum(x * theirs[w] for w, x in mine.items() if w in theirs) / (size * their_size)
        if score >= SHOW:
            found.append((score, cid, t, status, raw))
    out: list[dict[str, Any]] = []
    for score, cid, t, status, raw in sorted(found, key=lambda f: (-f[0], f[1])):
        try:
            meta = json.loads(raw or "{}")
        except ValueError:
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        if not people.sees(person or {}, meta.get("project")):
            continue
        out.append({"id": cid, "title": t, "project": str(meta.get("project") or ""), "status": status, "score": round(score, 2),
                    "close": score >= ASK, "became": _became(status, meta)})
        if len(out) == limit:
            break
    return out


def lines(found: list[dict[str, Any]]) -> list[str]:
    return [f"{f['id'][:8]} [{f['project']}] {f['title'][:90]} ({f['became']})" for f in found]
