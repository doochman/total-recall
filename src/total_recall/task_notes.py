"""Comments on a task: the timeline where evidence, questions and decisions go, so the description stays the specification.

One implementation for the Hive API (agents) and the Explorer (people): plain sqlite, given the database path.
"""
from __future__ import annotations

import sqlite3
import time
import uuid
from typing import Any

from . import who

KINDS = ("note", "evidence", "question", "decision", "handover", "event", "opinion")
MAX_BODY = 20_000


class CommentError(ValueError):
    """The comment was refused; the message says why."""


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=5)
    conn.execute("CREATE TABLE IF NOT EXISTS task_comments (id TEXT PRIMARY KEY, task_id TEXT NOT NULL, at REAL NOT NULL, "
                 "author TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL)")
    conn.execute("CREATE INDEX IF NOT EXISTS task_comments_task ON task_comments(task_id, at)")
    conn.execute("CREATE INDEX IF NOT EXISTS task_comments_at ON task_comments(at)")   # a week of it (leaders.py)
    who.add_column(conn, "task_comments")   # the person and the AI behind each line (who.py), kept apart from the name on it
    return conn


def add(db_path: str, task_id: str, body: str, author: str = "api", kind: str = "note") -> dict[str, Any]:
    body = str(body or "").strip()
    if not body:
        raise CommentError("a comment needs some text")
    if len(body) > MAX_BODY:
        raise CommentError(f"a comment is at most {MAX_BODY} characters; attach a file for more")
    if kind not in KINDS:
        raise CommentError(f"kind must be one of {', '.join(KINDS)}")
    from .redact import redact
    body, found = redact(body)
    conn = _conn(db_path)
    try:
        if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone() is None:
            raise CommentError("no such task")
        row = (uuid.uuid4().hex, task_id, time.time(), str(author or "api")[:80], kind, body)
        conn.execute("INSERT INTO task_comments(id, task_id, at, author, kind, body, who) VALUES(?,?,?,?,?,?,?)", (*row, who.stamp()))
        if kind != "event":   # an event comment repeats, for people, what the ledger already holds
            from . import task_events
            task_events.record(conn, "comment", task_id, row[3], {"kind": kind, "comment": row[0]}, at=row[2])
        if found:   # the ledger says a secret was taken out, and what kind, never the value
            from . import task_events
            task_events.record(conn, "redacted", task_id, row[3], {"fields": ["comment"], "kinds": found, "comment": row[0]}, at=row[2])
        conn.commit()
        out: dict[str, Any] = dict(zip(("id", "task_id", "at", "author", "kind", "body"), row))
        if found:
            out["redacted"] = found
        return out
    finally:
        conn.close()


def list_for(db_path: str, task_id: str) -> list[dict[str, Any]]:
    conn = _conn(db_path)
    try:
        rows = conn.execute("SELECT id, task_id, at, author, kind, body, who FROM task_comments WHERE task_id = ? ORDER BY at ASC", (task_id,)).fetchall()
        names = who.Names(conn)
        return [{**dict(zip(("id", "task_id", "at", "author", "kind", "body"), r)), "who": who.line(r[6], r[3], names)} for r in rows]
    finally:
        conn.close()


def add_event(conn: sqlite3.Connection, task_id: str, body: str, author: str, at: float) -> None:
    """An event line on the caller's own connection, committed with the change it tells of (bulk.py). The table is there already."""
    conn.execute("INSERT INTO task_comments(id, task_id, at, author, kind, body, who) VALUES(?,?,?,?,'event',?,?)",
                 (uuid.uuid4().hex, task_id, at, author[:80], body[:MAX_BODY], who.stamp()))


def counts(db_path: str) -> dict[str, int]:
    conn = _conn(db_path)
    try:
        return {r[0]: r[1] for r in conn.execute("SELECT task_id, COUNT(*) FROM task_comments GROUP BY task_id")}
    finally:
        conn.close()


def remove_for_task(db_path: str, task_id: str) -> None:
    conn = _conn(db_path)
    try:
        conn.execute("DELETE FROM task_comments WHERE task_id = ?", (task_id,))
        conn.commit()
    finally:
        conn.close()


def event(db_path: str, task_id: str, body: str, author: str = "hive") -> None:
    """Write what happened to a task (claimed, released, moved) on its timeline. Never fails the action it records."""
    try:
        add(db_path, task_id, body, author, "event")
    except Exception:
        pass
