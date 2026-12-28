"""A person's own token on the Hive: their agent works only on the boards they were invited to, as they would on the board.

Someone invited to the board gets a personal link (people.py). The token in that link is also a Bearer token for the Hive, so a
teammate's own Claude Code, through the work MCP or ``tr`` (``HIVE_TOKEN``), acts as that person:

* what it may do is the person's role: viewers and guests read; maintainers claim, edit, comment and post evidence; deleting a
  card, the memory library, the night shift and bulk changes stay with admins;
* it sees only the person's boards: a card of another board answers 404, a list must name one of their boards (with exactly one,
  it is filled in), and a card it creates or moves must stay on them;
* it never answers a decision: that is a person's, on the board (agents have no decide tool, and the API refuses it too);
* what it does carries the person's name: ``agent`` on a claim, a heartbeat or a give-back, the author of a comment, and every
  ``by`` and ``created_by``, become ``<agent> (<name>)``, so the ledger says whose agent did it. The person and the AI are also kept as two
  facts of their own (who.py), from the token and never from what the caller claims.

A shared token from the environment (``HIVE_SECRET`` and the others) is the operator's own: it keeps full access, as before.
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qsl, urlencode

from . import people, who

# Routes a person's token may use at all (everything else is the memory library, the night shift or the server's own business).
_ALLOWED = re.compile(
    r"^/mcp/work$|^/api/(tasks(/.*)?|attachments/[^/]+|projects/[^/]+/links|links|who|roles|boards(/[A-Za-z0-9._-]+(/access|/webhooks(/[a-f0-9]+(/test)?)?)?)?|teams(/[A-Za-z0-9._-]+)?|portfolio|request-boards|schema|lint|inbox|groom|insights|leaderboard|pilot|prs|loose-ends|events|ladder|clock|export|news|news/seen|timers/.*)$")
# Board-wide views: they must name one of the person's boards. (/api/leaderboard counts all of theirs, and only theirs: leaders.py.)
_NEEDS_PROJECT = re.compile(r"^/api/(tasks|inbox|groom|insights|pilot|prs|loose-ends|lint|ladder|export|who|tasks/next)$")
_CARD = re.compile(r"^/api/tasks/(?!next$|draft$|reorder$|similar$)([^/]+)(/.*)?$")
_ATTACHMENT = re.compile(r"^/api/attachments/([^/]+)$")
_LINKS = re.compile(r"^/api/projects/([^/]+)/links$")
_BOARD = re.compile(r"^/api/boards/([^/]+)(/access|/webhooks(/[^/]+(/test)?)?)?$")


def capability(method: str, path: str) -> str:
    """What a call needs, in people.py's words."""
    if method in ("GET", "HEAD") or path in ("/mcp/work", "/api/news/seen", "/api/tasks/similar"):   # what you have read is a note about yourself; a look changes nothing
        # The work MCP over HTTP is only a door: each tool calls the REST routes with the same token, and those are checked.
        return "read"
    if method == "DELETE" and (path.startswith("/api/tasks/") or path.startswith("/api/attachments/")):
        return "delete"
    if path.endswith("/comments") and method == "POST":
        return "comment"
    if path.endswith("/decide"):
        return "decide"
    return "edit"


def project_of_card(db_path: str, ref: str) -> tuple[bool, str | None]:
    """(found, project) for a card id or its short form."""
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        rows = conn.execute("SELECT metadata_json FROM tasks WHERE id = ? OR id LIKE ? LIMIT 2", (ref, ref + "%")).fetchall()
    except sqlite3.Error:
        return False, None
    finally:
        conn.close()
    if len(rows) != 1:
        return False, None
    try:
        return True, (json.loads(rows[0][0] or "{}") or {}).get("project")
    except ValueError:
        return True, None


