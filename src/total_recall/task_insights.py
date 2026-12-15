"""How work flows, from the timeline that already exists: how long decisions wait on a person, lead and cycle time, give-backs,
and what each agent claimed, finished and gave back. Read only."""
from __future__ import annotations

import json
import re
import sqlite3
import statistics
import time
from collections import defaultdict
from typing import Any

CLAIM = re.compile(r"^(?:Claimed|Started) by \*\*([^*]+)\*\*")


def _median_hours(xs: list[float]) -> float | None:
    xs = [x for x in xs if x is not None and x >= 0]
    return round(statistics.median(xs) / 3600, 1) if xs else None


def insights(db_path: str, project: str | None = None, since: float | None = None, now: float | None = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    since = now - 14 * 86400 if since is None else since
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        cards = []
        for r in conn.execute("SELECT id, title, status, created_at, updated_at, metadata_json FROM tasks"):
            try:
                meta = json.loads(r[5] or "{}")
            except ValueError:
                meta = {}
            if project and (meta or {}).get("project") != project:
                continue
            cards.append({"id": r[0], "title": r[1], "status": r[2], "created": r[3] or 0, "updated": r[4] or 0, "meta": meta if isinstance(meta, dict) else {}})
        ids = {c["id"] for c in cards}
        notes: dict[str, list] = defaultdict(list)
        try:
            for tid, at, author, kind, body in conn.execute("SELECT task_id, at, author, kind, body FROM task_comments ORDER BY at"):
                if tid in ids:
                    notes[tid].append((at, author, kind, body))
        except sqlite3.OperationalError:
            pass
    finally:
        conn.close()

    lead, cycle, waits, you_waits, releases = [], [], [], [], []
    agents: dict[str, dict[str, int]] = defaultdict(lambda: {"claimed": 0, "done": 0, "given_back": 0})
    per_day: dict[str, int] = defaultdict(int)
    for c in cards:
        m, tl = c["meta"], notes.get(c["id"], [])
        done_at = next((at for at, _, k, b in reversed(tl) if k == "event" and b.startswith("Moved to **done**")), None)
        if c["status"] == "done" and done_at is None:
            done_at = c["updated"]
        d = m.get("decision")
        if isinstance(d, dict) and d.get("at") and float(d["at"]) >= since:
            waits.append(float(d["at"]) - c["created"])
        if (m.get("kind") == "you" or c["title"].upper().startswith("YOU ")) and done_at and done_at >= since and not isinstance(d, dict):
            you_waits.append(done_at - c["created"])
        claims = [(at, CLAIM.match(b).group(1)) for at, _, k, b in tl if k == "event" and CLAIM.match(b) and at >= since]
        gave = [(at, a) for at, a, k, b in tl if k == "question" and b.startswith("**Given back.**") and at >= since]
        for _, who in claims:
            agents[who]["claimed"] += 1
        for _, who in gave:
            agents[who]["given_back"] += 1
        if c["status"] == "done" and done_at and done_at >= since and not isinstance(d, dict):
            lead.append(done_at - c["created"])
            first = min((at for at, _ in claims), default=None)
            if first is not None:
                cycle.append(done_at - first)
            who = m.get("claimed_by") or (claims[-1][1] if claims else None)
            if who:
                agents[who]["done"] += 1
            releases.append(len(gave))
            per_day[time.strftime("%Y-%m-%d", time.localtime(done_at))] += 1
    days = [time.strftime("%Y-%m-%d", time.localtime(now - i * 86400)) for i in range(13, -1, -1)] if since >= now - 15 * 86400 else sorted(per_day)
    return {
        "project": project, "since": since, "until": now,
        "decisions": {"answered": len(waits), "median_wait_hours": _median_hours(waits), "longest_wait_hours": round(max(waits) / 3600, 1) if waits else None},
        "person_steps": {"done": len(you_waits), "median_wait_hours": _median_hours(you_waits)},
        "work": {"done": len(lead), "median_lead_hours": _median_hours(lead), "median_cycle_hours": _median_hours(cycle),
                 "given_back_per_card": round(sum(releases) / len(releases), 2) if releases else None},
        "agents": dict(sorted(agents.items(), key=lambda kv: -(kv[1]["done"] + kv[1]["claimed"]))),
        "done_per_day": [{"day": d, "done": per_day.get(d, 0)} for d in days],
    }
