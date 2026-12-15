"""The trust ladder: how much autonomy each kind of work has earned, from the ledger. A person merges at every level.

A kind of work is (project, work kind, model tier). Its work kind is ``metadata.work_kind`` when a card names one (docs, tests,
generated, bugfix, feature, ui, refactor, infra ...), else its badge, else "work". Each card that closes adds one outcome:

    pass     closed with no give-back, no expired lease and no earlier reopen: right the first time
    struggle closed, but only after a give-back or an expired lease
    fail     given back (or its lease expired) and not closed since
    escape   reopened after it was closed: something that was "done" was not

Levels (every kind starts at 1):
    0 propose     an agent drafts; a person reads every step         (two escapes in a row, or three failures in the last five)
    1 branch + PR an agent works on a branch and opens a pull request; a person reviews and merges
    2 done on a passing check: the card closes when its check passes, with no one reading it first; only for docs, tests and
                  generated work, after three first-try passes in a row; still merged by a person
    3 on a schedule: the work may be made and run by a routine; after six first-try passes in a row at level 2
An escape moves the kind down one level at once and resets its streak. Nothing here merges, and no level skips a person's merge.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from collections import defaultdict
from typing import Any

from . import task_events

AUTO_KINDS = ("docs", "tests", "generated")       # the only kinds that may reach level 2 and 3
LEVELS = {0: "propose: a person reads every step", 1: "branch + PR: a person reviews and merges",
          2: "done on a passing check (still merged by a person)", 3: "may run on a schedule (still merged by a person)"}
TO_TWO, TO_THREE = 3, 6


_DOCS = re.compile(r"\b(readme|docs?|documentation|agents\.md|harness\.md|guide|changelog)\b", re.I)
_TESTS = re.compile(r"\b(tests?|test suite|pytest|flaky)\b", re.I)


def work_kind(title: str, meta: dict[str, Any]) -> str:
    """metadata.work_kind when a card names one; else docs or tests read from the title; else its badge; else 'work'."""
    if meta.get("work_kind"):
        return str(meta["work_kind"])
    if _DOCS.search(title or ""):
        return "docs"
    if _TESTS.search(title or ""):
        return "tests"
    return str(meta.get("badge") or "work")


def work_key(meta: dict[str, Any], title: str = "") -> tuple[str, str, str]:
    return (str(meta.get("project") or "-"), work_kind(title, meta), str(meta.get("model_tier") or "frontier"))


def outcomes(cards: dict[str, dict[str, Any]], events: list[dict[str, Any]]) -> dict[str, list[tuple[float, str, str]]]:
    """Per card: [(at, outcome, card)] in order, from the ledger."""
    out: dict[str, list[tuple[float, str, str]]] = defaultdict(list)
    state: dict[str, dict[str, Any]] = defaultdict(lambda: {"trouble": False, "closed": False, "reopened": False, "open_fail": False})
    for e in events:
        c = e.get("card")
        if not c or c not in cards:
            continue
        s = state[c]
        if e["kind"] in ("released", "lease_expired"):
            s["trouble"] = True
            if not s["open_fail"]:
                s["open_fail"] = True
                out[c].append((e["at"], "fail", c))
        elif e["kind"] == "status":
            to, frm = e["data"].get("to"), e["data"].get("from")
            if to == "done":
                if s["open_fail"]:                    # the give-back is now a struggle, not a fail
                    out[c] = [x for x in out[c] if x[1] != "fail"]
                out[c].append((e["at"], "pass" if not (s["trouble"] or s["reopened"]) else "struggle", c))
                s.update(closed=True, open_fail=False)
            elif frm == "done" and to in ("todo", "in-progress", "needs-review"):
                out[c].append((e["at"], "escape", c))
                s.update(closed=False, reopened=True)
    return out


def ladder(db_path: str, project: str | None = None) -> dict[str, Any]:
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        cards = {}
        for cid, status, meta_json, title in conn.execute("SELECT id, status, metadata_json, title FROM tasks"):
            try:
                meta = json.loads(meta_json or "{}")
            except ValueError:
                meta = {}
            if not isinstance(meta, dict) or meta.get("kind") in ("decide", "you", "map", "prompt"):
                continue
            if project and meta.get("project") != project:
                continue
            cards[cid] = {"status": status, "meta": meta, "title": title or ""}
    finally:
        conn.close()
    events = task_events.list_(db_path, limit=10_000)
    while len(events) and len(events) % 10_000 == 0:
        more = task_events.list_(db_path, since_id=events[-1]["id"], limit=10_000)
        if not more:
            break
        events += more
    per_card = outcomes(cards, events)
    by_key: dict[tuple, list[tuple[float, str, str]]] = defaultdict(list)
    for cid, outs in per_card.items():
        by_key[work_key(cards[cid]["meta"], cards[cid]["title"])].extend(outs)
    rows = []
    for key, outs in by_key.items():
        outs.sort()
        level, streak, recent = 1, 0, []
        for _, o, _ in outs:
            recent = (recent + [o])[-5:]
            if o == "pass":
                streak += 1
                if key[1] in AUTO_KINDS and level == 1 and streak >= TO_TWO:
                    level, streak = 2, 0
                elif key[1] in AUTO_KINDS and level == 2 and streak >= TO_THREE:
                    level, streak = 3, 0
            else:
                streak = 0
                if o == "escape" or (o == "fail" and recent.count("fail") >= 3):
                    level = max(0, level - 1)
        need = (f"{TO_TWO - streak} more first-try passes to level 2" if level == 1 and key[1] in AUTO_KINDS else
                f"{TO_THREE - streak} more first-try passes to level 3" if level == 2 else
                "stays at 1: only docs, tests and generated work go higher" if level == 1 else
                "first-try passes bring it back to 1" if level == 0 else "the top: a person still merges")
        rows.append({"project": key[0], "work_kind": key[1], "tier": key[2], "level": level, "means": LEVELS[level],
                     "passes": sum(1 for x in outs if x[1] == "pass"), "struggles": sum(1 for x in outs if x[1] == "struggle"),
                     "fails": sum(1 for x in outs if x[1] == "fail"), "escapes": sum(1 for x in outs if x[1] == "escape"),
                     "streak": streak, "next": need, "evidence": [{"card": c[:8], "outcome": o} for _, o, c in outs[-6:]]})
    rows.sort(key=lambda r: (r["project"], -r["level"], -(r["passes"] + r["fails"]), r["work_kind"]))
    levels = {cid: next((r["level"] for r in rows if (r["project"], r["work_kind"], r["tier"]) == work_key(c["meta"], c["title"])), 1)
              for cid, c in cards.items() if c["status"] not in ("done", "rejected")}
    return {"rows": rows, "levels": levels, "rules": LEVELS, "auto_kinds": list(AUTO_KINDS)}


_CACHE: dict[str, tuple[float, int, dict[str, int]]] = {}
EVERY = float(os.environ.get("TR_LADDER_EVERY", "60"))   # seconds between recomputing the levels on a busy board


def levels_cached(db_path: str, now: float | None = None) -> dict[str, int]:
    """Open cards' levels for the inbox (it asks every few seconds). Recomputed when the ledger changed, but at most once every
    ``EVERY`` seconds: the ladder reads the whole ledger (1.4 s for 50,000 cards on half a CPU), and on a busy board every write
    changes the ledger, so recomputing on each change made every inbox read rebuild it while writes waited (tools/loadtest.py).
    Levels are earned over many passes; a minute late is not wrong, and a card it has not seen yet counts as level 1."""
    import time as _time
    now = _time.time() if now is None else now
    hit = _CACHE.get(db_path)
    if hit and now - hit[0] < EVERY:
        return hit[2]
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        task_events.ensure(conn)
        top = conn.execute("SELECT coalesce(max(id), 0) FROM events").fetchone()[0]
    finally:
        conn.close()
    if hit and hit[1] == top:
        _CACHE[db_path] = (now, top, hit[2])
        return hit[2]
    _CACHE[db_path] = (now, top, ladder(db_path)["levels"])
    return _CACHE[db_path][2]
