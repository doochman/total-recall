"""Attachments on a task: screenshots and documents, kept beside the database.

One implementation for the Hive API (agents) and the Explorer (people): plain sqlite and the filesystem, given the database path.
A file is stored once under ``<db dir>/attachments/<sha256>`` and listed per task in ``task_attachments``; the row carries the
name, type and size, so the same picture on two cards costs one file. Nothing here trusts a file name: it is kept for display only
and never used as a path.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

MAX_BYTES = 15 * 1024 * 1024
# What a card may carry. The type is decided from the extension of the given name; the bytes are served back with it.
TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
    ".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8", ".json": "application/json", ".csv": "text/csv; charset=utf-8",
}


class AttachmentError(ValueError):
    """The upload was refused; the message says why."""


def _root(db_path: str) -> Path:
    root = Path(db_path).resolve().parent / "attachments"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=5)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS task_attachments (id TEXT PRIMARY KEY, task_id TEXT NOT NULL, name TEXT NOT NULL, "
        "content_type TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL, caption TEXT, added_by TEXT, created_at REAL NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS task_attachments_task ON task_attachments(task_id)")
    return conn


def _row(r: tuple) -> dict[str, Any]:
    return {"id": r[0], "task_id": r[1], "name": r[2], "content_type": r[3], "size": r[4], "sha256": r[5],
            "caption": r[6], "added_by": r[7], "created_at": r[8], "is_image": str(r[3]).startswith("image/")}


_COLS = "id, task_id, name, content_type, size, sha256, caption, added_by, created_at"


def add(db_path: str, task_id: str, name: str, data: bytes, caption: str = "", added_by: str = "api") -> dict[str, Any]:
    """Attach ``data`` to a task. Raises AttachmentError for an unknown task, an empty or oversized file, or a type a card may not carry."""
    name = os.path.basename(str(name or "").replace("\\", "/")).strip() or "attachment"
    ext = os.path.splitext(name)[1].lower()
    if ext not in TYPES:
        raise AttachmentError(f"a card cannot carry {ext or 'a file with no extension'}; allowed: {', '.join(sorted(TYPES))}")
    if not data:
        raise AttachmentError("the file is empty")
    if len(data) > MAX_BYTES:
        raise AttachmentError(f"the file is {len(data)} bytes; the limit is {MAX_BYTES}")
    conn = _conn(db_path)
    try:
        if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone() is None:
            raise AttachmentError("no such task")
        sha = hashlib.sha256(data).hexdigest()
        path = _root(db_path) / sha
        if not path.exists():
            tmp = path.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.replace(path)
        att_id = uuid.uuid4().hex
        conn.execute(f"INSERT INTO task_attachments({_COLS}) VALUES(?,?,?,?,?,?,?,?,?)",
                     (att_id, task_id, name[:200], TYPES[ext], len(data), sha, caption[:500], added_by[:80], time.time()))
        conn.execute("UPDATE tasks SET updated_at = updated_at WHERE id = ?", (task_id,))
        conn.commit()
        return get(db_path, att_id, _conn_=conn)  # type: ignore[return-value]
    finally:
        conn.close()


def get(db_path: str, att_id: str, _conn_: sqlite3.Connection | None = None) -> dict[str, Any] | None:
    conn = _conn_ or _conn(db_path)
    try:
        r = conn.execute(f"SELECT {_COLS} FROM task_attachments WHERE id = ?", (att_id,)).fetchone()
        return _row(r) if r else None
    finally:
        if _conn_ is None:
            conn.close()


def list_for(db_path: str, task_id: str) -> list[dict[str, Any]]:
    conn = _conn(db_path)
    try:
        return [_row(r) for r in conn.execute(f"SELECT {_COLS} FROM task_attachments WHERE task_id = ? ORDER BY created_at ASC", (task_id,))]
    finally:
        conn.close()


def counts(db_path: str) -> dict[str, int]:
    """How many attachments each task has, for the board's cards."""
    conn = _conn(db_path)
    try:
        return {r[0]: r[1] for r in conn.execute("SELECT task_id, COUNT(*) FROM task_attachments GROUP BY task_id")}
    finally:
        conn.close()


def read(db_path: str, att_id: str) -> tuple[dict[str, Any], bytes] | None:
    """The attachment and its bytes, or None when it does not exist."""
    meta = get(db_path, att_id)
    if meta is None:
        return None
    path = _root(db_path) / meta["sha256"]
    if not path.is_file():
        return None
    return meta, path.read_bytes()


def remove(db_path: str, att_id: str) -> bool:
    """Take an attachment off its card. The file goes when no card carries it any more."""
    conn = _conn(db_path)
    try:
        r = conn.execute("SELECT sha256 FROM task_attachments WHERE id = ?", (att_id,)).fetchone()
        if r is None:
            return False
        conn.execute("DELETE FROM task_attachments WHERE id = ?", (att_id,))
        conn.commit()
        if conn.execute("SELECT 1 FROM task_attachments WHERE sha256 = ?", (r[0],)).fetchone() is None:
            (_root(db_path) / r[0]).unlink(missing_ok=True)
        return True
    finally:
        conn.close()


def link_to(conn: sqlite3.Connection, source: str, target: str, by: str, at: float) -> dict[str, str]:
    """Put every attachment of one card on another too, on the caller's own connection: the bytes are stored once, so this is a
    link, not a copy. Returns {the attachment's id there: its id here}."""
    out = {}
    for r in conn.execute(f"SELECT {_COLS} FROM task_attachments WHERE task_id = ? ORDER BY created_at ASC", (source,)).fetchall():
        out[r[0]] = uuid.uuid4().hex
        conn.execute(f"INSERT INTO task_attachments({_COLS}) VALUES(?,?,?,?,?,?,?,?,?)", (out[r[0]], target, *r[2:7], r[7] or by[:80], at))
    return out


def unlink(conn: sqlite3.Connection, task_id: str, ids: list[str]) -> None:
    """Take links made by :func:`link_to` off again. The files stay: the card they came from still carries them."""
    for i in ids:
        conn.execute("DELETE FROM task_attachments WHERE id = ? AND task_id = ?", (i, task_id))


def remove_for_task(db_path: str, task_id: str) -> int:
    """Called when a task is deleted, so nothing is left orphaned."""
    n = 0
    for a in list_for(db_path, task_id):
        n += 1 if remove(db_path, a["id"]) else 0
    return n
