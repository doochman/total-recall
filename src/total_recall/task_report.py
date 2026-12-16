"""The loop report: what a timed loop did, in one place, read from what the Hive already recorded.

After an unattended loop a person should read one card, not twelve. ``build`` looks at a window of time (a named timer's, or any
``since``) and lists, with ids, what was **done** (or handed in for review), what was **given back** and why, which **decisions** were raised and answered, which
cards were **discovered**, and what is **still held**. ``markdown`` writes it as a comment body. Nothing here is inferred: every line comes
from a status move, a release, a card's creation time or a decision, all of which the Hive recorded when they happened.
"""
from __future__ import annotations

import re
import sqlite3
import time
from typing import Any

from . import task_clock


def _label(task: dict[str, Any]) -> dict[str, str]:
    return {"id": task["id"], "short": task["id"][:8], "title": task["title"], "project": (task.get("metadata") or {}).get("project", "")}


def build(conn: sqlite3.Connection, db_path: str, since: float, until: float | None = None, project: str | None = None) -> dict[str, Any]:
    """The report for the window ``since`` to ``until`` (default now). ``project`` limits it to one backlog."""
    until = time.time() if until is None else until
    conn.row_factory = None
    cols = "id, title, description, status, priority, branch, created_at, updated_at, metadata_json"
    import json
    tasks = {r[0]: {"id": r[0], "title": r[1], "status": r[3], "created_at": r[6], "updated_at": r[7], "metadata": json.loads(r[8] or "{}")}
             for r in conn.execute(f"SELECT {cols} FROM tasks")}
    if project:
        tasks = {k: v for k, v in tasks.items() if v["metadata"].get("project") == project}
    try:
        comments = conn.execute("SELECT task_id, at, author, kind, body FROM task_comments WHERE at >= ? AND at <= ? ORDER BY at", (since, until)).fetchall()
    except sqlite3.OperationalError:
        comments = []

    done, released, claimed = {}, {}, {}
    last_evidence: dict[str, str] = {}
    for tid, at, author, kind, body in comments:
        if tid not in tasks:
            continue
        moved = re.search(r"Moved to \*\*([a-z-]+)\*\*", body) if kind == "event" else None
        if moved and moved.group(1) in ("done", "needs-review"):
            # an agent's done hands the card in for review: for the loop it is finished work, marked as waiting for a person
            done[tid] = {**_label(tasks[tid]), "by": author, "at": at, "in_review": moved.group(1) == "needs-review"}
            released.pop(tid, None)  # given back and then done in the same window counts as done
        elif moved:
            done.pop(tid, None)  # done and then reopened in the same window is not done
        elif kind == "event" and body.startswith("Claimed by"):
            claimed[tid] = author
        elif kind == "question" and body.startswith("**Given back"):
            released[tid] = {**_label(tasks[tid]), "by": author, "at": at, "reason": body.replace("**Given back.**", "").strip()[:300]}
            done.pop(tid, None)
        elif kind == "evidence":
            last_evidence[tid] = body.strip().splitlines()[0][:240] if body.strip() else ""
    for tid, row in done.items():
        row["evidence"] = last_evidence.get(tid, "")
        # the status move is written by the Hive; the work was done by whoever held the card, when there was a claim
        row["by"] = tasks[tid]["metadata"].get("claimed_by") or row["by"]
    # The comments are read in order, so each card is in at most one of the two lists: whichever happened last. A card whose status
    # was changed outside the timeline (a decision closes its card without a "Moved to" event) is trusted as it stands now.
    done = {tid: {**row, "in_review": tasks[tid]["status"] == "needs-review"} for tid, row in done.items()
            if tasks[tid]["status"] in ("done", "needs-review")}

    created = [t for t in tasks.values() if since <= t["created_at"] <= until]
    raised = [_label(t) for t in created if t["metadata"].get("kind") == "decide"]
    discovered = [_label(t) for t in created if t["metadata"].get("kind") not in ("decide", "map")]
    answered = [{**_label(t), "choice": t["metadata"]["decision"].get("label", ""), "text": t["metadata"]["decision"].get("text", "")}
                for t in tasks.values() if (t["metadata"].get("decision") or {}).get("at", 0) >= since]
    # Held: in progress and either claimed or touched in this window; a card left in progress long before the loop is not this loop's.
    held = [{**_label(t), "by": t["metadata"].get("claimed_by", "")} for t in tasks.values()
            if t["status"] == "in-progress" and (t["metadata"].get("claimed_by") or t["updated_at"] >= since)]
    return {"since": since, "until": until, "minutes": round((until - since) / 60, 1), "project": project,
            "done": sorted(done.values(), key=lambda r: r["at"]), "released": sorted(released.values(), key=lambda r: r["at"]),
            "decisions_raised": raised, "decisions_answered": answered, "discovered": discovered, "held": held,
            "claimed": len(claimed)}


def markdown(report: dict[str, Any], title: str = "Loop report") -> str:
    """The report as a comment body."""
    def section(name: str, rows: list, line) -> str:
        return f"**{name} ({len(rows)})**\n" + ("\n".join(line(x) for x in rows) or "_none_") + "\n"

    def done(x):
        return (f"- `{x['short']}` {x['title']} _by {x['by']}_" + (" (in review)" if x.get("in_review") else "")
                + (f" — {x['evidence']}" if x["evidence"] else ""))

    def answered(x):
        return f"- `{x['short']}` {x['title']} → **{x['choice']}**" + (f" ({x['text']})" if x["text"] else "")

    def held(x):
        return f"- `{x['short']}` {x['title']}" + (f" _by {x['by']}_" if x["by"] else "")

    r = report
    head = f"{r['minutes']} minutes" + (f" · {r['project']}" if r["project"] else "") + f" · {r['claimed']} cards claimed"
    return "\n".join([
        f"## {title}", "", head, "",
        section("Done", r["done"], done),
        section("Given back", r["released"], lambda x: f"- `{x['short']}` {x['title']} _by {x['by']}_ — {x['reason']}"),
        section("Decisions raised", r["decisions_raised"], lambda x: f"- `{x['short']}` {x['title']}"),
        section("Decisions answered", r["decisions_answered"], answered),
        section("Discovered", r["discovered"], lambda x: f"- `{x['short']}` {x['title']}"),
        section("Still held", r["held"], held),
    ])


def for_timer(conn: sqlite3.Connection, db_path: str, name: str, project: str | None = None) -> dict[str, Any] | None:
    """The report for a named timer's window; None when there is no such timer."""
    t = task_clock.get(db_path, name)
    if t is None:
        return None
    rep = build(conn, db_path, t["started_at"], min(time.time(), t["ends_at"]) if t["expired"] else None, project)
    rep["timer"] = {"name": name, "owner": t["owner"], "minutes_planned": round((t["ends_at"] - t["started_at"]) / 60, 1), "expired": t["expired"]}
    return rep
