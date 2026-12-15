"""A clock and named timers for agents that work in loops.

An agent's own sense of time is unreliable: a sandboxed shell clock can stall, and a model has none. The Hive's clock is the
one every participant shares. A timer is a name, a start and an end: "work for 50 minutes" becomes
``POST /api/timers/my-loop?minutes=50``, and each turn of the loop asks ``GET /api/timers/my-loop`` how long is left.
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from typing import Any


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=5)
    conn.execute("CREATE TABLE IF NOT EXISTS timers (name TEXT PRIMARY KEY, started_at REAL NOT NULL, ends_at REAL NOT NULL, owner TEXT, note TEXT)")
    return conn


def now() -> dict[str, Any]:
    t = time.time()
    return {"now": t, "iso": datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")}


def _view(row: tuple, t: float | None = None) -> dict[str, Any]:
    t = time.time() if t is None else t
    name, started, ends, owner, note = row
    return {"name": name, "owner": owner, "note": note, "started_at": started, "ends_at": ends, "now": t,
            "elapsed_seconds": round(t - started, 1), "remaining_seconds": round(max(0.0, ends - t), 1),
            "elapsed_minutes": round((t - started) / 60, 1), "remaining_minutes": round(max(0.0, ends - t) / 60, 1),
            "expired": t >= ends}


def start(db_path: str, name: str, minutes: float, owner: str = "", note: str = "") -> dict[str, Any]:
    """Start (or restart) a timer. Raises ValueError for a name or a length that makes no sense."""
    name = str(name or "").strip()
    if not name or len(name) > 80 or "/" in name:
        raise ValueError("a timer needs a short name without slashes")
    if not (0 < float(minutes) <= 7 * 24 * 60):
        raise ValueError("minutes must be more than 0 and at most one week")
    t = time.time()
    conn = _conn(db_path)
    try:
        conn.execute("INSERT INTO timers(name, started_at, ends_at, owner, note) VALUES(?,?,?,?,?) "
                     "ON CONFLICT(name) DO UPDATE SET started_at=excluded.started_at, ends_at=excluded.ends_at, owner=excluded.owner, note=excluded.note",
                     (name, t, t + float(minutes) * 60, owner[:80], note[:300]))
        conn.commit()
        return _view((name, t, t + float(minutes) * 60, owner[:80], note[:300]), t)
    finally:
        conn.close()


def get(db_path: str, name: str) -> dict[str, Any] | None:
    conn = _conn(db_path)
    try:
        r = conn.execute("SELECT name, started_at, ends_at, owner, note FROM timers WHERE name = ?", (name,)).fetchone()
        return _view(r) if r else None
    finally:
        conn.close()


def running(db_path: str) -> list[dict[str, Any]]:
    """Timers that have not run out, soonest to end first."""
    conn = _conn(db_path)
    try:
        t = time.time()
        rows = conn.execute("SELECT name, started_at, ends_at, owner, note FROM timers WHERE ends_at > ? ORDER BY ends_at ASC", (t,)).fetchall()
        return [_view(r, t) for r in rows]
    finally:
        conn.close()


def stop(db_path: str, name: str) -> bool:
    conn = _conn(db_path)
    try:
        cur = conn.execute("DELETE FROM timers WHERE name = ?", (name,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
