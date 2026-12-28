"""
total_recall/hive_server.py — Hive Mind Server
===============================================
FastAPI server that turns a local Total Recall database into a shared
network service for multi-agent / multi-developer hive-mind workflows.

Architecture
------------
  ┌──────────────────────────────────────────────────────┐
  │  Hive Mind Server  (this file)                       │
  │                                                      │
  │  FastAPI app  ──►  AsyncWriteQueue ──►  SQLite WAL  │
  │                    (single writer)                   │
  │                                                      │
  │  /health           liveness probe                    │
  │  /api/stats        memory statistics                 │
  │  /api/search       hybrid semantic + keyword search  │
  │  /api/store        store a memory (queued write)     │
  │  /api/sync         receive file diff from thin client│
  │  /api/memories/{id}  recall / delete                 │
  │  /api/stream       SSE live-update feed              │
  │  /mcp/sse          MCP protocol over SSE             │
  │  /mcp/messages     MCP JSON-RPC (POST)               │
  └──────────────────────────────────────────────────────┘

Authentication
--------------
  Bearer token via ``Authorization: Bearer <token>`` header.
  Configure with env vars:
    HIVE_SECRET      — single shared read-write token
    HIVE_READ_TOKEN  — optional read-only token (search/recall only)
    HIVE_ADMIN_TOKEN — optional admin token (can also clear tiers)
  Set HIVE_SECRET="" to disable auth (local dev only).

Quick start
-----------
  # Start the server:
  total-recall hive-server --db ~/.total_recall_self.db --port 8000

  # From any machine on the LAN:
  total-recall live-sync ./myproject --hive-url http://hive.local:8000

  # In .cursor/mcp.json or VS Code settings:
  { "url": "http://hive.local:8000/mcp/sse" }
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import secrets
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional

log = logging.getLogger("total_recall.hive")

# ── Optional dependency guard ─────────────────────────────────────────────────

def _require_fastapi():
    try:
        import fastapi
        return fastapi
    except ImportError:
        raise ImportError(
            "fastapi is required for the Hive Mind server.\n"
            "  pip install total-recall[hive]"
        )


# ── Token tiers ───────────────────────────────────────────────────────────────

class _TokenTier:
    READ  = "read"
    WRITE = "write"
    ADMIN = "admin"

_TIER_RANK = {_TokenTier.READ: 0, _TokenTier.WRITE: 1, _TokenTier.ADMIN: 2}

# The tier each MCP tool needs, matching the REST route for the same act. A tool not listed needs write.
_MCP_TOOL_TIER = {
    "search": _TokenTier.READ, "get_context": _TokenTier.READ, "stats": _TokenTier.READ, "get_recent": _TokenTier.READ,
    "spectral_stats": _TokenTier.READ, "get_project_context": _TokenTier.READ,
    "remember": _TokenTier.WRITE, "delete": _TokenTier.WRITE,
}


def _build_token_table() -> dict[str, str]:
    """Build {token: tier} from env vars.  Empty dict = auth disabled."""
    table: dict[str, str] = {}
    secret = os.environ.get("HIVE_SECRET", "")
    if secret:
        table[secret] = _TokenTier.WRITE
    read_tok = os.environ.get("HIVE_READ_TOKEN", "")
    if read_tok:
        table[read_tok] = _TokenTier.READ
    admin_tok = os.environ.get("HIVE_ADMIN_TOKEN", "")
    if admin_tok:
        table[admin_tok] = _TokenTier.ADMIN
    return table


# ── Async write queue ─────────────────────────────────────────────────────────

class _WriteQueue:
    """
    Serialises all write operations to the MemoryStore through a single
    asyncio task.  This prevents SQLite write contention when many clients
    hit /api/store or /api/sync simultaneously.

    Usage::

        wq = _WriteQueue(store)
        await wq.start()
        result = await wq.submit(store.store, text, metadata=meta, tier="episodic")
        await wq.stop()
    """

    def __init__(self, store) -> None:
        self._store    = store
        self._q: asyncio.Queue | None = None
        self._task:    asyncio.Task | None = None
        self._started: bool = False

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._q = asyncio.Queue()
        self._task = asyncio.create_task(self._worker(), name="hive_write_queue")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _worker(self) -> None:
        while True:
            fut, fn, args, kwargs = await self._q.get()
            try:
                # Run synchronous store methods in a thread pool
                loop = asyncio.get_event_loop()
                result = await loop.run_in_executor(_DB_THREAD, lambda: fn(*args, **kwargs))
                if not fut.done():
                    fut.set_result(result)
            except Exception as exc:
                if not fut.done():
                    fut.set_exception(exc)
            finally:
                self._q.task_done()

    async def submit(self, fn, *args, **kwargs):
        """Queue a synchronous store method and await its result."""
        loop  = asyncio.get_event_loop()
        fut   = loop.create_future()
        # The writer runs in one worker for everybody: it takes the caller's context along, which says who is writing (who.py).
        ctx   = contextvars.copy_context()
        await self._q.put((fut, lambda *a, **k: ctx.run(fn, *a, **k), args, kwargs))
        return await fut

    async def run_read(self, fn, *args, **kwargs):
        """Run a read-only store method in a thread pool (no queue needed)."""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(_DB_THREAD, lambda: fn(*args, **kwargs))


# Every store call runs on this one thread. The store keeps one sqlite3 connection; reads used the default thread pool
# while the write worker ran on another thread, and under several agents at once the shared connection broke
# ("another row available", "bad parameter or other API misuse": every PATCH answered 500 until a restart).
_DB_THREAD = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hive-db")


# ── SSE event bus ─────────────────────────────────────────────────────────────

class _EventBus:
    """Broadcast events to all connected SSE clients."""

    def __init__(self) -> None:
        self._listeners: list[asyncio.Queue] = []

    def publish(self, event: str, data: Any) -> None:
        msg = json.dumps({"event": event, "data": data, "ts": time.time()})
        dead = []
        for q in self._listeners:
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self._listeners.remove(q)

    def subscribe_queue(self) -> asyncio.Queue:
        """Register a new listener queue and return it (eager registration)."""
        q: asyncio.Queue = asyncio.Queue(maxsize=256)
        self._listeners.append(q)
        return q

    @property
    def client_count(self) -> int:
        """Number of currently connected SSE subscribers."""
        return len(self._listeners)

    def unsubscribe_queue(self, q: asyncio.Queue) -> None:
        try:
            self._listeners.remove(q)
        except ValueError:
            pass

    async def subscribe(self) -> AsyncGenerator[str, None]:
        q = self.subscribe_queue()
        try:
            while True:
                msg = await q.get()
                yield msg
        finally:
            self.unsubscribe_queue(q)


# ── Module-level FastAPI / Pydantic imports (deferred to avoid hard dep) ──────

try:
    from fastapi import Depends, FastAPI, HTTPException, Request, status
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import JSONResponse, Response, StreamingResponse
    from pydantic import BaseModel as _BaseModel
    from pydantic import Field as _Field

    class StoreRequest(_BaseModel):
        text:      str
        tier:      str                       = "episodic"
        metadata:  dict[str, Any] | None  = None
        agent_id:  str | None             = None

    class SyncRequest(_BaseModel):
        """File diff payload sent by thin client."""
        path:      str
        content:   str | None  = None
        strategy:  str            = "functions"
        tier:      str            = "semantic"
        client_id: str | None  = None

    class SearchRequest(_BaseModel):
        query:    str
        k:        int           = 10
        tier:     str | None = None
        hybrid:   bool          = True
        agent_id: str | None = None

    class UpdateRequest(_BaseModel):
        text: str

    class PromoteRequest(_BaseModel):
        to_tier: str

    class BulkStoreItem(_BaseModel):
        text:     str
        tier:     str                      = "episodic"
        metadata: dict[str, Any] | None = None

    class TaskCreateRequest(_BaseModel):
        # An unknown key is refused: {"sprint": "S1"} beside the title used to be dropped without a word (it belongs in metadata).
        model_config = {"extra": "forbid"}
        title:       str
        description: str                     = ""
        priority:    int                     = 10
        project:     str | None           = None
        metadata:    dict[str, Any] | None = None

    class AskOption(_BaseModel):
        key:    str
        label:  str
        detail: str | None = None

    class AskRequest(_BaseModel):
        """A question for a person, as a choice: two to four options and the one recommended. ``question`` defaults to the
        give-back's reason; ``for`` names who should answer."""
        model_config = {"extra": "forbid", "populate_by_name": True}
        options:     list[AskOption]
        recommended: str
        question:    str | None = None
        for_:        str | None = _Field(default=None, alias="for")

    class TaskUpdateRequest(_BaseModel):
        # An unknown key is refused: PATCH {"project": "x"} used to answer 200 and change nothing (the project is metadata.project).
        model_config = {"extra": "forbid"}
        status:      str | None = None
        branch:      str | None = None
        priority:    int | None = None
        description: str | None = None
        title:       str | None = None
        # Merged key by key into the task's metadata; a null value removes the key.
        metadata:    dict | None = None

    _FASTAPI_AVAILABLE = True
except ImportError:
    _FASTAPI_AVAILABLE = False


def _delete_by_source_path(store, source_path: str) -> int:
    """Delete all memory chunks whose metadata.source_path matches source_path.
    Also cleans up the FTS index.  Called through the write queue."""
    cursor = store._conn.execute(
        "DELETE FROM memories WHERE json_extract(metadata_json,'$.source_path')=?",
        (source_path,)
    )
    count = cursor.rowcount
    # Keep FTS index consistent
    store._conn.execute(
        "DELETE FROM memories_fts WHERE id NOT IN (SELECT id FROM memories)"
    )
    store._conn.commit()
    return count


# ── App factory ───────────────────────────────────────────────────────────────

def _package_version() -> str:
    from . import __version__
    return __version__


