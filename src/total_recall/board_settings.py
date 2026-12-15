"""Settings of a board that the host changes on the board itself (Settings): for now its epics. Kept in the backlog's database
(table ``board_settings``, one JSON value per key), so they travel with the cards in a backup."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any

MAX_EPICS = 26


def _db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10)
    conn.execute("CREATE TABLE IF NOT EXISTS board_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL, updated_by TEXT)")
    return conn


def get(db_path: str, key: str, default: Any = None) -> Any:
    conn = _db(db_path)
    try:
        row = conn.execute("SELECT value FROM board_settings WHERE key = ?", (key,)).fetchone()
    finally:
        conn.close()
    return json.loads(row[0]) if row else default


def put(db_path: str, key: str, value: Any, by: str = "") -> None:
    conn = _db(db_path)
    try:
        conn.execute("INSERT INTO board_settings (key, value, updated_at, updated_by) VALUES (?, ?, ?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at, updated_by = excluded.updated_by",
                     (key, json.dumps(value), time.time(), by))
        conn.commit()
    finally:
        conn.close()


def clean_epics(value: Any) -> dict[str, str]:
    """{letter: name}: a short code (1 to 3 letters or digits, upper case) and a name of at most 80 characters, in the order given."""
    if not isinstance(value, dict):
        raise ValueError("epics is an object of {code: name}")
    out: dict[str, str] = {}
    for code, name in value.items():
        code = str(code).strip().upper()
        name = " ".join(str(name or "").split())[:80]
        if not re.fullmatch(r"[A-Z0-9]{1,3}", code):
            raise ValueError(f"an epic's code is one to three letters or digits, not {code!r}")
        if not name:
            raise ValueError(f"epic {code} needs a name")
        out[code] = name
    if len(out) > MAX_EPICS:
        raise ValueError(f"at most {MAX_EPICS} epics")
    return out


# ── A board's links ─────────────────────────────────────────────────────────────────────────────────────────────────
# Each board (a project) carries the places a person or an agent working its cards needs: its architecture page, the
# running target UI/UX, its docs and README, its repository and its deployed environments. They are data on the board
# (key ``links:<project>``), never part of Total Recall's code, and they reach the board, the card drawer and every
# agent's context pack.
LINK_KINDS = {
    "architecture": "Architecture",
    "target": "Target UI/UX",
    "docs": "Docs",
    "readme": "README",
    "environment": "Environment",
    "repo": "Repository",
    "board": "Backlog view",
    "other": "Link",
}
MAX_LINKS = 24


def links_key(project: str) -> str:
    return f"links:{project}"


def clean_links(value: Any) -> list[dict[str, str]]:
    """A board's links: up to 24 of {kind, label, url, note?}, http(s) only, in the order given."""
    if not isinstance(value, list):
        raise ValueError("links is a list of {kind, label, url}")
    out: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("each link is {kind, label, url}")
        kind = str(item.get("kind") or "other").strip().lower()
        label = " ".join(str(item.get("label") or "").split())[:60]
        url = str(item.get("url") or "").strip()
        note = " ".join(str(item.get("note") or "").split())[:140]
        if kind not in LINK_KINDS:
            raise ValueError(f"a link's kind is one of {', '.join(LINK_KINDS)}, not {kind!r}")
        if not re.fullmatch(r"https?://[^\s<>\"']{1,500}", url):
            raise ValueError(f"a link is an http or https address, not {url[:60]!r}")
        if not label:
            raise ValueError(f"the link to {url[:60]} needs a label")
        link = {"kind": kind, "label": label, "url": url}
        if note:
            link["note"] = note
        out.append(link)
    if len(out) > MAX_LINKS:
        raise ValueError(f"at most {MAX_LINKS} links per board")
    return out


def board_links(db_path: str, project: str | None) -> list[dict[str, str]]:
    """The links of one board, or [] (no board, or none set)."""
    if not project:
        return []
    return get(db_path, links_key(project), []) or []


def all_board_links(db_path: str) -> dict[str, list[dict[str, str]]]:
    """Every board's links, {project: links}."""
    conn = _db(db_path)
    try:
        rows = conn.execute("SELECT key, value FROM board_settings WHERE key LIKE 'links:%'").fetchall()
    finally:
        conn.close()
    return {k.split(":", 1)[1]: json.loads(v) for k, v in rows}


def links_markdown(links: list[dict[str, str]]) -> str:
    """The links as a short markdown list, the way a context pack shows them."""
    return "\n".join(f"- {LINK_KINDS.get(x['kind'], 'Link')}: [{x['label']}]({x['url']})" + (f" ({x['note']})" if x.get("note") else "")
                     for x in links)
