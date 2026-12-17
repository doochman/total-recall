"""Every attempt a runner makes at a card, so "the same recipe worked three times, move the card down a tier" has data.

``POST /api/attempts`` records one row (card, model, provider, tier, steps, seconds, outcome, reason); ``GET /api/attempts`` lists
them and ``GET /api/attempts/summary`` counts, per model and tier, the tries, the passes and the median number of steps.
``tr attempts [--model m]`` prints that summary.
"""
from __future__ import annotations

import sqlite3
import statistics
import time
from typing import Any

OUTCOMES = ("pass", "fail", "gave-back")
TIERS = ("local", "capable", "frontier")


class AttemptError(ValueError):
    pass


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=5)
    conn.execute("CREATE TABLE IF NOT EXISTS runner_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, card TEXT NOT NULL, "
                 "model TEXT NOT NULL, provider TEXT, tier TEXT, steps INTEGER, seconds REAL, outcome TEXT NOT NULL, reason TEXT)")
    return conn


def _num(v: Any, name: str, kind=float):
    if v in (None, ""):
        return None
    try:
        n = kind(v)
    except (TypeError, ValueError):
        raise AttemptError(f"{name} must be a number")
    if n < 0:
        raise AttemptError(f"{name} must not be negative")
    return n


def record(db_path: str, body: dict[str, Any]) -> dict[str, Any]:
    """One attempt. A failed attempt must say why: that is the part that is otherwise lost in three comments."""
    card, model = str(body.get("card") or "").strip(), str(body.get("model") or "").strip()
    outcome, reason = str(body.get("outcome") or "").strip(), str(body.get("reason") or "").strip()
    tier = str(body.get("tier") or "").strip()
    if not card or not model:
        raise AttemptError("an attempt needs a card and a model")
    if outcome not in OUTCOMES:
        raise AttemptError(f"outcome must be one of {', '.join(OUTCOMES)}")
    if outcome != "pass" and not reason:
        raise AttemptError("a failed or given-back attempt needs its reason")
    if tier and tier not in TIERS:
        raise AttemptError(f"tier must be one of {', '.join(TIERS)}")
    row = (time.time(), card[:64], model[:120], str(body.get("provider") or "")[:80], tier, _num(body.get("steps"), "steps", int),
           _num(body.get("seconds"), "seconds"), outcome, reason[:600])
    conn = _conn(db_path)
    try:
        cur = conn.execute("INSERT INTO runner_attempts(at, card, model, provider, tier, steps, seconds, outcome, reason) VALUES(?,?,?,?,?,?,?,?,?)", row)
        conn.commit()
        return {"id": cur.lastrowid, **dict(zip(("at", "card", "model", "provider", "tier", "steps", "seconds", "outcome", "reason"), row))}
    finally:
        conn.close()


def rows(db_path: str, model: str | None = None, card: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
    conn = _conn(db_path)
    try:
        q, args = "SELECT id, at, card, model, provider, tier, steps, seconds, outcome, reason FROM runner_attempts WHERE 1=1", []
        if model:
            q, args = q + " AND model = ?", args + [model]
        if card:
            q, args = q + " AND card LIKE ?", args + [card + "%"]
        cols = ("id", "at", "card", "model", "provider", "tier", "steps", "seconds", "outcome", "reason")
        return [dict(zip(cols, r)) for r in conn.execute(q + " ORDER BY id DESC LIMIT ?", args + [max(1, min(int(limit), 2000))])]
    finally:
        conn.close()


def summary(db_path: str, model: str | None = None) -> list[dict[str, Any]]:
    """Per model and tier: tries, passes, median steps, most tries first."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in rows(db_path, model, limit=2000):
        groups.setdefault((r["model"], r["tier"] or ""), []).append(r)
    out = []
    for (m, tier), rs in groups.items():
        steps = [r["steps"] for r in rs if r["steps"] is not None]
        out.append({"model": m, "tier": tier, "tries": len(rs), "passes": sum(r["outcome"] == "pass" for r in rs),
                    "cards": len({r["card"] for r in rs}), "median_steps": statistics.median(steps) if steps else None})
    return sorted(out, key=lambda s: (-s["tries"], s["model"]))