def make_hive_app(db_path: str, *, secret: str = "", debug: bool = False):
    """
    Build and return the FastAPI application.

    Parameters
    ----------
    db_path   Path to the SQLite database.
    secret    Override auth secret (takes precedence over HIVE_SECRET env var).
    debug     Enable FastAPI debug mode.
    """
    if not _FASTAPI_AVAILABLE:
        raise ImportError("fastapi is required for the Hive Mind server.\n  pip install total-recall[hive]")

    from .live_sync import _DEFAULT_EXTS, _DEFAULT_IGNORE_DIRS, _auto_context, chunk_file
    from .store import MemoryStore

    # Build token table from env, then inject the programmatic secret
    _tokens = _build_token_table()
    if secret and secret not in _tokens:
        _tokens[secret] = _TokenTier.WRITE
    _auth_enabled = bool(_tokens)
    if not _auth_enabled and os.environ.get("TR_SERVER_MODE", "").strip().lower() in ("1", "true", "yes", "on"):
        # Off your own desk the Hive is never open: with no token every route would answer anyone (docs/HOSTING.md).
        raise RuntimeError("TR_SERVER_MODE is on and no HIVE_SECRET is set: the Hive refuses to start without a token in server mode.")

    store = MemoryStore(db_path, background_sleep=True)
    wq    = _WriteQueue(store)
    bus   = _EventBus()
    _server_start: list[float] = []  # mutable cell so lifespan closure can write

    # ── Lifecycle (modern lifespan pattern) ──────────────────────────────────
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _lifespan(a):
        _server_start.append(time.time())
        await wq.start()
        log.info("Hive Mind write queue started")
        try:
            from . import task_events
            n = await wq.submit(task_events.backfill, db_path)
            if n:
                log.info("ledger: %d events rebuilt from the timeline (once)", n)
        except Exception as exc:   # the ledger must never keep the Hive from starting
            log.warning("ledger backfill skipped: %s", exc)
        from . import board_hooks
        hooks_task = asyncio.create_task(board_hooks.run_forever(db_path), name="board_hooks") if board_hooks.enabled() else None
        yield
        if hooks_task:
            hooks_task.cancel()
        await wq.stop()
        store.close()

    app = FastAPI(
        title="Total Recall Hive",
        version=_package_version(),
        description=("The board's API: cards, claims, comments, decisions, the event ledger and the inbox, for agents, the board "
                     "and your own tools. Send `Authorization: Bearer <token>`. A person's token keeps to their boards.\n\n"
                     "[The API guide](https://doochman.github.io/total-recall/docs/api.html) · "
                     "[Every route, with worked examples in curl, Python and JavaScript]"
                     "(https://doochman.github.io/total-recall/docs/reference.html) · "
                     "[The work MCP](https://doochman.github.io/total-recall/docs/work-mcp.html)"),
        debug=debug,
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=_lifespan,
    )

    from .task_ops import ShortIdPaths
    app.add_middleware(ShortIdPaths, db_path=db_path, prefix="/api/tasks/")
    app.add_middleware(
        CORSMiddleware,
        # Pages on this computer may call the Hive from a browser; others only when HIVE_CORS_ORIGINS names them (comma list, or *).
        allow_origins=[o.strip() for o in os.environ.get("HIVE_CORS_ORIGINS", "").split(",") if o.strip()],
        allow_origin_regex=None if os.environ.get("HIVE_CORS_ORIGINS") else r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$",
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # A teammate's own agent, with their personal token, works only on their boards (hive_scope.py).
    from .hive_scope import PersonScope
    app.add_middleware(PersonScope, db_path=db_path, operator_tokens=lambda: set(_tokens))

    # ── Auth ──────────────────────────────────────────────────────────────────
    def _check_auth(request: Request, required_tier: str = _TokenTier.READ) -> str:
        """Verify Bearer token.  Returns the token's tier string."""
        if not _auth_enabled:
            return _TokenTier.ADMIN

        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing Authorization: Bearer <token> header",
            )
        token = header[len("Bearer "):]
        tier  = _tokens.get(token)
        if tier is None:
            # A person's personal link is a token too: their role sets the tier, and hive_scope.PersonScope keeps them to their boards.
            from . import people as _people
            person = _people.by_token(db_path, token)
            if person:
                tier = {_people.ADMIN: _TokenTier.ADMIN, _people.MAINTAINER: _TokenTier.WRITE}.get(person["role"], _TokenTier.READ)
        if tier is None:
            # Not a token this Hive knows (wrong, or a person removed or given a new link): 401, so a client knows to sign in again.
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if _TIER_RANK.get(tier, 0) < _TIER_RANK.get(required_tier, 0):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Token tier '{tier}' insufficient — need '{required_tier}'",
            )
        return tier

    def _who_wrote(request: Request) -> str:
        """The name a change carries in the ledger and the card's history: the caller's agent (the X-TR-Agent header, which
        tr-board, the work MCP and the Hive client send from TR_AGENT) and, for a person's token, the person behind it, as
        "claude (Maya)". Never "api" when the caller said who it is (card 3595e1de)."""
        from . import people as _people
        agent = _people._clean(request.headers.get("x-tr-agent") or "", 60)
        header = request.headers.get("Authorization", "")
        token = header[len("Bearer "):] if header.startswith("Bearer ") else ""
        person = _people.by_token(db_path, token) if token and token not in _tokens else None
        if person:
            return f"{agent} ({person['name']})" if agent and agent != person["name"] else person["name"]
        return agent or "api"

    from .people import _clean as _clean_text

    def _caller() -> dict:
        from . import who as _who
        return _who.CURRENT.get() or {}

    async def _faces(tasks: list) -> None:
        """Put ``who`` on cards about to be sent: whose AI made each, and who holds it."""
        from . import who as _who

        def _go():
            conn = sqlite3.connect(db_path, timeout=5)
            try:
                _who.attach(conn, tasks)
            finally:
                conn.close()
        await wq.run_read(_go)

    async def _hold_guard(task_id: str, request: Request) -> str | None:
        """Refuse (409) an agent that would change a card somebody else holds; the warning to send back when it goes through."""
        from . import task_notes
        from . import who as _who
        task = await wq.run_read(store.get_task, task_id)
        if task is None:
            return None
        me = _caller()                               # read here: the database thread has no request of its own
        anyway = _clean_text(request.headers.get("x-tr-anyway") or "", 200)

        def _ask():
            conn = sqlite3.connect(db_path, timeout=5)
            try:
                return _who.hold_problem(conn, task, me, anyway)
            finally:
                conn.close()
        got = await wq.run_read(_ask)
        if got and got[0] == "refuse":
            raise HTTPException(status_code=409, detail=got[1])
        if got and anyway:
            task_notes.event(db_path, task_id, f"**Changed while held by {(task.get('metadata') or {}).get('claimed_by')}.** {anyway}", _who_wrote(request))
        return got[1] if got else None

    def _admin_only(request: Request) -> None:
        """The operator's token, or a person who is an admin of every board."""
        from . import people as _people
        person = request.scope.get("state", {}).get("tr_person")
        if person and not (person.get("role") == _people.ADMIN and person.get("projects") is None):
            raise HTTPException(status_code=403, detail="Changing many cards at once is for the board's admins.")

    def require_read(request: Request)  -> str: return _check_auth(request, _TokenTier.READ)
    def require_write(request: Request) -> str: return _check_auth(request, _TokenTier.WRITE)
    def require_admin(request: Request) -> str: return _check_auth(request, _TokenTier.ADMIN)

    # ── Routes ────────────────────────────────────────────────────────────────

    @app.get("/health")
    async def health():
        """Liveness probe — no auth required."""
        return {"status": "ok", "ts": time.time()}

    @app.get("/api/stats", dependencies=[Depends(require_read)])
    async def api_stats():
        """Counts from the memory store and the number of live stream clients. Memory-era: not part of the backlog API."""
        stats = await wq.run_read(store.stats)
        stats["connected_clients"] = bus.client_count
        stats["uptime_s"] = round(time.time() - (_server_start[0] if _server_start else time.time()), 1)
        return stats

    @app.post("/api/store", dependencies=[Depends(require_write)])
    async def api_store(body: StoreRequest):
        """Store one memory (the older memory library). Not part of the backlog API."""
        _agent = body.agent_id or store.agent_id

        def _store_with_agent():
            _prev = store.agent_id
            store.agent_id = _agent
            try:
                return store.store(body.text, metadata=body.metadata, tier=body.tier)
            finally:
                store.agent_id = _prev

        mem_id = await wq.submit(_store_with_agent)
        bus.publish("store", {"id": mem_id, "tier": body.tier, "agent_id": _agent})
        return {"id": mem_id}

    @app.get("/api/search")
    async def api_search(
        q: str,
        k: int = 10,
        tier: str | None = None,
        hybrid: bool = True,
        project: str | None = None,
        _auth: str = Depends(require_read),
    ):
        """Search the memory library by meaning and words. Not part of the backlog API: to find cards, use GET /api/tasks?q=."""
        results = await wq.run_read(
            store.search, q, k=k, tier=tier, hybrid=hybrid, project=project,
        )
        # Strip numpy arrays from metadata for JSON serialisation
        clean = []
        for r in results:
            r2 = dict(r)
            r2.pop("embedding", None)
            clean.append(r2)
        return {"results": clean, "count": len(clean)}

    @app.post("/api/search")
    async def api_search_post(
        body: SearchRequest,
        _auth: str = Depends(require_read),
    ):
        """The same memory search with a JSON body."""
        _agent = body.agent_id or store.agent_id

        def _search_with_agent():
            _prev = store.agent_id
            store.agent_id = _agent
            try:
                return store.search(body.query, k=body.k, tier=body.tier, hybrid=body.hybrid)
            finally:
                store.agent_id = _prev

        results = await wq.run_read(_search_with_agent)
        clean = []
        for r in results:
            r2 = dict(r)
            r2.pop("embedding", None)
            clean.append(r2)
        return {"results": clean, "count": len(clean)}

    @app.get("/api/memories/{mem_id}", dependencies=[Depends(require_read)])
    async def api_recall(mem_id: str):
        """One memory by id, without its embedding."""
        entry = await wq.run_read(store.recall, mem_id)
        if entry is None:
            raise HTTPException(status_code=404, detail="Memory not found")
        entry.pop("embedding", None)
        return entry

    @app.delete("/api/memories/{mem_id}", dependencies=[Depends(require_write)])
    async def api_delete(mem_id: str):
        """Delete one memory."""
        ok = await wq.submit(store.delete, mem_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Memory not found")
        bus.publish("delete", {"id": mem_id})
        return {"deleted": mem_id}

    @app.patch("/api/memories/{mem_id}", dependencies=[Depends(require_write)])
    async def api_update(mem_id: str, body: UpdateRequest):
        """Replace the text of an existing memory (re-embeds it)."""
        try:
            new_id = await wq.submit(store.update_memory, mem_id, body.text)
        except KeyError:
            raise HTTPException(status_code=404, detail="Memory not found")
        if new_id is None:
            raise HTTPException(status_code=404, detail="Memory not found")
        bus.publish("update", {"old_id": mem_id, "new_id": new_id})
        return {"old_id": mem_id, "new_id": new_id}

    @app.post("/api/memories/{mem_id}/promote", dependencies=[Depends(require_write)])
    async def api_promote(mem_id: str, body: PromoteRequest):
        """Move a memory to a different tier."""
        valid_tiers = {"working", "episodic", "semantic"}
        if body.to_tier not in valid_tiers:
            raise HTTPException(status_code=422, detail=f"to_tier must be one of {sorted(valid_tiers)}")
        ok = await wq.submit(store.promote, mem_id, body.to_tier)
        if not ok:
            raise HTTPException(status_code=404, detail="Memory not found")
        bus.publish("promote", {"id": mem_id, "to_tier": body.to_tier})
        return {"id": mem_id, "to_tier": body.to_tier}

    @app.get("/api/context", dependencies=[Depends(require_read)])
    async def api_context(task: str, max_chars: int = 2000, project: str | None = None):
        """Return a formatted context string ready for prompt injection."""
        ctx = await wq.run_read(store.get_context, task, max_chars, project)
        return {"context": ctx, "task": task, "max_chars": max_chars, "project": project}

    @app.get("/api/recent", dependencies=[Depends(require_read)])
    async def api_recent(k: int = 20, tier: str | None = None, project: str | None = None):
        """List the k most recently stored memories."""
        results = await wq.run_read(store.recent, k=k, tier=tier, project=project)
        clean = [{k2: v for k2, v in r.items() if k2 != "embedding"} for r in results]
        return {"results": clean, "count": len(clean)}

    @app.get("/api/tagged/{tag:path}", dependencies=[Depends(require_read)])
    async def api_by_tag(tag: str):
        """Return all memories whose metadata.__tag__ equals *tag*, newest first."""
        import json as _json

        def _fetch():
            rows = store._conn.execute(
                "SELECT id, text, tier, metadata_json, created_at "
                "FROM memories "
                "WHERE json_extract(metadata_json,'$.__tag__')=? "
                "ORDER BY created_at DESC",
                (tag,),
            ).fetchall()
            out = []
            for row in rows:
                meta = _json.loads(row[3] or "{}")
                out.append({
                    "id":         row[0],
                    "text":       row[1],
                    "tier":       row[2],
                    "metadata":   meta,
                    "created_at": row[4],
                })
            return out

        results = await wq.run_read(_fetch)
        return {"results": results, "count": len(results)}

    # ── Task backlog (project-scoped; the single "what's next" board: see docs/ARCHITECTURE.md) ─────────────────

    def _strict_refusal(card: dict) -> None:
        """HIVE_STRICT_CARDS=1: a card the linter finds an error in (task_schema.lint) is refused with 422 and the errors.
        Warnings pass. Off by default, so scripts that write rough cards keep working."""
        if os.environ.get("HIVE_STRICT_CARDS", "").strip().lower() not in ("1", "true", "yes", "on"):
            return
        from . import task_schema
        errors = [p for p in task_schema.lint(card) if p.get("level") == "error"]
        if errors:
            raise HTTPException(status_code=422, detail={"message": "this card fails the linter (HIVE_STRICT_CARDS)", "errors": errors})

    @app.post("/api/tasks", dependencies=[Depends(require_write)])
    async def api_task_create(body: TaskCreateRequest, request: Request):
        """File a card. Give title, project, priority (lower is sooner) and a description with an **Accept.** line a person can
        check. metadata holds the rest: badge, epic, blocked_by, model_tier, and for a decision kind=decide with 2 or more
        options and recommended. Anything for a person without a choice is refused with 422 saying what to send. created_by
        comes from X-TR-Agent and the token's person."""
        metadata = dict(body.metadata or {})
        if body.project:
            metadata["project"] = body.project
        if not str(metadata.get("created_by") or "").strip() and _who_wrote(request) != "api":
            metadata["created_by"] = _who_wrote(request)   # a caller that said who it is; the ledger says "api" for the rest
        _strict_refusal({"title": body.title, "description": body.description, "status": "todo", "priority": body.priority,
                         "metadata": metadata})
        from . import task_decisions, task_schema
        if metadata.get("kind") not in (None, *task_schema.KINDS):
            raise HTTPException(status_code=422, detail=(
                f"metadata.kind is left out for work, or one of {', '.join(task_schema.KINDS)}. "
                f"{metadata.get('kind')!r} sounds like a label: put it in metadata.badge or metadata.area."))
        problem = task_decisions.person_card_problem(body.title, metadata)
        if problem:
            raise HTTPException(status_code=422, detail=problem)
        if metadata.get("options") is not None:
            try:
                task_decisions.check_options(metadata.get("options"), metadata.get("recommended"))
            except task_decisions.DecisionError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
        if metadata.get("blocked_by"):
            from . import teams as _teams
            if not isinstance(metadata["blocked_by"], list):
                raise HTTPException(status_code=422, detail="metadata.blocked_by is a list of card ids")
            problem = await wq.run_read(_teams.check_blockers, db_path, request.scope.get("state", {}).get("tr_person"), metadata["blocked_by"])
            if problem:
                raise HTTPException(status_code=422, detail=problem)
        try:
            task_id = await wq.submit(store.add_task, body.title, body.description, body.priority, metadata)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        task = await wq.run_read(store.get_task, task_id)
        await _faces([task])
        bus.publish("task_create", {"id": task_id})
        return task

    @app.get("/api/tasks", dependencies=[Depends(require_read)])
    async def api_task_list(status: str | None = None, project: str | None = None, limit: int = 100, q: str | None = None,
                            offset: int = 0):
        """Cards by priority. status is one status, open (not done or rejected) or all; q keeps cards whose title or text holds every
        word; offset pages (next_offset says where the next page starts)."""
        from . import task_schema
        status = None if status == "all" else status   # what find and the docs say: all is no filter
        if status is not None and status != "open" and status not in task_schema.STATUSES:
            raise HTTPException(status_code=422, detail=f"status must be all, open or one of {', '.join(task_schema.STATUSES)}")
        if not 1 <= limit <= 10_000:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 10000")
        if offset < 0:
            raise HTTPException(status_code=422, detail="offset must be 0 or more")
        # One more than asked for, so the answer can say when it is not the whole list: the default of 100 used to look like "all".
        results = await wq.run_read(store.list_tasks, status, limit + 1, project, q, offset)
        truncated = len(results) > limit
        results = results[:limit]
        await _faces(results)
        out = {"results": results, "count": len(results), "truncated": truncated}
        if truncated:
            out["next_offset"] = offset + limit
        return out

    @app.get("/api/tasks/{task_id}", dependencies=[Depends(require_read)])
    async def api_task_get(task_id: str, request: Request):
        """One card, by its id or a prefix of 6 or more characters, with its links: open_blockers and the cards it blocks, and
        blockers: what the caller may know of each card it waits on (its board and status; its title only when they may read it)."""
        from . import teams as _teams
        task = await wq.run_read(store.get_task, task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        task.update(await wq.run_read(store.task_links, task["id"]))
        task["blockers"] = await wq.run_read(_teams.blocker_faces, db_path, request.scope.get("state", {}).get("tr_person"),
                                             (task.get("metadata") or {}).get("blocked_by") or [])
        await _faces([task])
        return task

    @app.patch("/api/tasks/{task_id}", dependencies=[Depends(require_write)])
    async def api_task_update(task_id: str, body: TaskUpdateRequest, request: Request):
        """Change a card's fields; metadata merges key by key and a null value removes a key. A decision cannot be closed here (it
        is a person's: /decide or /act); a card cannot become a decision without options. Send expected_updated_at to refuse an
        edit made from a stale copy (409). A card another agent holds on a live lease is refused (409) unless X-TR-Anyway gives the
        reason, which goes on the timeline; a caller that does not say who it is gets a warning instead. An AI that moves a card to
        done with no evidence comment, file or merged pull request on it is refused (422), with X-TR-Anyway as the way round."""
        if body.status in ("done", "rejected"):
            # A decision is a person's. The board answers it in its own session (the Explorer writes the database itself), a
            # bridge through /decide, and a person's "trash" or "done" through /act: never a status change through this route,
            # whoever's token it carries, or an agent could close a decision with done.
            current = await wq.run_read(store.get_task, task_id)
            if current and store.is_decision(current) and current.get("status") != body.status:
                raise HTTPException(status_code=403, detail=(
                    "A decision is a person's: it waits in their inbox. It is answered on the board (or POST /decide from a "
                    "bridge); it cannot be closed by moving it to " + body.status + "."))
        if body.status is not None or "request" in (body.metadata or {}):
            from . import teams as _teams
            current = await wq.run_read(store.get_task, task_id)
            problem = current and _teams.update_problem(current.get("metadata"), body.status, body.metadata)
            if problem:
                raise HTTPException(status_code=409, detail=problem)
        if (body.metadata or {}).get("kind") is not None:
            from . import task_schema
            if body.metadata["kind"] not in task_schema.KINDS:
                raise HTTPException(status_code=422, detail=(
                    f"metadata.kind is left out (null) for work, or one of {', '.join(task_schema.KINDS)}; "
                    "a label goes in metadata.badge or metadata.area."))
        if body.title is not None or body.metadata:
            # A card may not become one for a person without a choice (a work card turned into a decision, options taken
            # away). An older card that never had options can still be edited, and given them.
            from . import task_decisions
            was = await wq.run_read(store.get_task, task_id)
            if was:
                meta_after = {k: v for k, v in {**(was.get("metadata") or {}), **(body.metadata or {})}.items() if v is not None}
                problem = task_decisions.person_card_problem(body.title if body.title is not None else was.get("title"), meta_after)
                touched = bool({"options", "recommended", "kind"} & set(body.metadata or {})) or body.title is not None
                if problem and (touched or not task_decisions.person_card_problem(was.get("title"), was.get("metadata") or {})):
                    raise HTTPException(status_code=422, detail=problem)
        if (body.metadata or {}).get("blocked_by"):
            from . import teams as _teams
            if not isinstance(body.metadata["blocked_by"], list):
                raise HTTPException(status_code=422, detail="metadata.blocked_by is a list of card ids")
            had = (await wq.run_read(store.get_task, task_id) or {}).get("metadata") or {}
            new = [b for b in body.metadata["blocked_by"] if b not in (had.get("blocked_by") or [])]
            problem = await wq.run_read(_teams.check_blockers, db_path, request.scope.get("state", {}).get("tr_person"), new) if new else None
            if problem:
                raise HTTPException(status_code=422, detail=problem)
        if os.environ.get("HIVE_STRICT_CARDS"):
            before = await wq.run_read(store.get_task, task_id)
            if before:
                after = {**before, **{k: v for k, v in (("title", body.title), ("description", body.description),
                                                        ("status", body.status), ("priority", body.priority)) if v is not None},
                         "metadata": {**(before.get("metadata") or {}), **(body.metadata or {})}}
                _strict_refusal(after)
        warning = await _hold_guard(task_id, request)
        if body.status == "done":
            from . import proof, task_notes
            card, me = await wq.run_read(store.get_task, task_id), _caller()
            problem = await wq.run_read(proof.problem, db_path, card, me, body.metadata)
            anyway = _clean_text(request.headers.get("x-tr-anyway") or "", 200)
            if problem and not anyway:
                raise HTTPException(status_code=422, detail=problem)
            if problem and card:
                task_notes.event(db_path, card["id"], f"**Closed without proof.** {anyway}", _who_wrote(request))
        try:
            ok = await wq.submit(
                store.update_task, task_id, body.status, body.branch, body.priority, body.description,
                body.title, body.metadata, _who_wrote(request),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        if not ok:
            raise HTTPException(status_code=404, detail="Task not found")
        task = await wq.run_read(store.get_task, task_id)
        if body.status:
            from . import task_notes
            waiting = ((await wq.run_read(store.task_links, task_id)).get("open_blockers") or []
                       if body.status in ("done", "needs-review") else [])
            note = f" while still waiting for {', '.join(w[:8] for w in waiting)}" if waiting else ""
            task_notes.event(db_path, task_id, f"Moved to **{body.status}**{note}.")
            if waiting:
                task = {**task, "closed_with_open_blockers": waiting}
            if body.status == "done":
                from . import teams as _teams
                await wq.submit(_teams.on_closed, db_path, task, _who_wrote(request))
        await _faces([task])
        bus.publish("task_update", {"id": task_id, "status": body.status})
        return {**task, "warning": warning} if warning else task

    @app.post("/api/tasks/{task_id}/handoff", dependencies=[Depends(require_write)])
    async def api_task_handoff(task_id: str, body: dict, request: Request):
        """The hand-in note for a closed card: {summary, files?, checks?, by?}. One memory (memory_type handoff, tags card/epic/project),
        and the same text on the timeline as a handover note (task_handoff.py)."""
        from . import task_handoff, task_notes
        task = await wq.run_read(store.get_task, task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        await _hold_guard(task_id, request)
        blockers = [b for b in [await wq.run_read(store.get_task, str(i)) for i in (task.get("metadata") or {}).get("blocked_by") or []] if b]
        by = str(body.get("by") or "agent")[:80]
        try:
            note = task_handoff.body(task, blockers, body.get("summary"), body.get("files"), body.get("checks"), by)
        except task_handoff.HandoffError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        tags = task_handoff.tags_for(task)
        meta = task.get("metadata") or {}
        mem_meta = {"memory_type": "handoff", "tags": tags, "card": task["id"], "epic": meta.get("epic"), "project": meta.get("project"),
                    "by": by}

        def _write():
            return store.store(task_handoff.memory_text(note, tags), metadata=mem_meta, tier="semantic")

        mem_id = await wq.submit(_write)
        await wq.submit(store.update_task, task["id"], None, None, None, None, None, {"handoff_memory": mem_id})
        task_notes.add(db_path, task["id"], note, by, "handover")
        bus.publish("store", {"id": mem_id, "tier": "semantic", "agent_id": by})
        bus.publish("task_update", {"id": task["id"]})
        return {"memory": mem_id, "tags": tags}

    @app.delete("/api/tasks/{task_id}", dependencies=[Depends(require_write)])
    async def api_task_delete(task_id: str, request: Request):
        """Delete a card and its attachments. Prefer trash through /act: it can be undone."""
        await _hold_guard(task_id, request)
        ok = await wq.submit(store.delete_task, task_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Task not found")
        from . import task_files
        task_files.remove_for_task(db_path, task_id)
        from . import task_notes
        task_notes.remove_for_task(db_path, task_id)
        bus.publish("task_delete", {"id": task_id})
        return {"deleted": task_id}

    # ── Attachments on a task: screenshots and documents (see task_files.py). The body is the file itself; its name is a query
    # parameter, so an agent needs nothing but curl:  curl --data-binary @shot.png ".../api/tasks/<id>/attachments?name=shot.png"

    @app.post("/api/tasks/{task_id}/attachments", dependencies=[Depends(require_write)])
    async def api_task_attach(task_id: str, request: Request, name: str, caption: str = "", by: str = "api"):
        """Attach a file to a card: the request body is the file, name says its type by extension. Up to 15 MB."""
        from starlette.concurrency import run_in_threadpool

        from . import task_files
        data = await request.body()
        try:
            att = await run_in_threadpool(task_files.add, db_path, task_id, name, data, caption, by)
        except task_files.AttachmentError as exc:
            raise HTTPException(status_code=404 if str(exc) == "no such task" else 422, detail=str(exc))
        bus.publish("task_update", {"id": task_id, "attachment": att["id"]})
        return att

    @app.get("/api/tasks/{task_id}/attachments", dependencies=[Depends(require_read)])
    async def api_task_attachments(task_id: str):
        """The files attached to a card, oldest first."""
        from . import task_files
        if await wq.run_read(store.get_task, task_id) is None:
            raise HTTPException(status_code=404, detail="Task not found")
        results = task_files.list_for(db_path, task_id)
        return {"results": results, "count": len(results)}

    @app.get("/api/attachments/{att_id}", dependencies=[Depends(require_read)])
    async def api_attachment_get(att_id: str):
        """One attached file, served with its content type."""
        from fastapi.responses import Response as _Response

        from . import task_files
        hit = task_files.read(db_path, att_id)
        if hit is None:
            raise HTTPException(status_code=404, detail="Attachment not found")
        meta, data = hit
        return _Response(content=data, media_type=meta["content_type"],
                         headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"})

    @app.delete("/api/attachments/{att_id}", dependencies=[Depends(require_write)])
    async def api_attachment_delete(att_id: str):
        """Remove one attached file."""
        from . import task_files
        if not task_files.remove(db_path, att_id):
            raise HTTPException(status_code=404, detail="Attachment not found")
        return {"deleted": att_id}

    # ── Comments: the task's timeline. Evidence, questions and decisions go here; the description stays the specification.

    @app.post("/api/tasks/{task_id}/comments", dependencies=[Depends(require_write)])
    async def api_task_comment(task_id: str, body: dict):
        """Post to a card's timeline. kind is note, evidence, question, handover, opinion or event. A question to a person needs
        options and recommended; on a card that is not a decision it opens a decision the card waits for."""
        from . import task_decisions, task_notes
        if body.get("kind") == "question":
            # A question to a person is a choice. On a decision it is about that decision's options; anywhere else it brings
            # its own, and becomes a decision the card waits for.
            task = await wq.run_read(store.get_task, task_id)
            if task is None:
                raise HTTPException(status_code=404, detail="no such task")
            m = task.get("metadata") or {}
            if not (task_decisions.for_a_person(task.get("title"), m) and m.get("options")):
                if not body.get("options"):
                    raise HTTPException(status_code=422, detail=(
                        "A question for a person must offer a choice: send options and recommended with it (it becomes a "
                        "decision this card waits for), or post it as a note. " + task_decisions.HOW))
                try:
                    ask = AskRequest(options=body.get("options"), recommended=body.get("recommended"), **{"for": body.get("for")})
                except Exception as exc:   # pydantic's own message names the field
                    raise HTTPException(status_code=422, detail=f"{exc}. {task_decisions.HOW}")
                did = await _ask(task, str(body.get("body", "")), ask, str(body.get("author") or "api"))
                c = task_notes.add(db_path, task_id, f"{body.get('body', '')}\n\nAsked as decision {did[:8]}.",
                                   body.get("author", "api"), "note")
                bus.publish("task_update", {"id": task_id, "comment": c["id"]})
                return {**c, "decision": did}
        try:
            c = task_notes.add(db_path, task_id, body.get("body", ""), body.get("author", "api"), body.get("kind", "note"))
        except task_notes.CommentError as exc:
            raise HTTPException(status_code=404 if str(exc) == "no such task" else 422, detail=str(exc))
        bus.publish("task_update", {"id": task_id, "comment": c["id"]})
        return c

    @app.get("/api/tasks/{task_id}/comments", dependencies=[Depends(require_read)])
    async def api_task_comments(task_id: str):
        """A card's timeline: comments, evidence, events and decisions, oldest first."""
        from . import task_notes
        if await wq.run_read(store.get_task, task_id) is None:
            raise HTTPException(status_code=404, detail="Task not found")
        results = task_notes.list_for(db_path, task_id)
        return {"results": results, "count": len(results)}

    @app.post("/api/tasks/draft", dependencies=[Depends(require_write)])
    async def api_task_draft(body: dict):
        """A card drafted from one sentence (nothing is saved): ``{card, problems, model, needs_work}``. See task_draft.py."""
        from starlette.concurrency import run_in_threadpool

        from . import task_draft
        try:
            return await run_in_threadpool(task_draft.draft, str(body.get("sentence", "")), str(body.get("project") or "default"))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.post("/api/tasks/similar", dependencies=[Depends(require_read)])
    async def api_task_similar(body: dict, request: Request):
        """Look before you file: {title, description?} gives the cards you may see that read like it, best first, closed and rejected ones
        too: {similar: [{id, title, project, status, became, score, close}]}. became says what happened to it (a decision's answer, why
        it was rejected). close marks one worth reading before you file. Nothing is saved or refused. See similar.py."""
        from . import similar as _s
        title = str(body.get("title") or "").strip()
        if not title:
            raise HTTPException(status_code=422, detail="title is the line you would give the card")
        person = request.scope.get("state", {}).get("tr_person")
        return {"similar": await wq.run_read(_s.similar, db_path, title, str(body.get("description") or ""), person)}

    @app.post("/api/tasks/reorder", dependencies=[Depends(require_write)])
    async def api_task_reorder(body: dict):
        """Put the cards in ``ids`` in that order, using the priorities they already hold (see task_ops.reorder)."""
        import sqlite3 as _sq

        from . import task_ops

        def _go():
            conn = _sq.connect(db_path, timeout=5)
            try:
                return task_ops.reorder(conn, [str(i) for i in (body.get("ids") or [])])
            finally:
                conn.close()
        changed = await wq.submit(_go)
        bus.publish("task_update", {"reorder": len(changed)})
        return {"changed": changed}

    @app.post("/api/tasks/next", dependencies=[Depends(require_write)])
    async def api_task_next(project: str | None = None, agent: str | None = None, lease_seconds: float | None = None,
                            tier: str | None = None):
        """Claim (and return) the highest-priority 'todo' task an agent may work, marking it
        in-progress. With ?agent= the claim has an owner and a lease. Returns {"task": null}
        when nothing is workable. Writes are serialised, so two callers never get one task."""
        from . import task_schema
        if tier is not None and tier not in task_schema.TIERS:
            raise HTTPException(status_code=422, detail=f"tier must be one of {', '.join(task_schema.TIERS)}")
        if not (project or "").strip():
            # Without this the soonest card of any backlog was claimed: an audit probe took a Command Centre card that way (2026-12-09).
            raise HTTPException(status_code=422, detail="say which backlog: project=<name>")
        task = await wq.submit(store.pick_next_task, project, agent, lease_seconds, tier)
        if task:
            from . import task_clock, task_notes
            task_notes.event(db_path, task["id"], f"Claimed by **{agent or 'an agent'}**.", agent or "hive")
            await _faces([task])
            bus.publish("task_claim", {"id": task["id"], "agent": agent})
            return {"task": task, **task_clock.now()}
        return {"task": task}

    # ── The schema, and a linter over the backlog (see task_schema.py): what a card must look like, and which cards do not.

    # ── A board's links (board_settings.py): its architecture, target UI/UX, docs, repository and environments.
    @app.get("/api/projects/{project}/links", dependencies=[Depends(require_read)])
    async def api_board_links(project: str):
        """One board's links: its architecture, target UI/UX, docs, repository and running environments."""
        from . import board_settings
        return {"project": project, "links": board_settings.board_links(db_path, project), "kinds": board_settings.LINK_KINDS}

    @app.get("/api/links", dependencies=[Depends(require_read)])
    async def api_all_board_links(request: Request):
        """Every board's links that this token may see."""
        from . import board_settings
        from . import people as _people
        boards = board_settings.all_board_links(db_path)
        person = request.scope.get("state", {}).get("tr_person")   # a person's token (hive_scope.py): their boards only
        if person:
            boards = {p: v for p, v in boards.items() if _people.sees(person, p)}
        return {"boards": boards, "kinds": board_settings.LINK_KINDS}

    # ── Boards a person creates (boards.py): a board can exist before its first card. No delete: archiving hides one.
    def _board_error(exc: Exception) -> HTTPException:
        from . import boards as _boards
        if isinstance(exc, _boards.Refused):
            return HTTPException(status_code=403, detail=str(exc))
        if isinstance(exc, _boards.Conflict):
            return HTTPException(status_code=409, detail=str(exc))
        if isinstance(exc, KeyError):
            return HTTPException(status_code=404, detail="Not found")
        return HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/boards", dependencies=[Depends(require_read)])
    async def api_boards(request: Request, archived: bool = False):
        """The boards the caller sees (a person's token: their boards only), with card counts."""
        from . import boards as _boards
        person = request.scope.get("state", {}).get("tr_person")
        return {"boards": await wq.run_read(_boards.list_boards, db_path, person, archived), "can_create": _boards.may_create(person)}

    @app.post("/api/boards", dependencies=[Depends(require_write)])
    async def api_board_create(request: Request, body: dict):
        """Create an empty board: {title, name?, description?, share_with?}. share_with (logins, or "*") is an admin's."""
        from . import boards as _boards
        person = request.scope.get("state", {}).get("tr_person")
        try:
            board = await wq.submit(_boards.create, db_path, person, str(body.get("title") or ""), body.get("name") or None,
                                    body.get("description") or "", body.get("share_with"))
        except (_boards.Refused, _boards.Conflict, ValueError, TypeError) as exc:
            raise _board_error(exc) from None
        bus.publish("board_created", {"name": board["name"]})
        return {"board": board}

    @app.patch("/api/boards/{name}", dependencies=[Depends(require_write)])
    async def api_board_update(name: str, request: Request, body: dict):
        """Change a board's title, description, archived flag or requests (open | closed: may other teams ask it for work): its creator or an admin."""
        from . import boards as _boards
        person = request.scope.get("state", {}).get("tr_person")
        try:
            board = await wq.submit(_boards.update, db_path, person, name, body.get("title"), body.get("description"),
                                    None if body.get("archived") is None else bool(body.get("archived")), body.get("requests"))
        except (_boards.Refused, KeyError, ValueError, TypeError) as exc:
            raise _board_error(exc) from None
        return {"board": board}

    @app.get("/api/roles", dependencies=[Depends(require_read)])
    async def api_roles():
        """Each role's name and one plain line of what it can do (people.py), and what "every board" means."""
        from . import people as _people
        return {"roles": _people.role_info(), "scopes": _people.SCOPES}

    @app.get("/api/boards/{name}/access", dependencies=[Depends(require_read)])
    async def api_board_access(name: str, request: Request):
        """Who sees this board and why (logins only for its managers)."""
        from . import boards as _boards
        person = request.scope.get("state", {}).get("tr_person")
        try:
            return await wq.run_read(_boards.access, db_path, person, name)
        except KeyError as exc:
            raise _board_error(exc) from None

    @app.patch("/api/boards/{name}/access", dependencies=[Depends(require_write)])
    @app.put("/api/boards/{name}/access", dependencies=[Depends(require_write)], include_in_schema=False)   # an alias: one operation id
    async def api_board_share(name: str, request: Request, body: dict):
        """Share a board with people already on the People page: PATCH {add?, remove?} or PUT {people}. Its creator or an admin."""
        from . import boards as _boards
        from . import people as _people
        person = request.scope.get("state", {}).get("tr_person")
        try:
            if request.method == "PUT":
                if "people" not in body:
                    raise ValueError("send {people: [login, ...]}: the people this board is shared with")
                return await wq.submit(_boards.set_access, db_path, person, name, None, None, body.get("people") or [])
            return await wq.submit(_boards.set_access, db_path, person, name, body.get("add"), body.get("remove"))
        except _people.LastAdmin as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except (_boards.Refused, _boards.Conflict, KeyError, ValueError, TypeError) as exc:
            raise _board_error(exc) from None

    # ── A board's own webhooks (board_hooks.py): set up on the board, delivered by the Hive ─────────────────────────────

    def _hook_error(exc: Exception) -> HTTPException:
        from . import board_hooks as _bh
        if isinstance(exc, _bh.Refused):
            return HTTPException(status_code=403, detail=str(exc))
        if isinstance(exc, KeyError):
            return HTTPException(status_code=404, detail="Not found")
        return HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/boards/{name}/webhooks", dependencies=[Depends(require_read)])
    async def api_board_hooks(name: str, request: Request):
        """This board's webhooks, each with its last 20 deliveries (never its secret). Its creator, an admin or a lead of its team."""
        from . import board_hooks as _bh
        try:
            return {"webhooks": await wq.run_read(_bh.list_hooks, db_path, request.scope.get("state", {}).get("tr_person"), name)}
        except (_bh.Refused, KeyError, ValueError) as exc:
            raise _hook_error(exc) from None

    @app.post("/api/boards/{name}/webhooks", dependencies=[Depends(require_write)])
    async def api_board_hook_add(name: str, request: Request, body: dict):
        """Add a webhook: {url, kinds?}. Every change to a card on this board is POSTed there, signed with the hook's own secret
        (X-TR-Signature: sha256=...). The answer holds that secret, once. A private address is refused unless the host allows it."""
        from . import board_hooks as _bh
        try:
            hook = await wq.submit(_bh.add, db_path, request.scope.get("state", {}).get("tr_person"), name, body.get("url"), body.get("kinds"))
        except (_bh.Refused, KeyError, ValueError, TypeError) as exc:
            raise _hook_error(exc) from None
        return {"webhook": hook}

    @app.patch("/api/boards/{name}/webhooks/{hook_id}", dependencies=[Depends(require_write)])
    async def api_board_hook_change(name: str, hook_id: str, request: Request, body: dict):
        """Pause or resume a webhook, or change its URL or kinds: {paused?, kinds?, url?}."""
        from . import board_hooks as _bh
        try:
            hook = await wq.submit(_bh.change, db_path, request.scope.get("state", {}).get("tr_person"), name, hook_id,
                                   body.get("paused"), body.get("kinds"), body.get("url"))
        except (_bh.Refused, KeyError, ValueError, TypeError) as exc:
            raise _hook_error(exc) from None
        return {"webhook": hook}

    @app.delete("/api/boards/{name}/webhooks/{hook_id}", dependencies=[Depends(require_write)])
    async def api_board_hook_remove(name: str, hook_id: str, request: Request):
        """Remove a webhook and its deliveries."""
        from . import board_hooks as _bh
        try:
            return {"ok": await wq.submit(_bh.remove, db_path, request.scope.get("state", {}).get("tr_person"), name, hook_id)}
        except (_bh.Refused, KeyError, ValueError) as exc:
            raise _hook_error(exc) from None

    @app.post("/api/boards/{name}/webhooks/{hook_id}/test", dependencies=[Depends(require_write)])
    async def api_board_hook_test(name: str, hook_id: str, request: Request):
        """Send one test event to this webhook now: {ok, status}. It shows in the hook's deliveries."""
        from . import board_hooks as _bh
        try:
            return await asyncio.to_thread(_bh.send_test, db_path, request.scope.get("state", {}).get("tr_person"), name, hook_id)
        except (_bh.Refused, KeyError, ValueError) as exc:
            raise _hook_error(exc) from None

    # ── Many teams on one server (teams.py): teams, requests between teams, the portfolio ─────────────────────────────

    def _team_error(exc: Exception) -> HTTPException:
        from . import teams as _teams
        if isinstance(exc, _teams.Refused):
            return HTTPException(status_code=403, detail=str(exc))
        if isinstance(exc, _teams.Conflict):
            return HTTPException(status_code=409, detail=str(exc))
        if isinstance(exc, KeyError):
            return HTTPException(status_code=404, detail="Not found")
        return HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/teams", dependencies=[Depends(require_read)])
    async def api_teams(request: Request):
        """The teams the caller sees (one they are on, or one with a board they see), with their boards and members."""
        from . import teams as _teams
        person = request.scope.get("state", {}).get("tr_person")
        return {"teams": await wq.run_read(_teams.list_teams, db_path, person)}

    @app.post("/api/teams", dependencies=[Depends(require_write)])
    async def api_team_create(request: Request, body: dict):
        """Make a team (admins): {title, name?, description?, boards?, members?, leads?}. Members see the team's boards."""
        from . import teams as _teams
        person = request.scope.get("state", {}).get("tr_person")
        try:
            team = await wq.submit(_teams.create_team, db_path, person, str(body.get("title") or ""), body.get("name") or None,
                                   body.get("description") or "", body.get("boards"), body.get("members"), body.get("leads"))
        except (_teams.Refused, _teams.Conflict, KeyError, ValueError, TypeError) as exc:
            raise _team_error(exc) from None
        bus.publish("team_changed", {"name": team["name"]})
        return {"team": team}

    @app.get("/api/teams/{name}", dependencies=[Depends(require_read)])
    async def api_team(name: str, request: Request):
        """One team: its boards, its members (logins only for those who manage it) and what the caller may change."""
        from . import teams as _teams
        try:
            return {"team": await wq.run_read(_teams.team_view, db_path, request.scope.get("state", {}).get("tr_person"), name)}
        except KeyError as exc:
            raise _team_error(exc) from None

    @app.patch("/api/teams/{name}", dependencies=[Depends(require_write)])
    async def api_team_change(name: str, request: Request, body: dict):
        """Change a team: {add_members?, remove_members?} (admins and its leads); {title?, description?, add_boards?,
        remove_boards?, add_leads?, remove_leads?} (admins). A member who leaves loses the boards no other team of theirs gives."""
        from . import teams as _teams
        person = request.scope.get("state", {}).get("tr_person")
        try:
            team = await wq.submit(_teams.change_team, db_path, person, name, body.get("title"), body.get("description"),
                                   body.get("add_boards"), body.get("remove_boards"), body.get("add_members"),
                                   body.get("remove_members"), body.get("add_leads"), body.get("remove_leads"))
        except (_teams.Refused, _teams.Conflict, KeyError, ValueError, TypeError) as exc:
            raise _team_error(exc) from None
        bus.publish("team_changed", {"name": name})
        return {"team": team}

    @app.delete("/api/teams/{name}", dependencies=[Depends(require_write)])
    async def api_team_delete(name: str, request: Request):
        """Remove a team (admins). Boards and cards stay; members lose the boards only this team gave them."""
        from . import teams as _teams
        try:
            ok = await wq.submit(_teams.delete_team, db_path, request.scope.get("state", {}).get("tr_person"), name)
        except _teams.Refused as exc:
            raise _team_error(exc) from None
        if not ok:
            raise HTTPException(status_code=404, detail="Not found")
        bus.publish("team_changed", {"name": name})
        return {"deleted": name}

    @app.get("/api/request-boards", dependencies=[Depends(require_read)])
    async def api_request_boards(request: Request, exclude: str = ""):
        """Where the caller may ask for work: every open board that belongs to a team, with its title and its team's title (names
        only; the cards stay that team's). Ask one with POST /api/tasks/{id}/ask."""
        from . import teams as _teams
        person = request.scope.get("state", {}).get("tr_person")
        return {"boards": await wq.run_read(_teams.request_targets, db_path, person, exclude)}

    @app.get("/api/portfolio", dependencies=[Depends(require_read)])
    async def api_portfolio(request: Request):
        """Every board and team the caller sees, side by side: open work, decisions waiting (and the oldest), requests in and out,
        what waits on another board, what closed this week, and the open dependencies between boards."""
        from . import teams as _teams
        return await wq.run_read(_teams.portfolio, db_path, request.scope.get("state", {}).get("tr_person"))

    @app.post("/api/tasks/{task_id}/ask", dependencies=[Depends(require_write)])
    async def api_task_ask(task_id: str, request: Request, body: dict):
        """Ask another team for work this card needs: {board, title, description (with an **Accept.** line), priority?}. Files a
        request card on their board, shared with this card's board (read and comment only), and this card waits on it. It
        becomes work for their agents once a person on their team accepts it; declined, the reason comes back here as a question."""
        from . import task_notes
        from . import teams as _teams
        task = await wq.run_read(store.get_task, task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        board = str(body.get("board") or "").strip().lower()
        title, description = " ".join(str(body.get("title") or "").split())[:200], str(body.get("description") or "")
        problem = await wq.run_read(_teams.request_problem, db_path, task, board, title, description)
        if problem:
            raise HTTPException(status_code=422, detail=problem)
        by = _who_wrote(request)
        try:
            priority = int(body.get("priority", 10))
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="priority is a whole number (lower is sooner)") from None
        rid = await wq.submit(store.add_task, title, _teams.request_description(task, description, by), priority,
                              _teams.request_metadata(task, board, by))
        meta = task.get("metadata") or {}
        await wq.submit(store.update_task, task["id"], None, None, None, None, None,
                        {"blocked_by": [*(meta.get("blocked_by") or []), rid]}, by)
        task_notes.add(db_path, task["id"], f"**Asked {board}** for {rid[:8]} ({title[:120]}). This card waits until they finish it.", by, "note")
        bus.publish("task_create", {"id": rid})
        bus.publish("task_update", {"id": task["id"]})
        return {"request": await wq.run_read(store.get_task, rid), "waiting": task["id"]}

    @app.get("/api/export", dependencies=[Depends(require_read)])
    async def api_export(project: str | None = None, fmt: str = "json", ledger: bool = True):
        """A board's whole record to take anywhere (board_export.py): cards, comments, attachments listed, decisions, the ledger.
        fmt=markdown gives the board as a document. With no project, every board (not for a person's token: hive_scope.py)."""
        from fastapi.responses import PlainTextResponse

        from . import board_export
        data = await wq.run_read(board_export.export, db_path, project, ledger)
        if fmt == "markdown":
            return PlainTextResponse(board_export.markdown(data), media_type="text/markdown; charset=utf-8")
        return data

    @app.get("/api/server", dependencies=[Depends(require_write)])
    async def api_server():
        """What a host checks (total-recall server-check): the mode, the tokens in force, the people and their links, the disk.
        Never a token or a name. Not for a person's token (hive_scope.py)."""
        import shutil as _sh
        import time as _t

        from . import __version__
        from . import people as _people

        def _people_facts():
            rows = _people.list_people(db_path) if _people.any_people(db_path) else []
            now = _t.time()
            return {"people": len(rows), "admins": sum(1 for p in rows if p["role"] == _people.ADMIN),
                    "links_never_expire": sum(1 for p in rows if p["has_link"] and not p.get("link_expires")),
                    "links_expired": sum(1 for p in rows if p.get("link_expires") and p["link_expires"] < now),
                    "links_expire_within_7_days": sum(1 for p in rows if p.get("link_expires") and now <= p["link_expires"] < now + 7 * 86400)}
        u = _sh.disk_usage(os.path.dirname(os.path.abspath(db_path)) or ".")
        return {"version": __version__, "server_mode": _people.settings()["server"],
                "tokens": {"write": bool(os.environ.get("HIVE_SECRET") or secret), "read": bool(os.environ.get("HIVE_READ_TOKEN")),
                           "admin": bool(os.environ.get("HIVE_ADMIN_TOKEN"))},
                "db_bytes": os.path.getsize(db_path) if os.path.exists(db_path) else 0,
                "disk": {"total": u.total, "free": u.free}, **(await wq.run_read(_people_facts))}

    @app.get("/api/people/{login}", dependencies=[Depends(require_write)])
    async def api_person(login: str):
        """One person on the board's People page: name, role and boards, never their token. For bridges (trello.py) that answer
        as a person and must apply that person's role. A person's own token cannot call it (hive_scope.py lets them reach work only)."""
        from . import people as _people
        p = await wq.run_read(_people.by_login, db_path, login)
        if not p:
            raise HTTPException(status_code=404, detail="No such person")
        return {"login": p["login"], "name": p["name"], "role": p["role"], "projects": p["projects"]}

    @app.get("/api/schema", dependencies=[Depends(require_read)])
    async def api_schema():
        """The card schema: statuses, kinds, metadata keys and what each means."""
        from . import task_schema
        return task_schema.schema()

    @app.get("/api/lint", dependencies=[Depends(require_read)])
    async def api_lint(project: str | None = None, open_only: bool = True):
        """What is wrong with a board's cards: no Accept line, an unknown kind, a blocker that does not exist, a circle of
        blockers, work in now that waits for work in later, an Accept line many cards share, a hold nobody has, and more."""
        from . import task_schema
        tasks = await wq.run_read(store.list_tasks, None, 10_000, project)
        every = await wq.run_read(store.list_tasks, None, 10_000, None)
        report = task_schema.lint_all([t for t in tasks if not open_only or t["status"] not in ("done", "rejected")], every)
        return report

    @app.post("/api/tasks/{task_id}/claim", dependencies=[Depends(require_write)])
    async def api_task_claim(task_id: str, agent: str | None = None, lease_seconds: float | None = None):
        """Claim one named card (status in-progress, held by ``agent`` with a lease), as /api/tasks/next does for the next one.
        409 when someone else holds it on a live lease; 422 for a decision, a person step or a closed card."""
        who = (agent or "").strip()
        if not who:
            raise HTTPException(status_code=422, detail="say who is claiming it: agent=<name>")
        try:
            task = await wq.submit(store.claim_task, task_id, who, lease_seconds)
        except store.ClaimRefused as exc:
            raise HTTPException(status_code=409 if exc.conflict else 422, detail=f"{task_id[:8]}: {exc}")
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        from . import task_clock, task_notes
        task_notes.event(db_path, task["id"], f"Claimed by **{who}**.", who)
        bus.publish("task_claim", {"id": task["id"], "agent": who})
        task.update(await wq.run_read(store.task_links, task["id"]))
        await _faces([task])
        return {"task": task, **task_clock.now()}

    @app.post("/api/tasks/{task_id}/heartbeat", dependencies=[Depends(require_write)])
    async def api_task_heartbeat(task_id: str, agent: str, lease_seconds: float | None = None):
        """Renew the lease on a card you hold (agent must match). 409 when another agent holds it or no one does."""
        if not await wq.submit(store.heartbeat_task, task_id, agent, lease_seconds):
            raise HTTPException(status_code=409, detail="This task is not held by that agent")
        return await wq.run_read(store.get_task, task_id)

    @app.post("/api/tasks/{task_id}/let-go", dependencies=[Depends(require_write)])
    async def api_task_let_go(task_id: str, request: Request, reason: str = ""):
        """End the hold on a card in progress, so anyone may take it: for its holder's person (with any of their agents) and for
        admins. It goes back to the queue in its normal place; to give your own card back with a question, use /release."""
        from . import people as _people
        from . import task_actions
        person = request.scope.get("state", {}).get("tr_person")
        admin = person is None or person.get("role") == _people.ADMIN
        try:
            problem = await wq.run_read(task_actions.may_let_go, db_path, task_id, _caller(), admin)
            if problem:
                raise HTTPException(status_code=403, detail=problem)
            r = await wq.submit(task_actions.let_go, db_path, task_id, _who_wrote(request), " ".join(reason.split())[:500])
        except task_actions.ActionError as exc:
            raise HTTPException(status_code=404 if str(exc) == "no such task" else 409, detail=str(exc))
        bus.publish("task_update", {"id": task_id, "status": "todo"})
        return r

    # ── Whose cards, and many cards at once (who.py, bulk.py).

    @app.get("/api/who", dependencies=[Depends(require_read)])
    async def api_who(project: str | None = None, status: str = "open"):
        """How many cards each person and each AI made, what came through an import, and the holds: held now, lease ran out, no end
        time, nobody. status is open (the default), all, or one status."""
        from . import task_schema
        from . import who as _who
        if status not in ("open", "all", *task_schema.STATUSES):
            raise HTTPException(status_code=422, detail=f"status must be all, open or one of {', '.join(task_schema.STATUSES)}")
        cards = await wq.run_read(store.list_tasks, None if status == "all" else status, 100_000, project)
        await _faces(cards)
        return {"project": project, "status": status, **_who.summary(cards)}

    async def _bulk(fn: Any, *args: Any) -> dict:
        from . import bulk as _b
        try:
            out = await wq.submit(fn, db_path, *args)
        except _b.BulkError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        if out.get("applied"):
            bus.publish("task_update", {"bulk": out["batch"]})
        return out

    @app.post("/api/bulk", dependencies=[Depends(require_write)])
    async def api_bulk(body: dict, request: Request):
        """Change many cards at once, for admins: {changes: [{id, title?, status?, priority?, epic?, blocked_by?, metadata?, above?,
        below?, reason?}], reason, apply}. above and below put a block of text before or after the description; blocked_by is the whole
        list from now on. Without apply nothing is written: the answer lists what would change and what is left out, and why. See
        bulk.py."""
        from . import bulk as _b
        _admin_only(request)
        return await _bulk(_b.changes, body.get("changes"), body.get("reason"), _who_wrote(request), body.get("apply") is True)

    @app.get("/api/bulk", dependencies=[Depends(require_write)])
    async def api_bulk_list(request: Request):
        """The batches applied so far, newest first, and which were undone."""
        from . import bulk as _b
        _admin_only(request)
        return {"batches": await wq.submit(_b.batches, db_path)}

    @app.post("/api/bulk/{batch}/undo", dependencies=[Depends(require_write)])
    async def api_bulk_undo(batch: str, request: Request):
        """Put a batch's cards back as they were. What somebody changed since stays: such a card is listed in left_out, or, put back in
        part, says so in kept."""
        from . import bulk as _b
        _admin_only(request)
        return await _bulk(_b.undo, batch, _who_wrote(request))

    @app.post("/api/attributions", dependencies=[Depends(require_write)])
    async def api_attribute(body: dict, request: Request):
        """An admin says whose the cards of one import are: {source, until, person, reason, apply}. until (a date) is required, so a
        later import is nobody's until someone says so. Undone like any batch: POST /api/bulk/{batch}/undo."""
        from . import bulk as _b
        _admin_only(request)
        return await _bulk(_b.attribute, body.get("source"), body.get("until"), body.get("person"), body.get("reason"), _who_wrote(request),
                           body.get("apply") is True)

    # ── Working on hundreds of cards: joining two that are the same work (task_join.py).

    @app.post("/api/tasks/{task_id}/join", dependencies=[Depends(require_write)])
    async def api_task_join(task_id: str, body: dict, request: Request):
        """Join this card into another that is the same work: {into, reason?, dry_run?}. Its title and text go under the text of the
        card that stays; its open blockers, pull requests and files move over; cards that waited for it wait for the other; it closes
        as joined. Refused (409) when the card that stays is closed, when it would make a circle, or when somebody else holds either.
        dry_run says what would happen. Undo: POST /api/tasks/{id}/join/undo."""
        from . import task_join
        return await _join(task_join.join, task_id, request, into=str(body.get("into") or ""), reason=str(body.get("reason") or ""),
                           dry_run=body.get("dry_run") is True)

    @app.post("/api/tasks/{task_id}/join/undo", dependencies=[Depends(require_write)])
    async def api_task_join_undo(task_id: str, request: Request):
        """Take a join back: this card opens again and what it brought leaves the other. kept names what somebody changed since."""
        from . import task_join
        return await _join(task_join.undo, task_id, request)

    async def _join(fn: Any, task_id: str, request: Request, **kw: Any) -> dict:
        from . import task_join
        me, by, viewer = _caller(), _who_wrote(request), request.scope.get("state", {}).get("tr_person")
        anyway = _clean_text(request.headers.get("x-tr-anyway") or "", 200)
        try:
            out = await wq.submit(lambda: fn(db_path, task_id, by=by, me=me, viewer=viewer, anyway=anyway, **kw))
        except task_join.JoinError as exc:
            raise HTTPException(status_code=exc.code, detail=str(exc))
        if not out.get("dry_run"):
            bus.publish("task_update", {"id": out["id"], "joined": out.get("into")})
        return out

    # What changed since you looked (news.py).

    @app.get("/api/news", dependencies=[Depends(require_read)])
    async def api_news(request: Request, project: str | None = None, since: str = "last"):
        """What changed since you looked: decisions answered, pull requests merged or closed, cards done or rejected, and what others
        changed on the cards you hold. since is a span (2h, 3d), a time, or last: where POST /api/news/seen left you (the last 24
        hours the first time). Reading does not mark it as read. lines is the same in short text. Read it before you ask a person
        anything."""
        from . import news as _news
        from . import people as _people
        viewer = request.scope.get("state", {}).get("tr_person")
        if viewer and project and not _people.sees(viewer, project):
            raise HTTPException(status_code=404, detail="Not found")
        try:
            got = await wq.run_read(_news.news, db_path, project, since, _caller(), viewer)
        except _news.NewsError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        return {**got, "when": _news.ago(got), "lines": _news.lines(got, 8)}

    @app.post("/api/news/seen", dependencies=[Depends(require_read)])
    async def api_news_seen(body: dict, request: Request):
        """You have read the news of a board: {project?, at?}, at being the until of the answer you read. since=last starts there."""
        from . import news as _news
        project = str(body.get("project") or "") or None
        try:
            return await wq.submit(_news.seen, db_path, project, _caller(), body.get("at"))
        except _news.NewsError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    async def _ask_body(request: Request) -> AskRequest | None:
        """The optional choice a give-back brings, read by hand: some proxies in front of the Hive send an empty body as "{}"."""
        raw = (await request.body()).strip()
        try:
            data = json.loads(raw) if raw else None
            if isinstance(data, str):
                data = json.loads(data) if data.strip() else None
        except ValueError:
            raise HTTPException(status_code=422, detail="the body must be JSON: {options, recommended, question?, for?}")
        if not data:
            return None
        try:
            return AskRequest(**data)
        except Exception as exc:
            from . import task_decisions
            raise HTTPException(status_code=422, detail=f"{exc}. {task_decisions.HOW}")

    async def _ask(task: dict, question: str, ask: AskRequest, by: str) -> str:
        """Open the decision a question needs, and make the card wait for it: the person answers the decision (the card
        it asked about stays open, and is free again once the decision closes)."""
        from . import task_decisions
        options = [o.model_dump(exclude_none=True) if hasattr(o, "model_dump") else o for o in ask.options]
        try:
            task_decisions.check_options(options, ask.recommended)
        except task_decisions.DecisionError as exc:
            raise HTTPException(status_code=422, detail=f"{exc}. {task_decisions.HOW}")
        meta = task.get("metadata") or {}
        q = " ".join(question.split())
        title = "DECIDE: " + (q if len(q) <= 140 else q[:139] + "…")
        desc = (f"**What.** {question}\n\n**Why.** Asked while working on {task['id'][:8]} ({task.get('title', '')[:120]}). "
                f"That card waits for this one.\n\n**Accept.** A person picks an option, or says what instead.")
        dmeta = {k: v for k, v in {"project": meta.get("project"), "epic": meta.get("epic"), "kind": "decide",
                                   "badge": "decision", "options": options, "recommended": ask.recommended,
                                   "for": ask.for_ or meta.get("for"), "asked_on": task["id"], "created_by": by}.items() if v}
        did = await wq.submit(store.add_task, title, desc, 2, dmeta)
        blocked = [b for b in (meta.get("blocked_by") or []) if b != did] + [did]
        change: dict = {"blocked_by": blocked}
        now_meta = (await wq.run_read(store.get_task, task["id"]))["metadata"]
        if isinstance(now_meta.get("released"), dict):
            # Its give-back is answered by that decision: the inbox shows the decision, never this card beside it, and
            # not again once the decision is answered (the card is the agents' then).
            change["released"] = {**now_meta["released"], "decision": did}
        await wq.submit(store.update_task, task["id"], None, None, None, None, None, change)
        bus.publish("task_create", {"id": did})
        return did

    @app.post("/api/tasks/{task_id}/release", dependencies=[Depends(require_write)])
    async def api_task_release(task_id: str, agent: str, reason: str, request: Request):
        """Give a held card back. A reason that asks a person something (a question mark) brings options in the body, and
        becomes a decision the card waits for: everything that reaches a person is a choice."""
        from . import task_decisions, task_notes
        body = await _ask_body(request)
        if task_decisions.asks(reason) and not (body and body.options):
            raise HTTPException(status_code=422, detail=(
                "This give-back asks a person something, so it must offer a choice: send a JSON body with options and "
                "recommended (and question, if it differs from the reason), or give it back without a question. "
                + task_decisions.HOW))
        task = await wq.run_read(store.get_task, task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Task not found")
        if body and body.options:   # check the choice before anything changes
            try:
                task_decisions.check_options([o.model_dump(exclude_none=True) for o in body.options], body.recommended)
            except task_decisions.DecisionError as exc:
                raise HTTPException(status_code=422, detail=f"{exc}. {task_decisions.HOW}")
        if not await wq.submit(store.release_task, task_id, agent, reason):
            raise HTTPException(status_code=409, detail="This task is not held by that agent")
        did = await _ask(task, body.question or reason, body, agent) if body and body.options else None
        task_notes.add(db_path, task_id, f"**Given back.** {reason}" + (f"\n\nAsked as decision {did[:8]}." if did else ""),
                       agent, "note" if did else "question")
        bus.publish("task_update", {"id": task_id, "status": "todo"})
        out = await wq.run_read(store.get_task, task_id)
        return {**out, "decision": did} if did else out

    # ── The person on the loop: one inbox, the later shelf, and the grooming queue (see task_inbox.py).

    @app.get("/api/events", dependencies=[Depends(require_read)])
    async def api_events(card: str | None = None, kind: str | None = None, since: int = 0, limit: int = 500):
        """The ledger: every state change, in order (task_events.py). card may be a short id; since is an event id."""
        from . import task_events, task_ops
        if card:
            conn = sqlite3.connect(db_path, timeout=5)
            try:
                full = task_ops.resolve_id(conn, card)
            except task_ops.Ambiguous as exc:
                raise HTTPException(status_code=409, detail=str(exc))
            finally:
                conn.close()
            if full is None:
                raise HTTPException(status_code=404, detail="Task not found")
            card = full
        if not 1 <= limit <= 10_000:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 10000")
        return {"events": await wq.run_read(task_events.list_, db_path, card, kind, since, limit)}

    @app.get("/api/ladder", dependencies=[Depends(require_read)])
    async def api_ladder(project: str | None = None):
        """The trust ladder: the level each kind of work has earned from the ledger (task_trust.py). A person merges at every level."""
        from . import task_trust
        return await wq.run_read(task_trust.ladder, db_path, project)

    @app.post("/api/events", dependencies=[Depends(require_write)])
    async def api_event_post(body: dict):
        """A line from a tool: {kind: 'source.action', card?, actor, data}."""
        from . import task_events
        try:
            return await wq.submit(task_events.post, db_path, str(body.get("kind") or ""), body.get("card"), str(body.get("actor") or "tool"),
                                   body.get("data") if isinstance(body.get("data"), dict) else {})
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/inbox", dependencies=[Depends(require_read)])
    async def api_inbox(project: str | None = None):
        """What waits on a person, most freeing first: decisions, reviews, questions, given-back and stalled cards, person steps.
        Each item carries its choices and the one recommended."""
        from . import task_inbox
        return await wq.run_read(task_inbox.inbox, db_path, project)

    @app.get("/api/groom", dependencies=[Depends(require_read)])
    async def api_groom(project: str | None = None, limit: int = 50):
        """The grooming queue: cards that need refining, re-ranking or a second opinion through a lens."""
        from . import task_inbox
        if not 1 <= limit <= 500:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 500")
        return {"queue": await wq.run_read(task_inbox.groom_queue, db_path, project, None, limit), "lenses": task_inbox.LENSES}

    @app.get("/api/tasks/{task_id}/context", dependencies=[Depends(require_read)])
    async def api_task_context(task_id: str, request: Request, budget: int = 16000):
        """The context pack: what an agent should read before it starts this card, inside a character budget (task_context.py).
        A card it waits on that the caller may not read appears as its board and status only."""
        from . import task_context
        if not 1000 <= budget <= 200_000:
            raise HTTPException(status_code=422, detail="budget must be between 1000 and 200000 characters")
        got = await wq.run_read(task_context.pack, db_path, task_id, budget, request.scope.get("state", {}).get("tr_person"), _caller())
        if got is None:
            raise HTTPException(status_code=404, detail="Task not found")
        return got

    @app.get("/api/nightshift", dependencies=[Depends(require_read)])
    async def api_nightshift(nights: int = 14):
        """The night shift's latest summary.json and the last nights' statuses (the folder is TR_NIGHTSHIFT_DIR; see docs/NIGHT-SHIFT.md)."""
        from . import nightshift_state
        return await wq.run_read(nightshift_state.read_state, None, max(1, min(nights, 60)))

    @app.get("/api/pilot", dependencies=[Depends(require_read)])
    async def api_pilot(project: str | None = None, days: int = 14):
        """The pilot report: decision wait, throughput, first-try passes, struggles, inbox minutes, time to join (pilot.py)."""
        import time as _t

        from . import pilot
        if not 1 <= days <= 365:
            raise HTTPException(status_code=422, detail="days must be between 1 and 365")
        return await wq.run_read(pilot.report, db_path, project, _t.time() - days * 86400)

    @app.get("/api/insights", dependencies=[Depends(require_read)])
    async def api_insights(project: str | None = None, days: int = 14):
        """How work flows, from the timeline: decision wait, lead and cycle time, give-backs, per agent (task_insights.py)."""
        import time as _t

        from . import task_insights
        if not 1 <= days <= 365:
            raise HTTPException(status_code=422, detail="days must be between 1 and 365")
        return await wq.run_read(task_insights.insights, db_path, project, _t.time() - days * 86400)

    # ── The weekly leaderboard (leaders.py).

    @app.get("/api/leaderboard", dependencies=[Depends(require_read)])
    async def api_leaderboard(request: Request, week: str | None = None, project: str | None = None, tz: str | None = None,
                              by: str | None = None, period: str | None = None, at: str | None = None):
        """Who moved the work in one week, month or year in tz (at=2026-W53, 2026-12 or 2026; the running one by default; week= is at=
        for a week), and how: finished, created, decided and helped, each in distinct cards, with imports and bulk edits apart. A
        person's token counts only the boards they may open. by ranks by one of the four and draws the charts: series is the period bar
        by bar and by person, calendar the year day by day, flow created against finished with the open cards, ai which AI delivered.
        text is the period in Markdown, to paste in a chat."""
        from . import leaders
        person = request.scope.get("state", {}).get("tr_person")
        try:
            return await wq.run_read(leaders.leaderboard, db_path, week, project, person, tz, by, None, period, at)
        except leaders.LeadersError as exc:
            raise HTTPException(status_code=leaders.status_of(exc), detail=str(exc))

    @app.get("/api/prs", dependencies=[Depends(require_read)])
    async def api_prs(request: Request, project: str | None = None):
        """The merge queue: open pull requests in the order to merge, the ready ones first and a stack in its order. Without project, whoever
        sees every board also gets the ones no card names (card is null). checked_at says when GitHub was last asked (pr_sync), stale
        that it was more than an hour ago."""
        from . import merge_queue
        cards = await wq.run_read(store.list_tasks, None, 10_000, project)
        person = request.scope.get("state", {}).get("tr_person") or {}
        return await wq.submit(merge_queue.read, db_path, [c for c in cards if c.get("status") != "rejected"],
                               not project and person.get("projects") is None)

    @app.post("/api/prs", dependencies=[Depends(require_write)])
    async def api_prs_save(body: dict, request: Request):
        """What GitHub has open now, from pr_sync after each pass, for admins: {repos: [owner/name], prs: [{repo, number, url, title,
        state, base, head}]}. It replaces what the last pass said."""
        from . import merge_queue
        _admin_only(request)
        try:
            return await wq.submit(merge_queue.save, db_path, body, _who_wrote(request))
        except merge_queue.QueueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/loose-ends", dependencies=[Depends(require_read)])
    async def api_loose_ends(request: Request, project: str | None = None):
        """Cards whose status is probably not true any more: merged but still open (landed), in progress though nobody has held them for a
        day (unheld), and closed by an AI in the last 14 days without proof (unproven)."""
        from . import proof
        return await wq.submit(proof.loose_ends, db_path, project, request.scope.get("state", {}).get("tr_person"))

    @app.post("/api/loose-ends", dependencies=[Depends(require_write)])
    async def api_loose_ends_tidy(body: dict, request: Request):
        """Put a group right, for admins: {key: landed|unheld, ids?, project?, apply}. landed closes the cards, unheld puts them back in to
        do. Without apply it says what would change. It is one bulk change: /api/bulk/{batch}/undo takes it back."""
        from . import proof
        _admin_only(request)
        try:
            return await _bulk(proof.tidy, body.get("key"), _who_wrote(request), body.get("ids"), body.get("project") or None, None,
                               body.get("apply") is True)
        except proof.ProofError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.post("/api/shelf", dependencies=[Depends(require_write)])
    async def api_shelf(days: int = 30, project: str | None = None, apply: bool = False, by: str = "groom"):
        """Which open cards nobody touched for ``days``; with apply=true they move to the later shelf (reversible)."""
        from . import task_inbox
        try:
            moved = await wq.submit(task_inbox.shelve, db_path, days, project, apply, None, by)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        if apply and moved:
            bus.publish("task_update", {"shelved": len(moved)})
        return {"applied": apply, "count": len(moved), "cards": moved}

    @app.post("/api/tasks/{task_id}/unshelve", dependencies=[Depends(require_write)])
    async def api_unshelve(task_id: str, by: str = "the host"):
        """Take a card off the later shelf, back into the queue."""
        from . import task_inbox
        if not await wq.submit(task_inbox.unshelve, db_path, task_id, by):
            raise HTTPException(status_code=404, detail="Task not found")
        bus.publish("task_update", {"id": task_id})
        return await wq.run_read(store.get_task, task_id)

    # ── Decisions: answered by picking one of the card's options, or by saying what instead (see task_decisions.py).

    @app.post("/api/tasks/{task_id}/act", dependencies=[Depends(require_write)])
    async def api_task_act(task_id: str, body: dict):
        """What a person chose for a card that waits on them (task_actions.py): back, later, done, trash, restore, or other with
        words. For the board and for bridges with the operator's token; a person's own token cannot (hive_scope.py)."""
        from . import task_actions
        try:
            r = await wq.submit(task_actions.act, db_path, task_id, body.get("action", ""), body.get("text", ""), body.get("by", "the host"))
        except task_actions.ActionError as exc:
            raise HTTPException(status_code=404 if str(exc) == "no such task" else 422, detail=str(exc))
        bus.publish("task_update", {"id": task_id, "status": r["status"]})
        return {**r, "task": await wq.run_read(store.get_task, task_id)}

    @app.post("/api/tasks/{task_id}/decide", dependencies=[Depends(require_write)])
    async def api_task_decide(task_id: str, body: dict):
        """Answer a decision: choice is an option's key, or other with text. For bridges (Slack, Trello) calling with the
        operator's token on a person's behalf; a person's own token is refused, because agents never decide."""
        from . import task_decisions
        try:
            decision = task_decisions.decide(db_path, task_id, body.get("choice", ""), body.get("text", ""), body.get("by", "the host"))
        except task_decisions.DecisionError as exc:
            raise HTTPException(status_code=404 if str(exc) == "no such task" else 422, detail=str(exc))
        bus.publish("task_update", {"id": task_id, "status": "done"})
        return {"decision": decision, "task": await wq.run_read(store.get_task, task_id)}

    # ── The shared clock, and named timers for loops ("work for 50 minutes"): see task_clock.py.

    @app.get("/api/clock")
    async def api_clock():
        """The server's time and the timers that are running."""
        from . import task_clock
        return {**task_clock.now(), "timers": task_clock.running(db_path)}

    @app.post("/api/timers/{name}", dependencies=[Depends(require_write)])
    async def api_timer_start(name: str, minutes: float, owner: str = "", note: str = ""):
        """Start a named timer for a timed run (minutes), with an owner and a note."""
        from . import task_clock
        try:
            return task_clock.start(db_path, name, minutes, owner, note)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/timers/{name}", dependencies=[Depends(require_read)])
    async def api_timer_get(name: str):
        """One timer: when it started, when it ends, and the report of what happened while it ran."""
        from . import task_clock
        timer = task_clock.get(db_path, name)
        if timer is None:
            raise HTTPException(status_code=404, detail="No such timer")
        return timer

    @app.get("/api/timers/{name}/report", dependencies=[Depends(require_read)])
    async def api_timer_report(name: str, project: str | None = None, fmt: str = "json"):
        """What the loop that ran under this timer did: done, given back, decisions raised and answered, cards discovered, cards still held."""
        import sqlite3 as _sq

        from . import task_report

        def _build():
            conn = _sq.connect(db_path, timeout=5)
            try:
                return task_report.for_timer(conn, db_path, name, project)
            finally:
                conn.close()
        rep = await wq.run_read(_build)
        if rep is None:
            raise HTTPException(status_code=404, detail="No such timer")
        if fmt == "markdown":
            return {"markdown": task_report.markdown(rep, f"Loop report: {name}"), **rep}
        return rep

    @app.post("/api/timers/{name}/report", dependencies=[Depends(require_write)])
    async def api_timer_report_post(name: str, card: str, project: str | None = None, author: str = "hive"):
        """Write the loop's report as a handover comment on a card (usually the sprint's map card)."""
        import sqlite3 as _sq

        from . import task_notes, task_report

        def _build():
            conn = _sq.connect(db_path, timeout=5)
            try:
                return task_report.for_timer(conn, db_path, name, project)
            finally:
                conn.close()
        rep = await wq.run_read(_build)
        if rep is None:
            raise HTTPException(status_code=404, detail="No such timer")
        try:
            c = task_notes.add(db_path, card, task_report.markdown(rep, f"Loop report: {name}"), author, "handover")
        except task_notes.CommentError as exc:
            raise HTTPException(status_code=404 if str(exc) == "no such task" else 422, detail=str(exc))
        return {"comment": c["id"], **rep}

    @app.delete("/api/timers/{name}", dependencies=[Depends(require_write)])
    async def api_timer_stop(name: str):
        """Stop a named timer."""
        from . import task_clock
        return {"stopped": task_clock.stop(db_path, name)}

    # ── What a runner tried: one row per attempt at a card, so the three-times rule has data (task_attempts.py).

    @app.post("/api/attempts", dependencies=[Depends(require_write)])
    async def api_attempt_record(body: dict):
        """Record one attempt at a card by a runner: the model, the outcome and the cost, so the three-times rule has data."""
        from . import task_attempts
        try:
            return task_attempts.record(db_path, body)
        except task_attempts.AttemptError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    @app.get("/api/attempts", dependencies=[Depends(require_read)])
    async def api_attempts(model: str | None = None, card: str | None = None, limit: int = 200):
        """Recorded attempts, filtered by model or card."""
        from . import task_attempts
        return {"results": task_attempts.rows(db_path, model, card, limit)}

    @app.get("/api/attempts/summary", dependencies=[Depends(require_read)])
    async def api_attempts_summary(model: str | None = None):
        """Attempts summed per model: how often each passes on the first try."""
        from . import task_attempts
        return {"results": task_attempts.summary(db_path, model)}

    @app.post("/api/bulk-store", dependencies=[Depends(require_write)])
    async def api_bulk_store(items: list[BulkStoreItem]):
        """Store multiple memories in a single request."""
        if not items:
            return {"ids": [], "count": 0}
        ids = []
        for item in items:
            mem_id = await wq.submit(
                store.store, item.text,
                metadata=item.metadata,
                tier=item.tier,
            )
            ids.append(mem_id)
        bus.publish("bulk_store", {"count": len(ids)})
        return {"ids": ids, "count": len(ids)}

    @app.post("/api/sync", dependencies=[Depends(require_write)])
    async def api_sync(body: SyncRequest):
        """
        Receive a file update from a thin-client live_sync daemon.

        The server chunks, embeds, and stores the file content — the client
        sends only a raw file payload, no local SQLite required.
        """
        path_obj = Path(body.path)

        # Deletion
        if body.content is None:
            deleted = await wq.submit(_delete_by_source_path, store, str(body.path))
            bus.publish("sync_delete", {"path": body.path, "chunks_removed": deleted})
            return {"path": body.path, "action": "deleted", "chunks_removed": deleted}

        # Write file to temp location, chunk it, then remove temp file
        import hashlib
        import tempfile
        content_bytes = body.content.encode("utf-8", errors="replace")
        content_hash  = hashlib.md5(content_bytes).hexdigest()

        with tempfile.NamedTemporaryFile(
            suffix=path_obj.suffix, delete=False, mode="w", encoding="utf-8"
        ) as tf:
            tf.write(body.content)
            tmp_path = Path(tf.name)

        try:
            chunks   = chunk_file(tmp_path, strategy=body.strategy)
        finally:
            tmp_path.unlink(missing_ok=True)

        if not chunks:
            return {"path": body.path, "action": "skipped", "chunks_added": 0}

        # Remove stale chunks for this path (via write queue so it's serialised)
        await wq.submit(_delete_by_source_path, store, str(body.path))

        # Store new chunks
        stored = 0
        client_tag = f" [{body.client_id}]" if body.client_id else ""
        for chunk in chunks:
            ctx  = _auto_context(chunk, path_obj)
            meta = {
                "source_path":   str(body.path),
                "source_hash":   content_hash,
                "auto_context":  ctx,
                "client_id":     body.client_id or "",
                "__live_sync__": True,
            }
            await wq.submit(store.store, chunk, metadata=meta, tier=body.tier)
            stored += 1

        bus.publish("sync_update", {
            "path":         body.path,
            "chunks_added": stored,
            "client_id":    body.client_id,
        })
        log.info("sync%s %s → %d chunks", client_tag, body.path, stored)
        return {"path": body.path, "action": "updated", "chunks_added": stored}

    @app.get("/api/stream")
    async def api_stream(
        request: Request,
        _auth: str = Depends(require_read),
    ):
        """Server-Sent Events stream — clients receive live memory updates."""
        q = bus.subscribe_queue()

        async def generator():
            yield 'data: {"event":"connected"}\n\n'
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        msg = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"data: {msg}\n\n"
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"  # keep connection alive through proxies
            finally:
                bus.unsubscribe_queue(q)

        return StreamingResponse(
            generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control":     "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    # ── MCP over SSE ──────────────────────────────────────────────────────────
    # Implements the MCP HTTP+SSE transport so VS Code / Cursor / Claude Desktop
    # can point directly at this server instead of running a local stdio process.

    # In-flight MCP sessions: session_id → asyncio.Queue of JSON-RPC responses
    _mcp_sessions: dict[str, asyncio.Queue] = {}
    app.state.mcp_sessions = _mcp_sessions  # open MCP sessions by id; a test registers one without holding an SSE stream open

    @app.get("/mcp/sse")
    async def mcp_sse(request: Request, _auth: str = Depends(require_read)):
        """
        MCP SSE transport endpoint.

        Clients connect here (GET) and receive a `endpoint` event that tells
        them where to POST JSON-RPC messages.  Subsequent tool call results
        are pushed back over this SSE connection.
        """
        session_id = str(uuid.uuid4())
        q: asyncio.Queue = asyncio.Queue(maxsize=512)
        _mcp_sessions[session_id] = q

        async def _stream():
            # First event: tell the client where to POST messages
            endpoint_url = f"/mcp/messages?session_id={session_id}"
            yield f"event: endpoint\ndata: {json.dumps({'uri': endpoint_url})}\n\n"
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        msg = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"data: {msg}\n\n"
                    except asyncio.TimeoutError:
                        # heartbeat
                        yield ": ping\n\n"
            finally:
                _mcp_sessions.pop(session_id, None)

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/mcp/messages")
    async def mcp_messages(
        request: Request,
        session_id: str,
        _auth: str = Depends(require_read),
    ):
        """Receive a JSON-RPC request from an MCP client and process it.

        The connection needs a read token; a tool that changes memory needs the tier the REST route for the same act needs (write),
        so a read-only token can search and recall over MCP and can no longer remember or delete."""
        q = _mcp_sessions.get(session_id)
        if q is None:
            raise HTTPException(status_code=404, detail="Unknown MCP session")

        body = await request.json()
        method = body.get("method", "")
        params = body.get("params", {})
        req_id = body.get("id")
        if method == "tools/call":
            needed = _MCP_TOOL_TIER.get(str(params.get("name", "")), _TokenTier.WRITE)  # an unlisted tool is not trusted with less than write
            if _TIER_RANK.get(_auth, 0) < _TIER_RANK[needed]:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                    detail=f"Token tier '{_auth}' insufficient for tool '{params.get('name', '')}': need '{needed}'")

        result = await _dispatch_mcp(method, params, store, wq)
        response = {"jsonrpc": "2.0", "id": req_id, "result": result}
        await q.put(json.dumps(response))
        return JSONResponse({"status": "queued"})

    # ── The work MCP over HTTP: the agent tools for hosts that cannot run a local command ─────────────────────
    # Streamable HTTP, stateless, JSON answers only (no server-to-client stream): one JSON-RPC message or a batch per POST.
    # Each tool calls this Hive's own REST API with the caller's token, so every rule, tier and board scope of the REST
    # routes applies unchanged, and a teammate's agent keeps to that teammate's boards (work_mcp.py, docs/API.md).

    def _self_url(request: Request) -> str:
        if os.environ.get("TR_HIVE_SELF_URL"):
            return os.environ["TR_HIVE_SELF_URL"].rstrip("/")
        host, port = (request.scope.get("server") or ("127.0.0.1", 8000))[:2]
        if host in ("0.0.0.0", "::", "", None):
            host = "127.0.0.1"
        return f"http://{'[' + host + ']' if ':' in str(host) else host}:{port}"

    @app.post("/mcp/work")
    async def mcp_work(request: Request, _auth: str = Depends(require_read)):
        """The work MCP (inbox, claim, context, find, propose, evidence, release, done) over HTTP. Point an MCP client that
        speaks Streamable HTTP at this URL with `Authorization: Bearer <your token>`. Writing tools need a write token."""
        from . import work_mcp
        try:
            msg = await request.json()
        except ValueError:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}, status_code=400)
        header = request.headers.get("Authorization", "")
        token = header[len("Bearer "):] if header.startswith("Bearer ") else ""
        from . import people as _people
        agent = _people._clean(request.headers.get("x-tr-agent") or "", 60)   # who is calling: signs every change a tool makes
        said = {k: request.headers.get(k) or "" for k in ("X-TR-Person", "X-TR-AI")}   # counts only on the shared token (who.py)
        out = await asyncio.to_thread(work_mcp.handle_remote, msg, _self_url(request), token, agent, said)
        if out is None:   # only notifications: nothing to answer
            return Response(status_code=202)
        return JSONResponse(out)

    @app.get("/mcp/work")
    async def mcp_work_stream():
        """No server-to-client stream is offered: every answer comes back on its POST."""
        return Response(status_code=405, headers={"Allow": "POST"})

    # ── Mount Memory Explorer dashboard at root ───────────────────────────────
    # The explorer Starlette app provides:
    #   /          → 3D force-graph dashboard (memory_explorer.html)
    #   /api/graph  → graph JSON for the visualisation
    #   /api/query  → RFT period query
    #   /api/events → SSE live-update stream
    #   /tasks      → task backlog CRUD
    #   /dream-*    → dream/REM reports
    # FastAPI's own routes (/health, /api/store, /api/search, /api/stream,
    # /mcp/*, /docs) are matched first, so there are no conflicts.
    try:
        import sys as _sys
        # a checkout's tools/, else the copy a wheel ships inside the package
        _here = Path(__file__).parent
        _tools_dir = str(next((d for d in (_here.parent.parent / "tools", _here / "_explorer") if (d / "memory_explorer.py").exists()),
                              _here.parent.parent / "tools"))
        if _tools_dir not in _sys.path:
            _sys.path.insert(0, _tools_dir)
        import memory_explorer as _me
        # The dashboard and the board write cards and memories, so when the Hive has tokens the dashboard needs one too: the
        # shared read-write token, or the admin one. (A read-only token can use the API's read routes and nothing here.)
        _writer = next((t for t, tier in _tokens.items() if tier in (_TokenTier.WRITE, _TokenTier.ADMIN)), "")
        _me.HIVE_IS_HERE = True   # Connect your agent gives teammates this address as the Hive's
        _explorer_app = _me.make_app(db_path, _writer if _auth_enabled else None)
        app.mount("/", _explorer_app, name="explorer")
        log.info("Memory Explorer dashboard mounted at /")
    except Exception as _exc:
        log.warning("Memory Explorer could not be mounted: %s", _exc)

    return app


async def _dispatch_mcp(
    method: str,
    params: dict[str, Any],
    store,
    wq: _WriteQueue,
) -> Any:
    """Route an MCP JSON-RPC method to the appropriate store operation."""

    if method == "tools/list":
        return {
            "tools": [
                {
                    "name": "remember",
                    "description": "Store a memory in the hive mind.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "text":       {"type": "string"},
                            "tier":       {"type": "string", "enum": ["working","episodic","semantic"]},
                            "importance": {"type": "number"},
                        },
                        "required": ["text"],
                    },
                },
                {
                    "name": "search",
                    "description": "Search the hive mind for relevant memories.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string"},
                            "k":     {"type": "integer", "default": 10},
                        },
                        "required": ["query"],
                    },
                },
                {
                    "name": "get_context",
                    "description": "Get formatted context string for prompt injection.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "task":      {"type": "string"},
                            "max_chars": {"type": "integer", "default": 2000},
                        },
                        "required": ["task"],
                    },
                },
                {
                    "name": "stats",
                    "description": "Get hive mind memory statistics.",
                    "inputSchema": {"type": "object", "properties": {}},
                },
                {
                    "name": "get_recent",
                    "description": "List the most recently stored memories.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "k":    {"type": "integer", "default": 10},
                            "tier": {"type": "string", "enum": ["working", "episodic", "semantic"]},
                        },
                    },
                },
                {
                    "name": "delete",
                    "description": "Delete a specific memory by ID.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "memory_id": {"type": "string"},
                        },
                        "required": ["memory_id"],
                    },
                },
                {
                    "name": "spectral_stats",
                    "description": (
                        "Return the Ramanujan period distribution across stored memories. "
                        "Shows which Ramanujan periods dominate the corpus, entropy of "
                        "the distribution, and a per-tier breakdown. Used to test whether "
                        "semantic domains cluster in Ramanujan period space (DUST H1)."
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "tier":  {"type": "string", "enum": ["working", "episodic", "semantic"]},
                            "top_n": {"type": "integer", "default": 20},
                        },
                    },
                },
                {
                    "name": "get_project_context",
                    "description": (
                        "Return the project's Vision Statement, Architecture diagram, and Roadmap "
                        "in a single formatted block ready for prompt injection. "
                        "Call this at the start of any session to orient yourself in the project. "
                        "Returns a markdown string with ## Vision, ## Architecture (Mermaid), "
                        "and ## Roadmap sections. Empty sections are marked '(not set)'."
                    ),
                    "inputSchema": {"type": "object", "properties": {}},
                },
            ]
        }

    if method == "tools/call":
        tool_name = params.get("name", "")
        args      = params.get("arguments", {})

        if tool_name == "remember":
            # Use store() directly so the tier param is respected
            tier   = args.get("tier", "episodic")
            mem_id = await wq.submit(
                store.store, args["text"],
                metadata={"importance": float(args.get("importance", 0.5))},
                tier=tier,
            )
            return {"content": [{"type": "text", "text": f"Stored memory: {mem_id}"}]}

        if tool_name == "search":
            results = await wq.run_read(
                store.search, args["query"],
                k=int(args.get("k", 10)),
                tier=args.get("tier"),
            )
            texts = [
                {"id": r["id"], "text": r["text"], "score": r.get("score", 0)}
                for r in results
            ]
            return {"content": [{"type": "text", "text": json.dumps(texts, indent=2)}]}

        if tool_name == "get_context":
            ctx = await wq.run_read(
                store.get_context,
                args["task"],
                int(args.get("max_chars", 2000)),
            )
            return {"content": [{"type": "text", "text": ctx}]}

        if tool_name == "stats":
            s = await wq.run_read(store.stats)
            return {"content": [{"type": "text", "text": json.dumps(s, indent=2)}]}

        if tool_name == "get_recent":
            results = await wq.run_read(
                store.recent,
                k=int(args.get("k", 10)),
                tier=args.get("tier"),
            )
            items = [
                {"id": r["id"], "text": r["text"][:200], "tier": r.get("tier")}
                for r in results
            ]
            return {"content": [{"type": "text", "text": json.dumps(items, indent=2)}]}

        if tool_name == "delete":
            ok = await wq.submit(store.delete, args["memory_id"])
            if not ok:
                return {"content": [{"type": "text", "text": f"Memory not found: {args['memory_id']}"}]}
            return {"content": [{"type": "text", "text": f"Deleted: {args['memory_id']}"}]}

        if tool_name == "spectral_stats":
            ss = await wq.run_read(
                store.spectral_stats,
                tier=args.get("tier"),
                top_n=int(args.get("top_n", 20)),
            )
            return {"content": [{"type": "text", "text": json.dumps(ss, indent=2)}]}

        if tool_name == "get_project_context":
            import json as _json

            def _fetch_tag(tag):
                rows = store._conn.execute(
                    "SELECT text, created_at FROM memories "
                    "WHERE json_extract(metadata_json,'$.__tag__')=? "
                    "ORDER BY created_at DESC LIMIT 1",
                    (tag,),
                ).fetchall()
                return rows[0][0] if rows else None

            def _load_project():
                v = _fetch_tag("__vision__")
                a = _fetch_tag("__architecture__")
                r = _fetch_tag("__roadmap__")
                i = _fetch_tag("__latent_intent__")
                vision  = v.replace("__vision__ ", "", 1).strip()       if v else "(not set)"
                arch    = (a.replace("__architecture__ ", "", 1)
                            .strip()
                            .removeprefix("```mermaid").removesuffix("```").strip()) if a else "(not set)"
                roadmap = r.replace("__roadmap__ ", "", 1).strip()      if r else "(not set)"
                intent  = i.strip()                                      if i else "(not set — run `total-recall intent update`)"
                arch_block = f"```mermaid\n{arch}\n```" if a else "(not set)"
                return (
                    f"## Vision Statement\n\n{vision}\n\n"
                    f"## Architecture\n\n{arch_block}\n\n"
                    f"## Roadmap\n\n{roadmap}\n\n"
                    f"## Latent Intent (behavioral fingerprint)\n\n{intent}\n\n"
                    f"## MCP Retrieval\n"
                    f"- All: `get_project_context()`\n"
                    f"- Individual: `search_memories(tier=\"semantic\", query=\"__vision__\")`\n"
                    f"- Intent update: `total-recall intent update --ollama <model>`\n"
                )

            ctx = await wq.run_read(_load_project)
            return {"content": [{"type": "text", "text": ctx}]}

        raise ValueError(f"Unknown tool: {tool_name}")

    if method == "initialize":
        return {
            "protocolVersion": "2024-11-05",
            "capabilities":    {"tools": {}},
            "serverInfo":      {"name": "total-recall-hive", "version": "1.0.0"},
        }

    if method == "ping":
        return {}

    raise ValueError(f"Unsupported method: {method}")


