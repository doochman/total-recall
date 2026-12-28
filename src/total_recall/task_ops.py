"""The one implementation of the task table: add, list, get, update, delete, history, projects.

Both servers use it. The Hive's ``MemoryStore`` calls these with its own connection, and the Explorer calls them with a connection it opens per
request, so a rule about a card (a status must be one of these, a title cannot be empty, metadata merges key by key, the previous text is kept
when the title or description changes, a stale edit is refused) is written once. Before this module the Explorer carried its own SQL for the same
table and the two had already drifted twice (project scoping, then the metadata merge).

Every function takes a ``sqlite3.Connection`` and commits what it writes.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from typing import Any

from . import who

STATUSES = frozenset({"todo", "in-progress", "needs-review", "done", "rejected"})
_COLS = "id, title, description, status, priority, branch, created_at, updated_at, metadata_json"


class Conflict(Exception):
    """The card changed since the caller read it. ``current`` is what it holds now."""

    def __init__(self, current: dict[str, Any]):
        super().__init__("conflict")
        self.current = current


def _row(r: Any) -> dict[str, Any]:
    return {"id": r[0], "title": r[1], "description": r[2], "status": r[3], "priority": r[4], "branch": r[5],
            "created_at": r[6], "updated_at": r[7], "metadata": json.loads(r[8]) if r[8] else {}}


def clean_metadata(conn: sqlite3.Connection, meta: dict[str, Any]) -> dict[str, Any]:
    """Put the fields every reader treats as a list into that shape, in place, and return ``meta``.

    Cards are written by people, agents and scripts, and one that stored ``blocked_by`` as a string once stopped the whole board
    (2026-12-09). So: ``blocked_by`` becomes a list of card ids (a string is split on commas and spaces; a short id that is the start
    of exactly one card's id becomes that id), and ``vision`` becomes a list of ``{label, url}`` (a bare address becomes one link).
    Anything that cannot be read as such is left alone for the linter to report.
    """
    b = meta.get("blocked_by")
    if isinstance(b, str):
        b = [x for x in b.replace(",", " ").split() if x]
    if isinstance(b, list):
        out: list[Any] = []
        for x in b:
            if isinstance(x, str) and 6 <= len(x) < 36:
                hit = conn.execute("SELECT id FROM tasks WHERE id LIKE ? LIMIT 2", (x.replace("%", "").replace("_", "") + "%",)).fetchall()
                x = hit[0][0] if len(hit) == 1 else x
            if x not in out:
                out.append(x)
        meta["blocked_by"] = out
    lens = meta.get("lenses")
    if isinstance(lens, str):
        lens = [x for x in lens.replace(",", " ").split() if x]
    if isinstance(lens, list):
        meta["lenses"] = list(dict.fromkeys(str(x).strip().lower() for x in lens if str(x).strip()))
    if "prs" in meta and meta["prs"] is not None:
        from .task_prs import clean as _clean_prs
        meta["prs"] = _clean_prs(meta["prs"])
    if isinstance(meta.get("horizon"), str):
        meta["horizon"] = {"parked": "park"}.get(meta["horizon"].strip().lower(), meta["horizon"].strip().lower())
    if isinstance(meta.get("value"), (str, float)) and re.fullmatch(r"\s*\d+(\.0+)?\s*", str(meta["value"])):       # a form sends "4"
        meta["value"] = int(float(meta["value"]))
    if meta.get("waits_for_pr") is not None:
        from . import task_prs
        if not task_prs.waits_problem(meta["waits_for_pr"]):
            meta["waits_for_pr"] = task_prs.waits(meta)
            if not meta["waits_for_pr"]:
                del meta["waits_for_pr"]
    if "for" in meta and meta["for"] is not None:   # who a card is addressed to: always a list of names or logins
        f = meta["for"]
        f = [f] if isinstance(f, str) else f if isinstance(f, list) else []
        meta["for"] = list(dict.fromkeys(str(x).strip() for x in f if str(x).strip()))
    v = meta.get("vision")
    if isinstance(v, (str, dict)):
        v = [v]
    if isinstance(v, list):
        meta["vision"] = [{"label": x.rsplit("/", 1)[-1] or x, "url": x} if isinstance(x, str) else x for x in v if x]
    return meta


def _check_given(meta: dict[str, Any] | None) -> None:
    """Refuse a value nobody can read, when it is written. What an older card holds already does not stop another edit."""
    if meta and meta.get("waits_for_pr") is not None:
        from . import task_prs
        problem = task_prs.waits_problem(meta["waits_for_pr"])
        if problem:
            raise ValueError(problem)


def add(conn: sqlite3.Connection, title: str, description: str = "", priority: int = 10, metadata: dict[str, Any] | None = None) -> str:
    """Add a card in ``todo``. Returns its id."""
    if not str(title or "").strip():
        raise ValueError("title must not be empty")
    if int(priority) < 1:
        raise ValueError("priority starts at 1 (lower is sooner)")
    _check_given(metadata)
    task_id, now = str(uuid.uuid4()), time.time()
    meta = clean_metadata(conn, dict(metadata or {}))
    from .redact import redact
    title, title_found = redact(str(title).strip())
    description, text_found = redact(description or "")
    conn.execute("INSERT INTO tasks(id, title, description, status, priority, branch, created_at, updated_at, metadata_json) VALUES (?, ?, ?, 'todo', ?, '', ?, ?, ?)",
                 (task_id, title, description, int(priority), now, now, json.dumps(meta)))
    who.made(conn, task_id, meta.get("created_by"))
    from . import task_events
    task_events.record(conn, "created", task_id, str(meta.get("created_by") or "api"),
                       {"project": meta.get("project"), "kind": meta.get("kind"), "priority": int(priority)}, at=now)
    _record_redaction(conn, task_id, str(meta.get("created_by") or "api"), title_found, text_found, now)
    conn.commit()
    return task_id


def list_(conn: sqlite3.Connection, status: str | None = None, limit: int = 100, project: str | None = None, q: str | None = None,
          offset: int = 0) -> list[dict[str, Any]]:
    """Cards by priority then age. ``project`` filters on ``metadata.project``; ``None`` returns every project. ``status`` is one
    status or ``open`` (not done, not rejected). ``q`` keeps cards whose title or text holds every word of it (case ignored),
    so a tool need not read the whole board to find one card; ``offset`` pages."""
    if status is not None and status != "open" and status not in STATUSES:
        raise ValueError(f"status must be open or one of {sorted(STATUSES)}, got {status!r}")
    clauses, params = [], []  # type: list[str], list[Any]
    if status == "open":
        clauses.append("status NOT IN ('done', 'rejected')")
    elif status:
        clauses.append("status = ?")
        params.append(status)
    for word in (q or "").lower().split()[:12]:
        clauses.append("instr(lower(title || ' ' || coalesce(description, '')), ?) > 0")
        params.append(word)
    if project:
        clauses.append("json_extract(metadata_json, '$.project') = ?")
        params.append(project)
    where = ("WHERE " + " AND ".join(clauses) + " ") if clauses else ""
    rows = conn.execute(f"SELECT {_COLS} FROM tasks {where}ORDER BY priority ASC, created_at ASC LIMIT ? OFFSET ?",
                        (*params, limit, max(0, offset))).fetchall()
    return [_row(r) for r in rows]


def get(conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    r = conn.execute(f"SELECT {_COLS} FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return _row(r) if r else None


def update(conn: sqlite3.Connection, task_id: str, *, status: str | None = None, branch: str | None = None, priority: int | None = None,
           description: str | None = None, title: str | None = None, metadata: dict[str, Any] | None = None, editor: str = "api",
           expected_updated_at: float | None = None, commit: bool = True) -> dict[str, Any] | None:
    """Change a card. Only the arguments given are written.

    ``metadata`` is merged key by key into what the card has (a null value removes the key). When the title or description changes the previous
    text is kept in ``task_revisions``. With ``expected_updated_at`` an edit made from a stale copy raises ``Conflict``. Returns ``None`` when there is
    no such card, else ``{"updated_at", "changed_status"}`` (the new status if it moved, so the caller can record the move on the timeline).
    A call that changes nothing returns the same shape with the old ``updated_at``. ``commit=False`` leaves the commit to the caller, so
    that many cards change together or not at all (bulk.py).
    """
    if status is not None and status not in STATUSES:
        raise ValueError(f"status must be one of {sorted(STATUSES)}")
    if title is not None and not title.strip():
        raise ValueError("title must not be empty")
    if priority is not None and int(priority) < 1:
        raise ValueError("priority starts at 1 (lower is sooner)")
    _check_given(metadata)
    row = conn.execute("SELECT title, description, status, updated_at, metadata_json, priority FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        return None
    from .redact import redact
    title_found: list[str] = []
    text_found: list[str] = []
    if title is not None:
        title, title_found = redact(title)
    if description is not None:
        description, text_found = redact(description)
    if expected_updated_at is not None and abs(float(expected_updated_at) - float(row[3])) > 1e-3:
        raise Conflict({"title": row[0], "description": row[1], "updated_at": row[3]})
    sets: list[str] = []
    vals: list[Any] = []
    if title is not None or description is not None:
        if (title is not None and title.strip() != row[0]) or (description is not None and description != row[1]):
            conn.execute("CREATE TABLE IF NOT EXISTS task_revisions (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, at REAL, title TEXT, description TEXT, editor TEXT)")
            conn.execute("INSERT INTO task_revisions(task_id, at, title, description, editor) VALUES(?,?,?,?,?)", (task_id, time.time(), row[0], row[1], editor))
    if title is not None:
        sets.append("title = ?")
        vals.append(title.strip())
    if status is not None:
        sets.append("status = ?")
        vals.append(status)
    if branch is not None:
        sets.append("branch = ?")
        vals.append(branch)
    if priority is not None:
        sets.append("priority = ?")
        vals.append(int(priority))
    if description is not None:
        sets.append("description = ?")
        vals.append(description)
    if status in ("done", "rejected", "needs-review") and status != row[2]:
        # a closed card, or one handed in for review, gives up its lease (claimed_by stays: the loop report credits it)
        current = json.loads(row[4]) if row[4] else {}
        if "lease_expires" in current or (metadata or {}).get("lease_expires") is not None:
            metadata = {**(metadata or {}), "lease_expires": None}
    if status is not None and status not in (row[2], "rejected") and '"joined_into"' in (row[4] or ""):
        metadata = {**(metadata or {}), "joined_into": None}        # opened again, it is a card of its own (task_join.py)
    if metadata is not None:
        merged = json.loads(row[4]) if row[4] else {}
        for key, value in metadata.items():
            if value is None:
                merged.pop(key, None)
            else:
                merged[key] = value
        clean_metadata(conn, merged)
        sets.append("metadata_json = ?")
        vals.append(json.dumps(merged))
    if not sets:
        return {"updated_at": row[3], "changed_status": None}
    now = time.time()
    sets.append("updated_at = ?")
    vals.extend([now, task_id])
    conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", vals)
    from . import task_events
    before = json.loads(row[4]) if row[4] else {}
    after = merged if metadata is not None else before
    who.held(conn, task_id, before, after)
    text_changed = (title is not None and title.strip() != row[0]) or (description is not None and description != row[1])
    for kind, data in task_events.changes(before, after, row[2], status, row[5], int(priority) if priority is not None else None, text_changed):
        actor = (after.get("claimed_by") if kind == "claimed" else (data.get("by") if kind in ("released", "lease_expired") else None)) or editor
        task_events.record(conn, kind, task_id, actor, data, at=now)
    _record_redaction(conn, task_id, editor, title_found, text_found, now)
    if commit:
        conn.commit()
    return {"updated_at": now, "changed_status": status if status is not None and status != row[2] else None}


def _record_redaction(conn: sqlite3.Connection, task_id: str, actor: str, title_found: list[str], text_found: list[str], at: float) -> None:
    """Note in the ledger that a secret was taken out of a card's title or description: which field and what kind, never the value."""
    if not (title_found or text_found):
        return
    from . import task_events
    fields = (["title"] if title_found else []) + (["description"] if text_found else [])
    task_events.record(conn, "redacted", task_id, actor, {"fields": fields, "kinds": list(dict.fromkeys(title_found + text_found))}, at=at)


def delete(conn: sqlite3.Connection, task_id: str, actor: str = "api") -> bool:
    cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    if cur.rowcount:
        from . import task_events
        task_events.record(conn, "deleted", task_id, actor, {})
        who.drop(conn, task_id)
    conn.commit()
    return cur.rowcount > 0


def history(conn: sqlite3.Connection, task_id: str, limit: int = 50) -> list[dict[str, Any]]:
    """Earlier titles and descriptions of a card, newest first."""
    try:
        rows = conn.execute("SELECT id, at, title, description, editor FROM task_revisions WHERE task_id = ? ORDER BY id DESC LIMIT ?", (task_id, limit)).fetchall()
    except sqlite3.OperationalError:  # no card has been edited yet, so the table does not exist
        return []
    return [{"id": r[0], "at": r[1], "title": r[2], "description": r[3], "editor": r[4]} for r in rows]


def projects(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The projects that have cards, with how many."""
    rows = conn.execute("SELECT json_extract(metadata_json, '$.project') AS project, COUNT(*) FROM tasks WHERE project IS NOT NULL GROUP BY project ORDER BY project ASC").fetchall()
    return [{"name": r[0], "count": r[1]} for r in rows]


def counts_by_status(conn: sqlite3.Connection) -> dict[str, int]:
    """How many cards are in each status."""
    return {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status")}


def reorder(conn: sqlite3.Connection, ordered_ids: list[str]) -> list[dict[str, Any]]:
    """Put the given cards in the given order by handing them the priorities they already hold, in that order.

    The priorities the cards have between them are kept (so the cards around them do not move) and made strictly increasing, so the order is
    exact even when two cards had the same priority. Returns the cards whose priority changed, as ``{id, priority}``. Unknown ids are ignored.
    """
    ids = [i for i in dict.fromkeys(ordered_ids)]
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    have = {r[0]: r[1] for r in conn.execute(f"SELECT id, priority FROM tasks WHERE id IN ({marks})", ids)}
    ids = [i for i in ids if i in have]
    slots = sorted(have[i] for i in ids)
    for k in range(1, len(slots)):
        slots[k] = max(slots[k], slots[k - 1] + 1)
    changed = []
    now = time.time()
    for card_id, prio in zip(ids, slots):
        if have[card_id] != prio:
            conn.execute("UPDATE tasks SET priority = ?, updated_at = ? WHERE id = ?", (prio, now, card_id))
            changed.append({"id": card_id, "priority": prio})
    conn.commit()
    return changed


class Ambiguous(ValueError):
    """A shortened id matches more than one card."""

    def __init__(self, prefix: str, ids: list[str]):
        super().__init__(f"{prefix} names more than one card: {', '.join(ids)}")
        self.ids = ids


def resolve_id(conn: sqlite3.Connection, id_or_prefix: str) -> str | None:
    """The card a full id or a prefix of at least six characters names; None when none does; ``Ambiguous`` when several do."""
    x = (id_or_prefix or "").strip().lower()
    if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (x,)).fetchone():
        return x
    if len(x) < 6 or not all(ch in "0123456789abcdef-" for ch in x):
        return None
    hits = [r[0] for r in conn.execute("SELECT id FROM tasks WHERE id LIKE ? LIMIT 5", (x + "%",))]
    if len(hits) > 1:
        raise Ambiguous(x, hits)
    return hits[0] if hits else None


class ShortIdPaths:
    """ASGI middleware: in a path that starts with ``prefix``, a shortened card id is replaced by the full one before routing,
    so every route that takes a card id also takes the eight characters people read. Two matches answer 409 naming them."""

    _HEXISH = re.compile(r"^[0-9a-f-]{6,35}$")

    def __init__(self, app, db_path: str, prefix: str = "/api/tasks/"):
        self.app, self.db_path, self.prefix = app, db_path, prefix

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope.get("type") == "http" else ""
        if path.startswith(self.prefix):
            head, _, rest = path[len(self.prefix):].partition("/")
            if self._HEXISH.match(head):
                conn = sqlite3.connect(self.db_path, timeout=5)
                try:
                    full = resolve_id(conn, head)
                except Ambiguous as exc:
                    body = json.dumps({"detail": str(exc), "error": str(exc), "candidates": exc.ids}).encode()
                    await send({"type": "http.response.start", "status": 409, "headers": [(b"content-type", b"application/json")]})
                    await send({"type": "http.response.body", "body": body})
                    return
                except sqlite3.Error:
                    full = None
                finally:
                    conn.close()
                if full and full != head:
                    new = self.prefix + full + ("/" + rest if rest else "")
                    scope = dict(scope, path=new, raw_path=new.encode())
        await self.app(scope, receive, send)