def card_meta(db_path: str, ref: str) -> tuple[bool, dict[str, Any]]:
    """(found, metadata) for a card id or its short form."""
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        rows = conn.execute("SELECT metadata_json FROM tasks WHERE id = ? OR id LIKE ? LIMIT 2", (ref, ref + "%")).fetchall()
    except sqlite3.Error:
        return False, {}
    finally:
        conn.close()
    if len(rows) != 1:
        return False, {}
    try:
        meta = json.loads(rows[0][0] or "{}") or {}
    except ValueError:
        meta = {}
    return True, meta if isinstance(meta, dict) else {}


def project_of_attachment(db_path: str, att_id: str) -> tuple[bool, str | None]:
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        row = conn.execute("SELECT task_id FROM task_attachments WHERE id = ?", (att_id,)).fetchone()
    except sqlite3.Error:
        row = None
    finally:
        conn.close()
    return project_of_card(db_path, row[0]) if row else (False, None)


def holder_of(db_path: str, ref: str) -> str | None:
    """Who holds a card on a lease that has not run out, if anyone."""
    import time
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        rows = conn.execute("SELECT status, metadata_json FROM tasks WHERE id = ? OR id LIKE ? LIMIT 2", (ref, ref + "%")).fetchall()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    if len(rows) != 1 or rows[0][0] != "in-progress":
        return None
    try:
        meta = json.loads(rows[0][1] or "{}") or {}
    except ValueError:
        return None
    return meta.get("claimed_by") if (meta.get("lease_expires") or 0) > time.time() else None


def _signed(value: str, person: dict[str, Any]) -> str:
    name = person.get("name") or person.get("login") or "someone"
    value = (value or "agent").strip()
    return value if value.endswith(f"({name})") else f"{value} ({name})"