# ── Server entrypoint ─────────────────────────────────────────────────────────

def serve(
    db_path:    str,
    host:       str  = "127.0.0.1",                  # this computer only; a server passes 0.0.0.0 (the image does) and sits behind its edge
    port:       int  = 8000,
    secret:     str  = "",
    workers:    int  = 1,
    log_level:  str  = "info",
    no_browser: bool = False,
) -> None:
    """Start the Hive Mind server (blocking)."""
    import uvicorn

    # Resolve and validate the DB path
    db_abs = str(Path(db_path).expanduser().resolve())
    if not os.path.exists(db_abs):
        # Auto-create if parent dir exists
        parent = Path(db_abs).parent
        if not parent.exists():
            raise FileNotFoundError(f"Database directory not found: {parent}")

    os.environ["TR_BOARD_BIND"] = host   # the board mounted at / warns on People when anyone who reaches it is an admin
    app = make_hive_app(db_abs, secret=secret)

    tty  = __import__("sys").stdout.isatty()
    R    = "\033[0m"  if tty else ""
    B    = "\033[1m"  if tty else ""
    C    = "\033[36m" if tty else ""
    G    = "\033[32m" if tty else ""
    Y    = "\033[33m" if tty else ""
    D    = "\033[90m" if tty else ""
    M    = "\033[95m" if tty else ""
    sep  = f"  {D}{'─' * 58}{R}"

    auth_status = (
        f"{G}enabled{R}  {D}(HIVE_SECRET / HIVE_READ_TOKEN / HIVE_ADMIN_TOKEN){R}"
        if secret or os.environ.get("HIVE_SECRET")
        else f"{Y}disabled{R}  {D}— set HIVE_SECRET to enable{R}"
    )

    url  = f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}"
    link = f"\033]8;;{url}\033\\{url}\033]8;;\033\\" if tty else url

    print(f"\n  {C}{B}◈  T O T A L   R E C A L L  ·  T H E   H I V E{R}")
    print(sep)
    print(f"  {G}▸{R}  {D}DATABASE   {R}  {B}{db_abs}{R}")
    print(f"  {G}▸{R}  {D}API        {R}  {B}{link}/docs{R}  {D}(the REST API and its docs){R}")
    print(f"  {M}▸{R}  {D}BOARD      {R}  {B}{link}/board{R}  {D}← open this{R}")
    print(f"  {G}▸{R}  {D}AUTH       {R}  {auth_status}")
    print(sep)
    print(f"  {D}The board on its own port:  total-recall explore --db {db_abs}   (http://localhost:7331/board){R}")
    print(f"  {D}Your agents:  claude mcp add total-recall-work -e HIVE={url} -- total-recall mcp --work{R}")
    print(f"  {D}A shell:      HIVE={url} tr-board next <board>{R}")
    print(sep)
    print(f"  {D}Stop → Ctrl-C{R}\n")

    if tty and not no_browser:
        import threading
        import webbrowser
        threading.Timer(1.5, lambda: webbrowser.open_new_tab(f"{url}/board")).start()

    uvicorn.run(app, host=host, port=port, log_level=log_level, workers=workers)
