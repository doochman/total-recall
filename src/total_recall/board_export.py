"""A board's whole record, to take anywhere: every card with its comments, attachments (listed, not their bytes), decisions and the
ledger, as JSON; or the board as Markdown a person can read. Nothing locks a team in: GET /api/export, ``tr-board export``.

The JSON is versioned (``format``) so a later importer can read an old export. Attachments' bytes stay in the backup
(scripts/tr-backup); the export names them with their size and id.
"""
from __future__ import annotations

import sqlite3
import time
from typing import Any

FORMAT = "total-recall-export/1"
ORDER = ("in-progress", "todo", "blocked", "review", "done", "rejected")


def export(db_path: str, project: str | None = None, ledger: bool = True) -> dict[str, Any]:
    """Every card of ``project`` (every project when None), each with its comments and attachments, and the ledger's events for them."""
    from . import task_events, task_files, task_notes, task_ops
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        cards = task_ops.list_(conn, None, 10_000_000, project)
    finally:
        conn.close()
    ids = {c["id"] for c in cards}
    for c in cards:
        c["comments"] = task_notes.list_for(db_path, c["id"])
        try:
            c["attachments"] = [{k: a.get(k) for k in ("id", "name", "content_type", "size", "sha256", "caption", "added_by", "created_at")}
                                for a in task_files.list_for(db_path, c["id"])]
        except sqlite3.Error:
            c["attachments"] = []
    events: list[dict[str, Any]] = []
    if ledger:
        since = 0
        while True:
            page = task_events.list_(db_path, None, None, since, 10_000)
            events += [e for e in page if project is None or e.get("card") in ids]
            if len(page) < 10_000:
                break
            since = page[-1]["id"]
    projects = sorted({str((c.get("metadata") or {}).get("project") or "") for c in cards} - {""})
    return {"format": FORMAT, "exported_at": time.time(), "project": project, "projects": projects,
            "counts": {"cards": len(cards), "comments": sum(len(c["comments"]) for c in cards), "events": len(events)},
            "cards": cards, "events": events}


def _when(t: float | None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t)) if t else "-"


def markdown(data: dict[str, Any]) -> str:
    """The board as a document: cards grouped by status, each with its accept line, decision and comments."""
    title = data.get("project") or "every board"
    out = [f"# {title}", "", f"Exported {_when(data['exported_at'])} from Total Recall: {data['counts']['cards']} cards, "
           f"{data['counts']['comments']} comments.", ""]
    by: dict[str, list[dict[str, Any]]] = {}
    for c in data["cards"]:
        by.setdefault(c["status"], []).append(c)
    for status in [s for s in ORDER if s in by] + sorted(set(by) - set(ORDER)):
        out += [f"## {status.capitalize()} ({len(by[status])})", ""]
        for c in by[status]:
            m = c.get("metadata") or {}
            out.append(f"### {c['title']}")
            out.append("")
            facts = [f"`{c['id'][:8]}`", f"priority {c['priority']}", f"created {_when(c.get('created_at'))}"]
            if data.get("project") is None and m.get("project"):
                facts.append(f"board {m['project']}")
            if m.get("claimed_by"):
                facts.append(f"held by {m['claimed_by']}")
            out += [" · ".join(facts), ""]
            if (c.get("description") or "").strip():
                out += [c["description"].strip(), ""]
            if m.get("accept"):
                out += [f"**Accept.** {m['accept']}", ""]
            if m.get("options"):
                out.append("**Options.**")
                for o in m["options"]:
                    if isinstance(o, dict):
                        star = " (recommended)" if o.get("key") == m.get("recommended") else ""
                        out.append(f"- {o.get('key')}: {o.get('label', '')}{star}")
                out.append("")
            if m.get("decision"):
                d = m["decision"]
                out += [f"**Decided:** {d.get('label')}" + (f". {d['text']}" if d.get("text") else "") + f" ({d.get('by')}, {_when(d.get('at'))})", ""]
            for n in c.get("comments") or []:
                body = str(n.get("body") or "").strip().replace("\n", "\n  ")
                out.append(f"- {_when(n.get('at'))} **{n.get('author')}** ({n.get('kind')}): {body}")
            if c.get("comments"):
                out.append("")
            for a in c.get("attachments") or []:
                out.append(f"- attachment: {a.get('name')} ({a.get('size', '?')} bytes, `{str(a.get('id'))[:8]}`)")
            if c.get("attachments"):
                out.append("")
    return "\n".join(out).rstrip() + "\n"