class PersonScope:
    """ASGI middleware for the Hive. Only a request whose Bearer token is a person's personal link is touched."""

    def __init__(self, app: Callable, db_path: str, operator_tokens: Callable[[], set[str]]):
        self.app, self.db_path, self.operator_tokens = app, db_path, operator_tokens

    async def __call__(self, scope: dict, receive: Callable[[], Awaitable[dict]], send: Callable) -> None:
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        auth = headers.get("authorization", "")
        token = auth[7:].strip() if auth.startswith("Bearer ") else ""
        person = people.by_token(self.db_path, token) if token and token not in self.operator_tokens() else None
        who.CURRENT.set(who.caller(self.db_path, headers, person))
        if not person:
            return await self.app(scope, receive, send)
        method, path = scope.get("method", "GET"), scope.get("path", "")
        refuse = await self._refusal(person, method, path, scope)
        if refuse:
            return await self._json(send, *refuse)
        # Sign what the agent does with the person's name, and check a card's board in the body of a create or an edit.
        query = dict(parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True))
        if "agent" in query or path == "/api/tasks/next":
            query["agent"] = _signed(query.get("agent", ""), person)
        if "by" in query:
            query["by"] = _signed(query["by"], person)
        if "author" in query:
            query["author"] = _signed(query["author"], person)
        scope = dict(scope, query_string=urlencode(query).encode("latin-1"))
        scope.setdefault("state", {})["tr_person"] = person
        if method in ("POST", "PATCH", "PUT") and (path == "/api/tasks" or _CARD.match(path)):
            body = b""
            more = True
            while more:
                msg = await receive()
                body += msg.get("body", b"")
                more = msg.get("more_body", False)
            try:
                doc = json.loads(body or b"{}")
            except ValueError:
                doc = None
            if isinstance(doc, dict):
                moved = doc.get("project") or ((doc.get("metadata") or {}).get("project") if isinstance(doc.get("metadata"), dict) else None)
                if path == "/api/tasks" and not moved:
                    moved = self._only_board(person)
                    if moved:
                        doc["project"] = moved
                if moved and not people.sees(person, moved):
                    return await self._json(send, 403, f"{moved} is not one of your boards")
                if path == "/api/tasks" and person.get("projects") is not None and not moved:
                    return await self._json(send, 400, "say which board: project=<one of yours>")
                if path.endswith("/comments"):
                    doc["author"] = _signed(str(doc.get("author") or "agent"), person)
                if "by" in doc:
                    doc["by"] = _signed(str(doc["by"] or "agent"), person)
                meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else None
                if meta and meta.get("created_by"):
                    meta["created_by"] = _signed(str(meta["created_by"]), person)
                if method == "PATCH" and meta and meta.get("claimed_by"):
                    meta["claimed_by"] = _signed(str(meta["claimed_by"]), person)
                    m = _CARD.match(path)
                    held = holder_of(self.db_path, m.group(1)) if m else None
                    if held and held != meta["claimed_by"]:
                        return await self._json(send, 409, f"held by {held} on a live lease: it is theirs until they give it back")
                body = json.dumps(doc).encode()
            sent = False

            async def replay() -> dict:
                nonlocal sent
                if sent:
                    return await receive()
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            scope["headers"] = [(k, v) for k, v in scope.get("headers", []) if k.lower() != b"content-length"] + [
                (b"content-length", str(len(body)).encode())]
            return await self.app(scope, replay, send)
        return await self.app(scope, receive, send)

    def _only_board(self, person: dict[str, Any]) -> str | None:
        boards = person.get("projects")
        return boards[0] if boards and len(boards) == 1 else None

    async def _refusal(self, person: dict[str, Any], method: str, path: str, scope: dict) -> tuple[int, str] | None:
        admin_everywhere = person.get("role") == people.ADMIN and person.get("projects") is None
        if not _ALLOWED.match(path) and not admin_everywhere:
            return 403, "A personal token reaches the backlog only (cards, the inbox, links, boards). The rest is the operator's."
        if not people.can(person, capability(method, path)):
            return 403, people.REFUSAL
        if path.endswith("/act"):
            return 403, "A person's choices on a card (back, later, trash) are made on the board, not through an agent's token."
        if path.endswith("/decide"):
            # A personal token on the API is how a person's agent works, and agents never answer a decision. People decide on the
            # board (their own session), or through a bridge (Trello, Slack) that calls with the operator's token on their behalf.
            return 403, "Decisions are answered by people on the board, not through an agent's token."
        if person.get("projects") is None:
            return None
        if path in ("/api/tasks/reorder",) or path.startswith("/api/shelf"):
            return 403, "Reordering and shelving many cards at once is for the board's admins."
        m = _CARD.match(path)
        if m:
            from . import teams
            found, meta = card_meta(self.db_path, m.group(1))
            if found and people.sees(person, meta.get("project")):
                return None
            if found and teams.sees_card(person, meta):
                # A request from their board to another team's: they read it and comment on it; its own team works it.
                if method in ("GET", "HEAD") or (method == "POST" and (m.group(2) or "") == "/comments"):
                    return None
                return 403, (f"This card is {meta.get('project')}'s: their team works it. You can read it and comment on it.")
            return 404, "Task not found"
        m = _ATTACHMENT.match(path)
        if m:
            found, project = project_of_attachment(self.db_path, m.group(1))
            return None if found and people.sees(person, project) else (404, "Not found")
        m = _LINKS.match(path)
        if m:
            return None if people.sees(person, m.group(1)) else (404, "Not found")
        m = _BOARD.match(path)
        if m:
            return None if people.sees(person, m.group(1)) else (404, "Not found")
        if path == "/api/events":
            query = dict(parse_qsl(scope.get("query_string", b"").decode("latin-1")))
            if not query.get("card"):
                return 403, "Ask for one card's events: /api/events?card=<id>"
            found, project = project_of_card(self.db_path, query["card"])
            return None if found and people.sees(person, project) else (404, "Task not found")
        if _NEEDS_PROJECT.match(path) and not (method == "POST" and path == "/api/tasks"):
            query = dict(parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True))
            board = query.get("project") or self._only_board(person)
            if not board:
                return 400, f"say which board: project=<one of {', '.join(person['projects'])}>"
            if not people.sees(person, board):
                return 404, "Not found"
            query["project"] = board
            scope["query_string"] = urlencode(query).encode("latin-1")
        return None

    @staticmethod
    async def _json(send: Callable, status: int, detail: str) -> None:
        body = json.dumps({"detail": detail}).encode()
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
