"""
total_recall/hive_client.py — Thin Client for Hive Mind
=========================================================
Lightweight HTTP client that a developer's machine uses to forward file
changes to the central Hive Mind server instead of writing to a local
SQLite database.

How it fits in
--------------
  Standard mode:
    file change → live_sync → MemoryStore → local SQLite

  Hive mode (this file):
    file change → live_sync → HiveClient → POST /api/sync → Hive Server

The HiveClient is a drop-in replacement for MemoryStore in the context of
live_sync:  it exposes the same ``store()`` and ``delete_by_source()``
interface so LiveSyncDaemon needs zero changes.

Resilience
----------
  * If the hive server is unreachable, writes fall back to a local SQLite
    database (``~/.total_recall_hive_fallback.db``) and are replayed when
    the connection is restored.
  * Retries use exponential backoff: 1 s → 2 s → 4 s → 8 s (max 3 retries).
  * A background thread drains the fallback queue when connectivity resumes.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

log = logging.getLogger("total_recall.hive_client")

_DEFAULT_FALLBACK_DB = str(Path.home() / ".total_recall_hive_fallback.db")
_MAX_RETRIES         = 3
_RETRY_BASE_S        = 1.0
_DRAIN_INTERVAL_S    = 30   # how often the drain thread checks the fallback queue


def _require_httpx():
    try:
        import httpx
        return httpx
    except ImportError:
        raise ImportError(
            "httpx is required for the Hive Mind thin client.\n"
            "  pip install httpx"
        )


class HiveClient:
    """
    Drop-in MemoryStore replacement that forwards writes to a Hive Mind server.

    Parameters
    ----------
    hive_url
        Base URL of the Hive Mind server, e.g. ``http://hive.corp.local:8000``.
    token
        Bearer authentication token (maps to HIVE_SECRET on the server).
        Can also be set via the ``HIVE_TOKEN`` environment variable.
    client_id
        A short label identifying this developer machine in the server logs.
        Defaults to ``$USER@$HOSTNAME``.
    fallback_db
        Path to a local SQLite file used as a write-ahead buffer when the
        server is unreachable.  Buffered entries are replayed automatically.
    timeout_s
        HTTP request timeout in seconds.
    """

    def __init__(
        self,
        hive_url:    str,
        token:       str  = "",
        client_id:   str  = "",
        fallback_db: str  = _DEFAULT_FALLBACK_DB,
        timeout_s:   float = 10.0,
    ) -> None:
        httpx = _require_httpx()

        self._url       = hive_url.rstrip("/")
        self._token     = token or os.environ.get("HIVE_TOKEN", "")
        self._client_id = client_id or _default_client_id()
        self._timeout   = timeout_s

        # Build auth headers once
        self._headers: dict[str, str] = {}
        if self._token:
            self._headers["Authorization"] = f"Bearer {self._token}"
        if os.environ.get("TR_AGENT"):
            self._headers["X-TR-Agent"] = os.environ["TR_AGENT"]   # the ledger names who made a change

        # Persistent fallback SQLite for offline buffering
        self._fallback_path = str(Path(fallback_db).expanduser())
        self._fb_conn       = sqlite3.connect(self._fallback_path, check_same_thread=False)
        self._fb_lock       = threading.Lock()
        self._init_fallback_db()

        # httpx synchronous client
        self._http = httpx.Client(
            base_url=self._url,
            headers=self._headers,
            timeout=self._timeout,
        )

        # Background thread that drains the fallback queue
        self._drain_stop  = threading.Event()
        self._drain_thread = threading.Thread(
            target=self._drain_loop, daemon=True, name="hive_client_drain",
        )
        self._drain_thread.start()

        # Connection state
        self._online: bool = self._ping()

    # ── Public interface (matches MemoryStore surface used by live_sync) ───────

    def store(
        self,
        text:      str,
        metadata:  dict[str, Any] | None = None,
        tier:      str                      = "semantic",
        **_,
    ) -> str:
        """
        Forward a memory write to the hive.  If the server is unreachable,
        buffer locally and replay on next successful connection.
        """
        payload = {
            "text":      text,
            "tier":      tier,
            "metadata":  metadata or {},
        }
        return self._post_with_retry("/api/store", payload) or str(uuid.uuid4())

    def delete_by_source(self, source_path: str) -> int:
        """
        Ask the hive to remove all chunks belonging to *source_path*.
        Translates to a DELETE /api/memories call via a search.
        """
        # We send a sync with content=None which the server interprets as deletion
        payload = {
            "path":      source_path,
            "content":   None,
            "client_id": self._client_id,
        }
        result = self._post_with_retry("/api/sync", payload)
        if isinstance(result, dict):
            return result.get("chunks_removed", 0)
        return 0

    def sync_file(
        self,
        path:     str,
        content:  str | None,
        strategy: str = "functions",
        tier:     str = "semantic",
    ) -> dict[str, Any]:
        """
        Send a complete file payload to the hive for chunking and indexing.
        This is the preferred method — more efficient than individual ``store()``
        calls because the server can delete stale chunks in a single statement.
        """
        payload = {
            "path":      path,
            "content":   content,
            "strategy":  strategy,
            "tier":      tier,
            "client_id": self._client_id,
        }
        result = self._post_with_retry("/api/sync", payload)
        return result if isinstance(result, dict) else {}

    def search(self, query: str, k: int = 10, tier: str | None = None,
               hybrid: bool = True, **kwargs) -> list[dict[str, Any]]:
        """Query the hive for relevant memories."""
        params: dict[str, Any] = {"q": query, "k": k, "hybrid": hybrid}
        if tier is not None:
            params["tier"] = tier
        try:
            resp = self._http.get("/api/search", params=params)
            resp.raise_for_status()
            return resp.json().get("results", [])
        except Exception as exc:
            log.warning("hive search failed: %s", exc)
            return []

    def stats(self) -> dict[str, Any]:
        """Fetch memory statistics from the hive."""
        try:
            resp = self._http.get("/api/stats")
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            log.warning("hive stats failed: %s", exc)
            return {}

    def get_context(self, task: str, max_chars: int = 2000) -> str:
        """Return a formatted context string ready for prompt injection."""
        try:
            resp = self._http.get("/api/context", params={"task": task, "max_chars": max_chars})
            resp.raise_for_status()
            return resp.json().get("context", "")
        except Exception as exc:
            log.warning("hive get_context failed: %s", exc)
            return ""

    def recent(self, k: int = 20, tier: str | None = None) -> list[dict[str, Any]]:
        """List the k most recently stored memories."""
        params: dict[str, Any] = {"k": k}
        if tier is not None:
            params["tier"] = tier
        try:
            resp = self._http.get("/api/recent", params=params)
            resp.raise_for_status()
            return resp.json().get("results", [])
        except Exception as exc:
            log.warning("hive recent failed: %s", exc)
            return []

    def update(self, memory_id: str, new_text: str) -> str | None:
        """Replace the text of an existing memory.  Returns the new memory ID."""
        result = self._post_with_retry(f"/api/memories/{memory_id}", {"text": new_text},
                                       method="PATCH")
        if isinstance(result, dict):
            return result.get("new_id")
        return None

    def promote(self, memory_id: str, to_tier: str) -> bool:
        """Move a memory to a different tier."""
        result = self._post_with_retry(f"/api/memories/{memory_id}/promote",
                                       {"to_tier": to_tier})
        return isinstance(result, dict) and "to_tier" in result

    def bulk_store(
        self,
        items: list[dict[str, Any]],
    ) -> list[str]:
        """
        Store multiple memories in one request.

        Each item must have a ``text`` key; optionally ``tier`` and ``metadata``.
        """
        result = self._post_with_retry("/api/bulk-store", items)
        if isinstance(result, dict):
            return result.get("ids", [])
        return []

    def is_online(self) -> bool:
        return self._online

    def close(self) -> None:
        self._drain_stop.set()
        self._http.close()
        self._fb_conn.close()

    # ── Internal ───────────────────────────────────────────────────────────────

    def _ping(self) -> bool:
        try:
            resp = self._http.get("/health", timeout=min(self._timeout, 3.0))
            return resp.status_code == 200
        except Exception:
            return False

    def _post_with_retry(
        self, endpoint: str, payload: Any, method: str = "POST"
    ) -> Any:
        """POST (or PATCH/PUT) with exponential backoff.  Falls back to local buffer on failure."""
        # Scale retry delays to the configured timeout (fast in tests, normal in prod)
        base_delay = min(_RETRY_BASE_S, self._timeout)
        delay      = base_delay
        for attempt in range(_MAX_RETRIES):
            try:
                if method == "PATCH":
                    resp = self._http.patch(endpoint, json=payload)
                else:
                    resp = self._http.post(endpoint, json=payload)
                resp.raise_for_status()
                if not self._online:
                    self._online = True
                    log.info("Hive connection restored")
                return resp.json()
            except Exception as exc:
                log.warning(
                    "hive %s %s attempt %d/%d failed: %s",
                    method, endpoint, attempt + 1, _MAX_RETRIES, exc,
                )
                if attempt < _MAX_RETRIES - 1:
                    time.sleep(delay)
                    delay = min(delay * 2, 30.0)

        # All retries failed — buffer locally (only for POST writes, not PATCH)
        self._online = False
        if method == "POST":
            self._buffer_locally(endpoint, payload)
        return None

    def _buffer_locally(self, endpoint: str, payload: dict) -> None:
        """Write a failed request to the local fallback SQLite for later replay."""
        with self._fb_lock:
            self._fb_conn.execute(
                "INSERT INTO pending (id, endpoint, payload_json, created_at) VALUES (?,?,?,?)",
                (str(uuid.uuid4()), endpoint, json.dumps(payload), time.time()),
            )
            self._fb_conn.commit()
        log.debug("Buffered %s locally (server offline)", endpoint)

    def _drain_loop(self) -> None:
        """Background thread: replay buffered requests when server is reachable."""
        while not self._drain_stop.is_set():
            self._drain_stop.wait(timeout=_DRAIN_INTERVAL_S)
            if self._drain_stop.is_set():
                break
            if not self._ping():
                continue
            self._drain_pending()

    def _drain_pending(self) -> None:
        with self._fb_lock:
            rows = self._fb_conn.execute(
                "SELECT id, endpoint, payload_json FROM pending ORDER BY created_at LIMIT 50"
            ).fetchall()

        if not rows:
            return

        replayed = 0
        failed   = []
        for row_id, endpoint, payload_json in rows:
            try:
                resp = self._http.post(endpoint, json=json.loads(payload_json))
                resp.raise_for_status()
                replayed += 1
                with self._fb_lock:
                    self._fb_conn.execute("DELETE FROM pending WHERE id=?", (row_id,))
                    self._fb_conn.commit()
            except Exception as exc:
                log.warning("Drain replay failed for %s: %s", endpoint, exc)
                failed.append(row_id)
                break  # stop on first failure to preserve ordering

        if replayed:
            log.info("Replayed %d buffered hive writes", replayed)

    def _init_fallback_db(self) -> None:
        self._fb_conn.execute("""
            CREATE TABLE IF NOT EXISTS pending (
                id           TEXT PRIMARY KEY,
                endpoint     TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at   REAL NOT NULL
            )
        """)
        self._fb_conn.commit()


def _default_client_id() -> str:
    import socket
    user = os.environ.get("USER", os.environ.get("USERNAME", "unknown"))
    host = socket.gethostname().split(".")[0]
    return f"{user}@{host}"
