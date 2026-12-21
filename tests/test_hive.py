"""
tests/test_hive.py — Tests for the Hive Mind server and thin client.

Tests cover:
  - HiveClient fallback buffer (offline resilience)
  - make_hive_app: health, stats, store, search, delete, sync
  - Auth: missing token → 401, wrong token → 403, correct → 200
  - MCP dispatch: initialize, tools/list, tools/call
  - _WriteQueue: serialises concurrent writes
  - live_sync --hive-url integration (unit-level, no real server)
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_store(tmp_path):
    """Create an in-memory MemoryStore for testing."""
    from total_recall.store import MemoryStore
    return MemoryStore(":memory:")


# ── _WriteQueue ───────────────────────────────────────────────────────────────

class TestWriteQueue:
    def test_serialises_writes(self, tmp_path):
        """Multiple concurrent submissions are executed one at a time."""
        from total_recall.hive_server import _WriteQueue

        store  = _make_store(tmp_path)
        wq     = _WriteQueue(store)

        async def _run():
            await wq.start()
            results = await asyncio.gather(
                wq.submit(store.store, "alpha", tier="episodic"),
                wq.submit(store.store, "beta",  tier="episodic"),
                wq.submit(store.store, "gamma", tier="episodic"),
            )
            await wq.stop()
            return results

        ids = asyncio.run(_run())
        assert len(ids) == 3
        # All IDs should be distinct UUIDs
        assert len(set(ids)) == 3

    def test_read_does_not_queue(self, tmp_path):
        """run_read executes without going through the write queue."""
        from total_recall.hive_server import _WriteQueue

        store = _make_store(tmp_path)
        store.store("hello", tier="episodic")
        wq    = _WriteQueue(store)

        async def _run():
            await wq.start()
            result = await wq.run_read(store.stats)
            await wq.stop()
            return result

        stats = asyncio.run(_run())
        assert isinstance(stats, dict)


# ── _EventBus ─────────────────────────────────────────────────────────────────

class TestEventBus:
    def test_publish_and_receive(self):
        from total_recall.hive_server import _EventBus

        bus = _EventBus()

        async def _run():
            # Use subscribe_queue() for eager registration
            q = bus.subscribe_queue()
            bus.publish("store", {"id": "abc"})
            msg = await asyncio.wait_for(q.get(), timeout=1.0)
            bus.unsubscribe_queue(q)
            return [json.loads(msg)]

        messages = asyncio.run(_run())
        assert len(messages) == 1
        assert messages[0]["event"] == "store"
        assert messages[0]["data"]["id"] == "abc"

    def test_full_queue_drops_silently(self):
        """A listener with a full queue is removed without crashing."""
        from total_recall.hive_server import _EventBus

        bus = _EventBus()

        async def _run():
            import asyncio
            q = asyncio.Queue(maxsize=1)
            bus._listeners.append(q)
            # Overflow the queue
            for i in range(5):
                bus.publish("x", {"i": i})
            # Dead listener should have been cleaned up
            assert q not in bus._listeners

        asyncio.run(_run())


# ── FastAPI app (integration) ─────────────────────────────────────────────────

@pytest.fixture()
def hive_client(tmp_path):
    """Return a TestClient wrapping a fresh hive app with auth disabled."""
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    db = str(tmp_path / "hive_test.db")
    app = make_hive_app(db)
    with TestClient(app) as client:
        yield client


@pytest.fixture()
def authed_hive_client(tmp_path):
    """Hive app with HIVE_SECRET=testtoken."""
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    db = str(tmp_path / "hive_authed.db")
    app = make_hive_app(db, secret="testtoken")
    with TestClient(app) as client:
        yield client, "testtoken"


class TestHiveAppHealth:
    def test_root_opens_the_board_its_banner_names(self, hive_client):
        """The Hive's banner says "BOARD .../board ← open this": / goes there, and the memory explorer is at /memory."""
        r = hive_client.get("/", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/board"
        assert hive_client.get("/board").status_code == 200
        assert "<html" in hive_client.get("/memory").text.lower()

    def test_health_no_auth(self, hive_client):
        r = hive_client.get("/health")
        assert r.status_code == 200
        assert r.json()["status"] == "ok"

    def test_docs_reachable(self, hive_client):
        r = hive_client.get("/docs")
        assert r.status_code == 200


class TestHiveAppAuth:
    def test_missing_token_401(self, authed_hive_client):
        client, _ = authed_hive_client
        r = client.get("/api/stats")
        assert r.status_code == 401

    def test_wrong_token_401(self, authed_hive_client):
        """A token the Hive does not know is not signed in (401, so a client signs in again), not refused (403)."""
        client, _ = authed_hive_client
        r = client.get("/api/stats", headers={"Authorization": "Bearer wrong"})
        assert r.status_code == 401 and r.headers.get("www-authenticate") == "Bearer"

    def test_correct_token_200(self, authed_hive_client):
        client, token = authed_hive_client
        r = client.get("/api/stats", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200

    def test_health_bypasses_auth(self, authed_hive_client):
        client, _ = authed_hive_client
        r = client.get("/health")
        assert r.status_code == 200


class TestHiveAppStoreSearch:
    def test_store_returns_id(self, hive_client):
        r = hive_client.post("/api/store", json={"text": "hello world", "tier": "episodic"})
        assert r.status_code == 200
        assert "id" in r.json()

    def test_search_returns_results(self, hive_client):
        hive_client.post("/api/store", json={"text": "Ramanujan period compression", "tier": "episodic"})
        r = hive_client.get("/api/search", params={"q": "Ramanujan", "k": 5})
        assert r.status_code == 200
        data = r.json()
        assert "results" in data
        assert data["count"] >= 1

    def test_search_post_body(self, hive_client):
        hive_client.post("/api/store", json={"text": "FastAPI hive server", "tier": "episodic"})
        r = hive_client.post("/api/search", json={"query": "FastAPI", "k": 3})
        assert r.status_code == 200
        assert r.json()["count"] >= 1

    def test_recall_memory(self, hive_client):
        r  = hive_client.post("/api/store", json={"text": "persistent recall test"})
        id = r.json()["id"]
        r2 = hive_client.get(f"/api/memories/{id}")
        assert r2.status_code == 200
        assert r2.json()["text"] == "persistent recall test"

    def test_recall_missing_404(self, hive_client):
        r = hive_client.get("/api/memories/00000000-0000-0000-0000-000000000000")
        assert r.status_code == 404

    def test_delete_memory(self, hive_client):
        r  = hive_client.post("/api/store", json={"text": "delete me"})
        id = r.json()["id"]
        r2 = hive_client.delete(f"/api/memories/{id}")
        assert r2.status_code == 200
        r3 = hive_client.get(f"/api/memories/{id}")
        assert r3.status_code == 404


class TestHiveAppSync:
    def test_sync_file_indexes_chunks(self, hive_client, tmp_path):
        content = "\n".join(
            [f"def func_{i}():" + "\n    pass" for i in range(5)]
        )
        r = hive_client.post("/api/sync", json={
            "path":     "test_module.py",
            "content":  content,
            "strategy": "functions",
            "tier":     "semantic",
        })
        assert r.status_code == 200
        data = r.json()
        assert data["action"] == "updated"
        assert data["chunks_added"] >= 1

    def test_sync_delete(self, hive_client):
        # Index first
        hive_client.post("/api/sync", json={
            "path":    "to_delete.py",
            "content": "x = 1\n",
            "strategy": "file",
        })
        # Then delete
        r = hive_client.post("/api/sync", json={
            "path":    "to_delete.py",
            "content": None,
        })
        assert r.status_code == 200
        assert r.json()["action"] == "deleted"

    def test_sync_empty_file_skipped(self, hive_client):
        r = hive_client.post("/api/sync", json={
            "path":    "empty.py",
            "content": "   \n  \n",
        })
        assert r.status_code == 200
        assert r.json()["action"] == "skipped"


# ── MCP dispatch ──────────────────────────────────────────────────────────────

class TestMCPDispatch:
    """_dispatch_mcp tests — each test manages its own event loop lifetime."""

    def _run_mcp(self, tmp_path, method, params):
        """Helper: start wq, dispatch, stop — all in one asyncio.run()."""
        from total_recall.hive_server import _dispatch_mcp, _WriteQueue
        store = _make_store(tmp_path)
        wq    = _WriteQueue(store)

        async def _inner():
            await wq.start()
            try:
                return await _dispatch_mcp(method, params, store, wq)
            finally:
                await wq.stop()

        return asyncio.run(_inner())

    def test_initialize(self, tmp_path):
        result = self._run_mcp(tmp_path, "initialize", {})
        assert result["protocolVersion"] == "2024-11-05"
        assert "tools" in result["capabilities"]

    def test_tools_list(self, tmp_path):
        result = self._run_mcp(tmp_path, "tools/list", {})
        names = [t["name"] for t in result["tools"]]
        assert "remember"    in names
        assert "search"      in names
        assert "get_context" in names
        assert "stats"       in names

    def test_tools_call_remember(self, tmp_path):
        result = self._run_mcp(
            tmp_path, "tools/call",
            {"name": "remember", "arguments": {"text": "MCP remember test"}},
        )
        assert "Stored memory" in result["content"][0]["text"]

    def test_tools_call_search(self, tmp_path):
        from total_recall.hive_server import _dispatch_mcp, _WriteQueue
        store = _make_store(tmp_path)
        wq    = _WriteQueue(store)

        async def _inner():
            await wq.start()
            try:
                await _dispatch_mcp(
                    "tools/call",
                    {"name": "remember", "arguments": {"text": "RFT compression algorithm"}},
                    store, wq,
                )
                return await _dispatch_mcp(
                    "tools/call",
                    {"name": "search", "arguments": {"query": "RFT", "k": 3}},
                    store, wq,
                )
            finally:
                await wq.stop()

        result = asyncio.run(_inner())
        items = json.loads(result["content"][0]["text"])
        assert isinstance(items, list)

    def test_unknown_method_raises(self, tmp_path):
        from total_recall.hive_server import _dispatch_mcp, _WriteQueue
        store = _make_store(tmp_path)
        wq    = _WriteQueue(store)

        async def _inner():
            await wq.start()
            try:
                return await _dispatch_mcp("nonexistent/method", {}, store, wq)
            finally:
                await wq.stop()

        with pytest.raises(ValueError, match="Unsupported method"):
            asyncio.run(_inner())


# ── HiveClient (offline buffering) ────────────────────────────────────────────

class TestHiveClientFallback:
    def test_buffers_when_server_unreachable(self, tmp_path):
        """Writes go to the local fallback DB when the server is down."""
        from total_recall.hive_client import HiveClient

        fb_path = str(tmp_path / "fallback.db")
        client  = HiveClient(
            hive_url    = "http://127.0.0.1:19999",  # nothing listening here
            fallback_db = fb_path,
            timeout_s   = 0.1,   # fast timeout for tests
        )
        client.store("hello offline world", tier="episodic")
        client.close()

        # Verify the write landed in the fallback DB
        conn = sqlite3.connect(fb_path)
        rows = conn.execute("SELECT endpoint, payload_json FROM pending").fetchall()
        conn.close()

        assert len(rows) == 1
        assert rows[0][0] == "/api/store"
        payload = json.loads(rows[0][1])
        assert payload["text"] == "hello offline world"

    def test_online_flag_false_when_unreachable(self, tmp_path):
        from total_recall.hive_client import HiveClient

        client = HiveClient(
            hive_url    = "http://127.0.0.1:19998",
            fallback_db = str(tmp_path / "fb2.db"),
            timeout_s   = 0.1,
        )
        assert client.is_online() is False
        client.close()

    def test_default_client_id_format(self, tmp_path):
        from total_recall.hive_client import _default_client_id
        cid = _default_client_id()
        assert "@" in cid


# ── Token tier table ──────────────────────────────────────────────────────────

class TestTokenTiers:
    def test_build_from_env(self, monkeypatch):
        from total_recall.hive_server import _build_token_table, _TokenTier
        monkeypatch.setenv("HIVE_SECRET",      "rw_token")
        monkeypatch.setenv("HIVE_READ_TOKEN",  "ro_token")
        monkeypatch.setenv("HIVE_ADMIN_TOKEN", "admin_token")
        table = _build_token_table()
        assert table["rw_token"]    == _TokenTier.WRITE
        assert table["ro_token"]    == _TokenTier.READ
        assert table["admin_token"] == _TokenTier.ADMIN

    def test_empty_when_no_env(self, monkeypatch):
        from total_recall.hive_server import _build_token_table
        monkeypatch.delenv("HIVE_SECRET",      raising=False)
        monkeypatch.delenv("HIVE_READ_TOKEN",  raising=False)
        monkeypatch.delenv("HIVE_ADMIN_TOKEN", raising=False)
        assert _build_token_table() == {}


# ── New endpoints ─────────────────────────────────────────────────────────────

class TestHiveAppContext:
    def test_context_returns_string(self, hive_client):
        hive_client.post("/api/store", json={"text": "RFT period compression encodes semantics"})
        r = hive_client.get("/api/context", params={"task": "compression", "max_chars": 500})
        assert r.status_code == 200
        data = r.json()
        assert "context" in data
        assert isinstance(data["context"], str)
        assert data["task"] == "compression"

    def test_context_empty_task(self, hive_client):
        r = hive_client.get("/api/context", params={"task": ""})
        assert r.status_code == 200
        assert "context" in r.json()


class TestHiveAppRecent:
    def test_recent_returns_list(self, hive_client):
        hive_client.post("/api/store", json={"text": "alpha recent memory", "tier": "episodic"})
        r = hive_client.get("/api/recent", params={"k": 5})
        assert r.status_code == 200
        data = r.json()
        assert "results" in data
        assert data["count"] >= 1

    def test_recent_respects_tier(self, hive_client):
        hive_client.post("/api/store", json={"text": "tier-specific entry", "tier": "semantic"})
        r = hive_client.get("/api/recent", params={"k": 10, "tier": "semantic"})
        assert r.status_code == 200
        for entry in r.json()["results"]:
            assert entry.get("tier") == "semantic"


class TestHiveAppUpdatePromote:
    def test_update_memory(self, hive_client):
        r   = hive_client.post("/api/store", json={"text": "original text"})
        mid = r.json()["id"]
        r2  = hive_client.patch(f"/api/memories/{mid}", json={"text": "updated text"})
        assert r2.status_code == 200
        data = r2.json()
        assert "new_id" in data
        # Old id is gone, new id has updated text
        r3 = hive_client.get(f"/api/memories/{data['new_id']}")
        assert r3.status_code == 200
        assert r3.json()["text"] == "updated text"

    def test_update_missing_404(self, hive_client):
        r = hive_client.patch(
            "/api/memories/00000000-0000-0000-0000-000000000000",
            json={"text": "nope"},
        )
        assert r.status_code == 404

    def test_promote_memory(self, hive_client):
        r   = hive_client.post("/api/store", json={"text": "promote me", "tier": "episodic"})
        mid = r.json()["id"]
        r2  = hive_client.post(f"/api/memories/{mid}/promote", json={"to_tier": "semantic"})
        assert r2.status_code == 200
        assert r2.json()["to_tier"] == "semantic"

    def test_promote_invalid_tier_422(self, hive_client):
        r   = hive_client.post("/api/store", json={"text": "tier test"})
        mid = r.json()["id"]
        r2  = hive_client.post(f"/api/memories/{mid}/promote", json={"to_tier": "nonexistent"})
        assert r2.status_code == 422

    def test_promote_missing_404(self, hive_client):
        r = hive_client.post(
            "/api/memories/00000000-0000-0000-0000-000000000000/promote",
            json={"to_tier": "semantic"},
        )
        assert r.status_code == 404


class TestHiveAppBulkStore:
    def test_bulk_store_returns_ids(self, hive_client):
        items = [
            {"text": "bulk item one",   "tier": "episodic"},
            {"text": "bulk item two",   "tier": "episodic"},
            {"text": "bulk item three", "tier": "semantic"},
        ]
        r = hive_client.post("/api/bulk-store", json=items)
        assert r.status_code == 200
        data = r.json()
        assert data["count"] == 3
        assert len(data["ids"]) == 3

    def test_bulk_store_empty(self, hive_client):
        r = hive_client.post("/api/bulk-store", json=[])
        assert r.status_code == 200
        assert r.json()["count"] == 0


class TestHiveStatsEnriched:
    def test_stats_include_connected_clients(self, hive_client):
        r = hive_client.get("/api/stats")
        assert r.status_code == 200
        data = r.json()
        assert "connected_clients" in data
        assert isinstance(data["connected_clients"], int)

    def test_stats_include_uptime(self, hive_client):
        r = hive_client.get("/api/stats")
        data = r.json()
        assert "uptime_s" in data
        assert data["uptime_s"] >= 0


class TestMCPNewTools:
    def _run_mcp(self, tmp_path, method, params):
        from total_recall.hive_server import _dispatch_mcp, _WriteQueue
        store = _make_store(tmp_path)
        wq    = _WriteQueue(store)

        async def _inner():
            await wq.start()
            try:
                return await _dispatch_mcp(method, params, store, wq)
            finally:
                await wq.stop()

        return asyncio.run(_inner())

    def test_tools_list_includes_new(self, tmp_path):
        result = self._run_mcp(tmp_path, "tools/list", {})
        names  = [t["name"] for t in result["tools"]]
        assert "get_recent" in names
        assert "delete"     in names

    def test_get_recent(self, tmp_path):
        from total_recall.hive_server import _dispatch_mcp, _WriteQueue
        store = _make_store(tmp_path)
        wq    = _WriteQueue(store)

        async def _inner():
            await wq.start()
            try:
                await _dispatch_mcp("tools/call",
                    {"name": "remember", "arguments": {"text": "recent item for mcp test"}},
                    store, wq)
                return await _dispatch_mcp("tools/call",
                    {"name": "get_recent", "arguments": {"k": 5}},
                    store, wq)
            finally:
                await wq.stop()

        result = asyncio.run(_inner())
        items  = json.loads(result["content"][0]["text"])
        assert isinstance(items, list)
        assert len(items) >= 1

    def test_delete_tool(self, tmp_path):
        from total_recall.hive_server import _dispatch_mcp, _WriteQueue
        store = _make_store(tmp_path)
        wq    = _WriteQueue(store)

        async def _inner():
            await wq.start()
            try:
                stored = await _dispatch_mcp("tools/call",
                    {"name": "remember", "arguments": {"text": "delete me via mcp"}},
                    store, wq)
                mem_id = stored["content"][0]["text"].split(": ")[-1].strip()
                return await _dispatch_mcp("tools/call",
                    {"name": "delete", "arguments": {"memory_id": mem_id}},
                    store, wq)
            finally:
                await wq.stop()

        result = asyncio.run(_inner())
        assert "Deleted" in result["content"][0]["text"]


class TestHiveTaskEdit:
    """PATCH /api/tasks/{id} edits the title and merges metadata, and keeps the task's id and history."""

    def _make(self, client):
        r = client.post("/api/tasks", json={"title": "Old title", "description": "Do it", "priority": 20,
                                            "project": "p1", "metadata": {"stage": "L1", "size": "S"}})
        assert r.status_code == 200
        return r.json()["id"]

    def test_title_is_edited_and_the_id_survives(self, hive_client):
        tid = self._make(hive_client)
        r = hive_client.patch(f"/api/tasks/{tid}", json={"title": "New title"})
        assert r.status_code == 200
        assert r.json()["id"] == tid
        assert r.json()["title"] == "New title"
        assert r.json()["description"] == "Do it"

    def test_metadata_is_merged_key_by_key_and_null_removes(self, hive_client):
        tid = self._make(hive_client)
        r = hive_client.patch(f"/api/tasks/{tid}", json={"metadata": {"sprint": "S1", "size": None}})
        meta = r.json()["metadata"]
        assert meta == {"project": "p1", "stage": "L1", "sprint": "S1"}

    def test_a_task_can_change_project(self, hive_client):
        tid = self._make(hive_client)
        hive_client.patch(f"/api/tasks/{tid}", json={"metadata": {"project": "p2"}})
        assert [t["id"] for t in hive_client.get("/api/tasks?project=p2").json()["results"]] == [tid]
        assert hive_client.get("/api/tasks?project=p1").json()["results"] == []

    def test_an_empty_title_is_refused_and_nothing_changes(self, hive_client):
        tid = self._make(hive_client)
        assert hive_client.patch(f"/api/tasks/{tid}", json={"title": "  "}).status_code == 422
        assert hive_client.get(f"/api/tasks/{tid}").json()["title"] == "Old title"

    def test_the_previous_title_is_kept_as_a_revision(self, hive_client, tmp_path):
        import sqlite3
        tid = self._make(hive_client)
        hive_client.patch(f"/api/tasks/{tid}", json={"title": "New title"})
        rows = sqlite3.connect(str(tmp_path / "hive_test.db")).execute(
            "SELECT title, description FROM task_revisions WHERE task_id = ?", (tid,)).fetchall()
        assert rows == [("Old title", "Do it")]

    def test_an_unknown_task_is_404(self, hive_client):
        assert hive_client.patch("/api/tasks/nope", json={"title": "x"}).status_code == 404


class TestHiveTaskDependencies:
    """`next` hands out only what an agent may work: nothing blocked, and never a decision."""

    def _add(self, client, title, priority, **meta):
        return client.post("/api/tasks", json={"title": title, "priority": priority, "project": "p", "metadata": meta}).json()["id"]

    def _next(self, client):
        task = client.post("/api/tasks/next?project=p").json()["task"]
        return task and task["title"]

    def test_a_blocked_task_waits_for_its_blocker_even_at_a_sooner_priority(self, hive_client):
        a = self._add(hive_client, "A", 20)
        self._add(hive_client, "B", 10, blocked_by=[a])
        assert self._next(hive_client) == "A"
        assert self._next(hive_client) is None          # B is still blocked: A is in progress, not done
        hive_client.patch(f"/api/tasks/{a}", json={"status": "done"})
        assert self._next(hive_client) == "B"

    def test_a_decision_is_never_handed_out(self, hive_client):
        self._add(hive_client, "DECIDE: which estate", 1, options=[{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], recommended="a")
        self._add(hive_client, "Pick the colour", 2, kind="decide", options=[{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], recommended="a")
        self._add(hive_client, "Build it", 30)
        assert self._next(hive_client) == "Build it"
        assert self._next(hive_client) is None

    def test_a_rejected_or_deleted_blocker_blocks_nothing(self, hive_client):
        a = self._add(hive_client, "A", 20)
        gone = self._add(hive_client, "Gone", 21)
        self._add(hive_client, "B", 10, blocked_by=[a, gone])
        hive_client.patch(f"/api/tasks/{a}", json={"status": "rejected"})
        hive_client.delete(f"/api/tasks/{gone}")
        assert self._next(hive_client) == "B"

    def test_a_task_says_what_blocks_it_and_what_it_blocks(self, hive_client):
        a = self._add(hive_client, "A", 20)
        b = self._add(hive_client, "B", 10, blocked_by=[a])
        assert hive_client.get(f"/api/tasks/{b}").json()["open_blockers"] == [a]
        assert hive_client.get(f"/api/tasks/{a}").json()["blocks"] == [b]
        hive_client.patch(f"/api/tasks/{a}", json={"status": "done"})
        assert hive_client.get(f"/api/tasks/{b}").json()["open_blockers"] == []


class TestHiveTaskAttachments:
    """A card carries screenshots and documents; an agent needs only curl."""

    PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64

    def _task(self, client):
        return client.post("/api/tasks", json={"title": "T", "project": "p"}).json()["id"]

    def test_a_screenshot_is_attached_listed_and_served_back(self, hive_client):
        tid = self._task(hive_client)
        r = hive_client.post(f"/api/tasks/{tid}/attachments?name=shot.png&caption=Before&by=claude", content=self.PNG)
        assert r.status_code == 200, r.text
        att = r.json()
        assert att["is_image"] and att["size"] == len(self.PNG) and att["caption"] == "Before" and att["added_by"] == "claude"
        listed = hive_client.get(f"/api/tasks/{tid}/attachments").json()
        assert [a["id"] for a in listed["results"]] == [att["id"]]
        got = hive_client.get(f"/api/attachments/{att['id']}")
        assert got.content == self.PNG and got.headers["content-type"] == "image/png"
        assert got.headers["x-content-type-options"] == "nosniff"

    def test_a_type_a_card_may_not_carry_is_refused(self, hive_client):
        tid = self._task(hive_client)
        for name in ("run.sh", "page.html", "noextension", "x.svg"):
            assert hive_client.post(f"/api/tasks/{tid}/attachments?name={name}", content=b"x").status_code == 422

    def test_an_empty_file_and_an_unknown_task_are_refused(self, hive_client):
        tid = self._task(hive_client)
        assert hive_client.post(f"/api/tasks/{tid}/attachments?name=a.png", content=b"").status_code == 422
        assert hive_client.post("/api/tasks/nope/attachments?name=a.png", content=self.PNG).status_code == 404

    def test_a_name_is_never_a_path(self, hive_client, tmp_path):
        tid = self._task(hive_client)
        att = hive_client.post(f"/api/tasks/{tid}/attachments?name=../../etc/evil.png", content=self.PNG).json()
        assert att["name"] == "evil.png"
        assert sorted(p.name for p in (tmp_path / "attachments").iterdir()) == [att["sha256"]]

    def test_deleting_the_task_leaves_no_file_behind(self, hive_client, tmp_path):
        tid = self._task(hive_client)
        hive_client.post(f"/api/tasks/{tid}/attachments?name=a.png", content=self.PNG)
        hive_client.delete(f"/api/tasks/{tid}")
        assert list((tmp_path / "attachments").iterdir()) == []

    def test_the_same_picture_on_two_cards_is_one_file_until_both_let_go(self, hive_client, tmp_path):
        a, b = self._task(hive_client), self._task(hive_client)
        ia = hive_client.post(f"/api/tasks/{a}/attachments?name=a.png", content=self.PNG).json()["id"]
        ib = hive_client.post(f"/api/tasks/{b}/attachments?name=b.png", content=self.PNG).json()["id"]
        assert len(list((tmp_path / "attachments").iterdir())) == 1
        hive_client.delete(f"/api/attachments/{ia}")
        assert hive_client.get(f"/api/attachments/{ib}").status_code == 200
        hive_client.delete(f"/api/attachments/{ib}")
        assert list((tmp_path / "attachments").iterdir()) == []


class TestHiveTaskClaims:
    """A claim has an owner and a lease: nobody else gets the task, and a task whose agent stopped comes back."""

    def _add(self, client, title, priority=10):
        return client.post("/api/tasks", json={"title": title, "priority": priority, "project": "p"}).json()["id"]

    def test_two_agents_never_get_the_same_task(self, hive_client):
        self._add(hive_client, "A", 1); self._add(hive_client, "B", 2)
        one = hive_client.post("/api/tasks/next?project=p&agent=fable").json()["task"]
        two = hive_client.post("/api/tasks/next?project=p&agent=local-qwen").json()["task"]
        assert {one["title"], two["title"]} == {"A", "B"}
        assert one["metadata"]["claimed_by"] == "fable" and two["metadata"]["claimed_by"] == "local-qwen"
        assert hive_client.post("/api/tasks/next?project=p&agent=third").json()["task"] is None

    def test_an_expired_lease_gives_the_task_back_and_says_who_held_it(self, hive_client):
        tid = self._add(hive_client, "A")
        hive_client.post("/api/tasks/next?project=p&agent=sleepy&lease_seconds=0.05")
        time.sleep(0.15)
        again = hive_client.post("/api/tasks/next?project=p&agent=awake").json()["task"]
        assert again["id"] == tid and again["metadata"]["claimed_by"] == "awake"

    def test_a_heartbeat_extends_only_the_holders_lease(self, hive_client):
        tid = self._add(hive_client, "A")
        first = hive_client.post("/api/tasks/next?project=p&agent=fable&lease_seconds=60").json()["task"]
        beat = hive_client.post(f"/api/tasks/{tid}/heartbeat?agent=fable&lease_seconds=3600")
        assert beat.status_code == 200 and beat.json()["metadata"]["lease_expires"] > first["metadata"]["lease_expires"]
        assert hive_client.post(f"/api/tasks/{tid}/heartbeat?agent=someone-else").status_code == 409

    def test_a_release_returns_the_task_with_the_reason(self, hive_client):
        tid = self._add(hive_client, "A")
        hive_client.post("/api/tasks/next?project=p&agent=fable")
        assert hive_client.post(f"/api/tasks/{tid}/release?agent=other&reason=x").status_code == 409
        ask = {"options": [{"key": "towers", "label": "Towers"}, {"key": "ducci", "label": "Ducci"}], "recommended": "towers"}
        back = hive_client.post(f"/api/tasks/{tid}/release?agent=fable&reason=Which+estate%3F", json=ask).json()
        assert back["status"] == "todo" and back["metadata"]["released"]["reason"] == "Which estate?"
        assert back["metadata"]["blocked_by"] == [back["decision"]], "the question became a decision the card waits for"
        assert "claimed_by" not in back["metadata"]

    def test_a_task_in_progress_without_a_lease_is_left_alone(self, hive_client):
        tid = self._add(hive_client, "A")
        hive_client.patch(f"/api/tasks/{tid}", json={"status": "in-progress"})
        assert hive_client.post("/api/tasks/next?project=p&agent=fable").json()["task"] is None
        assert hive_client.get(f"/api/tasks/{tid}").json()["status"] == "in-progress"


class TestHiveTaskComments:
    """Evidence, questions and decisions go on the task's timeline; the description stays the specification."""

    def test_a_comment_is_added_and_listed_in_order(self, hive_client):
        tid = hive_client.post("/api/tasks", json={"title": "T", "description": "Do it", "project": "p"}).json()["id"]
        hive_client.post(f"/api/tasks/{tid}/comments", json={"body": "ran the tests: 61 passed", "author": "fable", "kind": "evidence"})
        bare = hive_client.post(f"/api/tasks/{tid}/comments", json={"body": "which estate?", "author": "local-qwen", "kind": "question"})
        assert bare.status_code == 422, "a question for a person brings a choice"
        asked = hive_client.post(f"/api/tasks/{tid}/comments", json={
            "body": "which estate?", "author": "local-qwen", "kind": "question",
            "options": [{"key": "t", "label": "Towers"}, {"key": "d", "label": "Ducci"}], "recommended": "t"}).json()
        got = hive_client.get(f"/api/tasks/{tid}/comments").json()["results"]
        assert [(c["author"], c["kind"]) for c in got] == [("fable", "evidence"), ("local-qwen", "note")]
        decision = hive_client.get(f"/api/tasks/{asked['decision']}").json()
        assert decision["title"] == "DECIDE: which estate?" and decision["metadata"]["asked_on"] == tid
        assert hive_client.get(f"/api/tasks/{tid}").json()["description"] == "Do it"

    def test_an_empty_comment_an_unknown_kind_and_an_unknown_task_are_refused(self, hive_client):
        tid = hive_client.post("/api/tasks", json={"title": "T", "project": "p"}).json()["id"]
        assert hive_client.post(f"/api/tasks/{tid}/comments", json={"body": "  "}).status_code == 422
        assert hive_client.post(f"/api/tasks/{tid}/comments", json={"body": "x", "kind": "rant"}).status_code == 422
        assert hive_client.post("/api/tasks/nope/comments", json={"body": "x"}).status_code == 404


class TestHiveDecisions:
    """A decision is offered as choices with a recommendation; the answer closes the card and unblocks what waited."""

    OPTIONS = [{"key": "a", "label": "Northwind Towers", "detail": "has the delivery line"}, {"key": "b", "label": "Tower Management"}]

    def _decision(self, client, **meta):
        return client.post("/api/tasks", json={"title": "DECIDE: which estate", "project": "p",
                                               "metadata": {"kind": "decide", "options": self.OPTIONS, "recommended": "a", **meta}})

    def test_picking_an_option_records_it_closes_the_card_and_unblocks(self, hive_client):
        d = self._decision(hive_client).json()["id"]
        hive_client.post("/api/tasks", json={"title": "Load the pack", "project": "p", "metadata": {"blocked_by": [d]}})
        assert hive_client.post("/api/tasks/next?project=p").json()["task"] is None
        r = hive_client.post(f"/api/tasks/{d}/decide", json={"choice": "a", "text": "as recommended"})
        assert r.status_code == 200 and r.json()["decision"]["followed_recommendation"] is True
        task = hive_client.get(f"/api/tasks/{d}").json()
        assert task["status"] == "done" and task["metadata"]["decision"]["label"] == "Northwind Towers"
        kinds = [c["kind"] for c in hive_client.get(f"/api/tasks/{d}/comments").json()["results"]]
        assert "decision" in kinds
        assert hive_client.post("/api/tasks/next?project=p").json()["task"]["title"] == "Load the pack"

    def test_something_else_needs_words_and_an_unknown_choice_is_refused(self, hive_client):
        d = self._decision(hive_client).json()["id"]
        assert hive_client.post(f"/api/tasks/{d}/decide", json={"choice": "other"}).status_code == 422
        assert hive_client.post(f"/api/tasks/{d}/decide", json={"choice": "z"}).status_code == 422
        ok = hive_client.post(f"/api/tasks/{d}/decide", json={"choice": "other", "text": "Use both for a month"})
        assert ok.json()["decision"]["choice"] == "other" and ok.json()["decision"]["followed_recommendation"] is False

    def test_a_decision_with_bad_options_is_refused_when_it_is_raised(self, hive_client):
        bad = [
            {"options": [{"key": "a", "label": "Only one"}], "recommended": "a"},
            {"options": [{"key": "a", "label": "A"}, {"key": "a", "label": "B"}], "recommended": "a"},
            {"options": self.OPTIONS, "recommended": "zzz"},
        ]
        for meta in bad:
            assert hive_client.post("/api/tasks", json={"title": "DECIDE: x", "project": "p", "metadata": meta}).status_code == 422


class TestHiveClockAndTimers:
    """The Hive's clock is the one every agent shares; a timer turns 'work for 50 minutes' into something a loop can ask."""

    def test_a_timer_counts_down_and_expires(self, hive_client):
        t = hive_client.post("/api/timers/loop-1?minutes=0.002&owner=fable&note=demo").json()
        assert t["expired"] is False and 0 < t["remaining_seconds"] <= 0.12
        assert hive_client.get("/api/clock").json()["timers"][0]["name"] == "loop-1"
        time.sleep(0.2)
        again = hive_client.get("/api/timers/loop-1").json()
        assert again["expired"] is True and again["remaining_seconds"] == 0 and again["elapsed_seconds"] >= 0.12
        assert hive_client.get("/api/clock").json()["timers"] == []

    def test_restart_stop_and_bad_input(self, hive_client):
        hive_client.post("/api/timers/loop-2?minutes=1")
        assert hive_client.post("/api/timers/loop-2?minutes=30").json()["remaining_minutes"] > 29
        assert hive_client.delete("/api/timers/loop-2").json() == {"stopped": True}
        assert hive_client.get("/api/timers/loop-2").status_code == 404
        assert hive_client.post("/api/timers/loop-3?minutes=0").status_code == 422
        assert hive_client.post("/api/timers/loop-3?minutes=999999").status_code == 422

    def test_a_claim_carries_the_shared_clock(self, hive_client):
        hive_client.post("/api/tasks", json={"title": "A", "project": "p"})
        r = hive_client.post("/api/tasks/next?project=p&agent=fable").json()
        assert r["task"]["title"] == "A" and r["now"] > 0 and r["iso"].endswith("+00:00")


class TestHiveTimelineEvents:
    """What happens to a card shows on its timeline without anyone writing it."""

    def test_a_prompt_card_is_never_handed_out(self, hive_client):
        """Its words are run by loopd from loopd's own copy; the queue must not give the card (which anyone on the network can write) to an agent."""
        hive_client.post("/api/tasks", json={"title": "PROMPT: do something", "priority": 1, "project": "p", "metadata": {"kind": "prompt"}})
        assert hive_client.post("/api/tasks/next?project=p&agent=fable").json()["task"] is None
        assert hive_client.post("/api/tasks/next?project=p&agent=fable&tier=frontier").json()["task"] is None

    def test_claim_move_and_release_are_recorded_and_a_map_is_never_handed_out(self, hive_client):
        hive_client.post("/api/tasks", json={"title": "SPRINT MAP", "priority": 1, "project": "p", "metadata": {"kind": "map"}})
        tid = hive_client.post("/api/tasks", json={"title": "A", "priority": 5, "project": "p"}).json()["id"]
        assert hive_client.post("/api/tasks/next?project=p&agent=fable").json()["task"]["id"] == tid
        hive_client.post(f"/api/tasks/{tid}/release?agent=fable&reason=Needs+the+estate+decision")
        hive_client.patch(f"/api/tasks/{tid}", json={"status": "done"})
        got = [(c["kind"], c["body"]) for c in hive_client.get(f"/api/tasks/{tid}/comments").json()["results"]]
        assert got[0] == ("event", "Claimed by **fable**.")
        assert got[1][0] == "question" and "Needs the estate decision" in got[1][1]
        assert got[2] == ("event", "Moved to **done**.")


class TestTaskSchemaAndTiers:
    """One schema for every card, a linter over it, and a recommended model tier so a weak model is never handed a design card."""

    GOOD = "**Do.** Change it.\n\n**Accept.** It works."

    def _add(self, c, title, desc=None, **meta):
        return c.post("/api/tasks", json={"title": title, "description": self.GOOD if desc is None else desc, "priority": 10,
                                          "project": "p", "metadata": {"sprint": "S1", "badge": "no-regret", "size": "S", **meta}}).json()["id"]

    def test_the_schema_is_served_as_data(self, hive_client):
        s = hive_client.get("/api/schema").json()
        assert s["model_tiers"] == ["local", "capable", "frontier"] and "no-regret" in s["badges"] and "S2" in s["sprints"]

    def test_a_card_in_good_order_has_no_problems_and_a_broken_one_says_what(self, hive_client):
        self._add(hive_client, "Fine", model_tier="local", accept_cmd="pytest -q")
        self._add(hive_client, "No accept line", desc="Just some text.")
        report = hive_client.get("/api/lint?project=p").json()
        assert report["cards"] == 2 and report["errors"] == 1
        broken = [c for c in report["problems"] if c["title"] == "No accept line"][0]
        assert any(p["field"] == "description" and p["level"] == "error" for p in broken["problems"])

    def test_a_decision_needs_options_and_a_card_with_no_tier_is_a_warning_not_an_error(self, hive_client):
        refused = hive_client.post("/api/tasks", json={"title": "DECIDE: x", "project": "p", "metadata": {"kind": "decide"}})
        assert refused.status_code == 422 and "metadata.options" in refused.json()["detail"], "the Hive refuses it outright"
        self._add(hive_client, "No tier")
        problems = {c["title"]: c["problems"] for c in hive_client.get("/api/lint?project=p").json()["problems"]}
        assert [p["level"] for p in problems["No tier"] if p["field"] == "metadata.model_tier"] == ["warning"]

    def test_next_gives_a_weak_agent_only_cards_at_or_below_its_tier(self, hive_client):
        self._add(hive_client, "Design", model_tier="frontier")
        self._add(hive_client, "Untagged")
        self._add(hive_client, "Mid", model_tier="capable")
        self._add(hive_client, "Tiny", model_tier="local", accept_cmd="pytest -q")
        assert hive_client.post("/api/tasks/next?project=p&agent=qwen&tier=local").json()["task"]["title"] == "Tiny"
        assert hive_client.post("/api/tasks/next?project=p&agent=qwen&tier=local").json()["task"] is None
        assert hive_client.post("/api/tasks/next?project=p&agent=mid&tier=capable").json()["task"]["title"] == "Mid"
        assert hive_client.post("/api/tasks/next?project=p&agent=big&tier=frontier").json()["task"]["title"] in ("Design", "Untagged")
        assert hive_client.post("/api/tasks/next?project=p&tier=giant").status_code == 422

    def test_a_card_with_a_structural_error_is_not_offered_to_anyone(self, hive_client):
        self._add(hive_client, "Unworkable", desc="no accept here", model_tier="local")
        assert hive_client.post("/api/tasks/next?project=p&agent=qwen&tier=local").json()["task"] is None


class TestSchemaRules:
    def test_accept_is_found_inline_a_map_needs_no_badge_and_do_is_optional(self):
        from total_recall import task_schema as ts
        base = {"title": "T", "status": "todo", "priority": 5}
        meta = {"project": "p", "sprint": "S1", "badge": "bug", "size": "S", "model_tier": "local", "accept_cmd": "pytest", "files": ["a.py"]}
        assert ts.lint({**base, "description": "Why. **Accept:** it passes.", "metadata": meta}) == []
        assert ts.lint({**base, "description": "## Accept\nIt passes.", "metadata": meta}) == []
        assert [p["field"] for p in ts.lint({**base, "description": "x", "metadata": {"project": "p", "kind": "map", "sprint": "S1"}})] == []
        assert ts.tier_of({"metadata": {}}) == "frontier" and ts.tier_of({"metadata": {"model_tier": "nonsense"}}) == "frontier"
        assert ts.tier_may_run("capable", {"metadata": {"model_tier": "local"}}) and not ts.tier_may_run("local", {"metadata": {"model_tier": "capable"}})
        assert any(p["level"] == "warning" for p in ts.lint({**base, "description": "**Accept.** it passes", "metadata": {**meta, "model_tier": "local", "size": "M"}}))
        bare = ts.lint({**base, "description": "**Accept.** it passes", "metadata": {k: v for k, v in meta.items() if k not in ("accept_cmd", "files")}})
        assert {p["field"] for p in bare} == {"metadata.accept_cmd", "metadata.files"}
        assert [p["level"] for p in bare if p["field"] == "metadata.accept_cmd"] == ["error"]   # never offered without a check


class TestTaggedRoute:
    def test_a_tag_with_a_slash_round_trips_from_store_to_tagged(self, hive_client):
        hive_client.post("/api/store", json={"text": "value work", "metadata": {"__tag__": "cc/value"}})
        got = hive_client.get("/api/tagged/cc/value")
        assert got.status_code == 200 and got.json()["count"] == 1


class TestMcpTiers:
    """A read-only token can search over MCP and can no longer remember or delete; the dashboard mounted on the Hive needs a token too."""

    @pytest.fixture()
    def tiered(self, tmp_path, monkeypatch):
        from fastapi.testclient import TestClient

        from total_recall.hive_server import make_hive_app
        monkeypatch.setenv("HIVE_SECRET", "writer")
        monkeypatch.setenv("HIVE_READ_TOKEN", "reader")
        with TestClient(make_hive_app(str(tmp_path / "m.db"))) as client:
            yield client

    def _call(self, client, token, name, arguments):
        """Call one MCP tool inside a registered session. (A TestClient reports the SSE stream as disconnected at once, so the session is registered directly.)"""
        client.app.state.mcp_sessions["s1"] = asyncio.Queue()
        return client.post("/mcp/messages?session_id=s1", headers={"Authorization": f"Bearer {token}"},
                           json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})

    def test_a_read_token_cannot_remember_or_delete_over_mcp(self, tiered):
        for name, args in (("remember", {"text": "x"}), ("delete", {"memory_id": "abc"}), ("a_tool_nobody_listed", {})):
            r = self._call(tiered, "reader", name, args)
            assert r.status_code == 403, (name, r.status_code)
            assert "insufficient" in r.json()["detail"]

    def test_a_read_token_can_still_search_and_a_write_token_can_remember(self, tiered):
        assert self._call(tiered, "reader", "stats", {}).status_code == 200
        assert self._call(tiered, "reader", "search", {"query": "x"}).status_code == 200
        assert self._call(tiered, "writer", "remember", {"text": "kept"}).status_code == 200

    def test_the_dashboard_on_the_hive_needs_the_write_token_when_the_hive_has_tokens(self, tiered):
        assert tiered.get("/tasks").status_code == 401
        assert tiered.get("/tasks", headers={"Authorization": "Bearer reader"}).status_code == 401
        assert tiered.get("/tasks", headers={"Authorization": "Bearer writer"}).status_code == 200
        assert tiered.get("/health").status_code == 200


class TestLoopReport:
    """One card tells the story of a timed loop, from what the Hive recorded, and every line has an id."""

    def _card(self, c, title, **meta):
        return c.post("/api/tasks", json={"title": title, "description": "**Accept.** it passes", "project": "p", "priority": 5, "metadata": meta}).json()["id"]

    def test_the_report_lists_done_given_back_decisions_and_discoveries(self, hive_client):
        hive_client.post("/api/timers/loop?minutes=30&owner=fable")
        a, b = self._card(hive_client, "Finish me"), self._card(hive_client, "Too hard")
        hive_client.post("/api/tasks/next?project=p&agent=fable")           # claims the first one (a)
        hive_client.post(f"/api/tasks/{a}/comments", json={"body": "ran the tests: 61 passed", "author": "fable", "kind": "evidence"})
        hive_client.patch(f"/api/tasks/{a}", json={"status": "done"})
        hive_client.post("/api/tasks/next?project=p&agent=fable")           # claims b
        hive_client.post(f"/api/tasks/{b}/release?agent=fable&reason=needs+a+stronger+model")
        d = hive_client.post("/api/tasks", json={"title": "DECIDE: which?", "project": "p", "metadata": {"kind": "decide", "options": [{"key": "x", "label": "X"}, {"key": "y", "label": "Y"}], "recommended": "x"}}).json()["id"]
        hive_client.post(f"/api/tasks/{d}/decide", json={"choice": "y", "text": "because"})
        self._card(hive_client, "Found along the way")
        r = hive_client.get("/api/timers/loop/report?project=p").json()
        assert [x["title"] for x in r["done"]] == ["Finish me"] and "61 passed" in r["done"][0]["evidence"]
        assert [x["title"] for x in r["released"]] == ["Too hard"] and "stronger model" in r["released"][0]["reason"]
        assert [x["title"] for x in r["decisions_raised"]] == ["DECIDE: which?"] and r["decisions_answered"][0]["choice"] == "Y"
        assert "Found along the way" in [x["title"] for x in r["discovered"]] and r["timer"]["owner"] == "fable"

    def test_the_report_is_markdown_and_can_be_written_to_a_card_as_a_handover(self, hive_client):
        hive_client.post("/api/timers/loop?minutes=30")
        a = self._card(hive_client, "Only card")
        hive_client.patch(f"/api/tasks/{a}", json={"status": "done"})
        md = hive_client.get("/api/timers/loop/report?fmt=markdown").json()["markdown"]
        assert "## Loop report: loop" in md and "**Done (1)**" in md and "Only card" in md and "**Given back (0)**\n_none_" in md
        m = self._card(hive_client, "SPRINT MAP", kind="map")
        assert hive_client.post(f"/api/timers/loop/report?card={m}&author=fable").status_code == 200
        notes = hive_client.get(f"/api/tasks/{m}/comments").json()["results"]
        assert notes[-1]["kind"] == "handover" and "Only card" in notes[-1]["body"]
        assert hive_client.get("/api/timers/nope/report").status_code == 404
        assert hive_client.post("/api/timers/loop/report?card=missing").status_code == 404


class TestReorder:
    """Dragging a card above another gives the order exactly, and the cards around the group do not move."""

    def _ids(self, c, *prios):
        return [c.post("/api/tasks", json={"title": f"C{p}", "project": "p", "priority": p}).json()["id"] for p in prios]

    def _order(self, c):
        return [t["title"] for t in c.get("/api/tasks?project=p").json()["results"]]

    def test_the_cards_swap_priorities_in_the_new_order_and_nothing_else_moves(self, hive_client):
        a, b, c, d = self._ids(hive_client, 10, 20, 30, 99)
        r = hive_client.post("/api/tasks/reorder", json={"ids": [c, a, b]}).json()
        assert sorted(x["priority"] for x in r["changed"]) == [10, 20, 30]  # all three moved: c to the front, a and b one place back
        assert self._order(hive_client) == ["C30", "C10", "C20", "C99"]
        got = {t["title"]: t["priority"] for t in hive_client.get("/api/tasks?project=p").json()["results"]}
        assert got["C30"] == 10 and got["C10"] == 20 and got["C20"] == 30 and got["C99"] == 99

    def test_equal_priorities_are_made_distinct_so_the_order_is_exact(self, hive_client):
        a, b, c = self._ids(hive_client, 5, 5, 5)
        hive_client.post("/api/tasks/reorder", json={"ids": [c, b, a]})
        assert [t["id"] for t in hive_client.get("/api/tasks?project=p").json()["results"]] == [c, b, a]

    def test_unknown_ids_and_an_empty_list_change_nothing(self, hive_client):
        a, = self._ids(hive_client, 7)
        assert hive_client.post("/api/tasks/reorder", json={"ids": ["nope", a]}).json() == {"changed": []}
        assert hive_client.post("/api/tasks/reorder", json={"ids": []}).json() == {"changed": []}


class TestLoopReportAttribution:
    def test_done_is_credited_to_whoever_held_the_card_and_old_in_progress_cards_are_not_this_loops(self, hive_client):
        old = hive_client.post("/api/tasks", json={"title": "Left long ago", "project": "p"}).json()["id"]
        hive_client.patch(f"/api/tasks/{old}", json={"status": "in-progress"})
        time.sleep(0.05)
        hive_client.post("/api/timers/loop?minutes=30")
        mine = hive_client.post("/api/tasks", json={"title": "Mine", "project": "p", "priority": 1}).json()["id"]
        hive_client.post("/api/tasks/next?project=p&agent=qwen-local")
        hive_client.patch(f"/api/tasks/{mine}", json={"status": "done"})
        r = hive_client.get("/api/timers/loop/report").json()
        assert [(x["title"], x["by"]) for x in r["done"]] == [("Mine", "qwen-local")]
        assert [x["title"] for x in r["held"]] == []
