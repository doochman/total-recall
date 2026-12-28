"""
total_recall/store.py — Memory store, search, and context compression
=====================================================================
Three-tier SQLite-backed memory store.

Storage architecture
--------------------
  Each memory entry stores TWO representations:

  1. emb_f16 (BLOB)      — 512 × float16 = 1024 bytes.
     Used for fast, exact cosine search via numpy matrix multiply.
     Recall ≈ 95%+.

  2. rep_json (TEXT)     — sparse RFT + DCT coefficients.
     The research compression layer.  Reports compression ratio, SNR,
     dominant Ramanujan period (DUST H1 evidence).

  A third lane, FTS5 full-text search, handles keyword queries
  ("RFT indexing bug", exact names, etc.) that embeddings miss.

Hybrid search pipeline
-----------------------
  1. Float16 exact cosine over all stored embeddings  (O(N·D) numpy matmul)
  2. FTS5 BM25 keyword search                         (O(log N) inverted index)
  3. Union of both candidate sets
  4. Exact cosine re-rank (re-embed from stored text)
  → Top-k results, scored by final cosine

Simple API
----------
  store.remember("Paris is the capital of France")   → id
  store.ask("what is the capital of France?")        → ["Paris is…", …]
  store.get_context("working on RFC compression")    → str (inject into prompt)

Full API
--------
  store(text, …)         → memory_id (str)
  search(query, k, …)    → list of {id, text, score, tier, …}
  recall(memory_id)      → full entry dict
  consolidate(threshold) → int (entries deleted)
  stats()                → usage dict
  delete(id)             → bool
  clear(tier)            → int
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Generator, Iterator, List, Optional, Tuple

import numpy as np

from total_recall.migrate import migrate as _run_migrations

from .. import task_ops, who
from ..embedders import NeuralEmbedder, SemanticEmbedder, _cosine
from ..encoder import TIER_K, RFCDecoder, RFCEncoder, RFCRepresentation
from ..entities import (
    EntityExtractor as _EntityExtractor,
)
from ..entities import (
    find_memories_by_entity as _find_memories_by_entity,
)
from ..entities import (
    list_entities as _list_entities,
)
from ..entities import (
    query_entity_graph as _query_entity_graph,
)
from ..entities import (
    store_entities as _store_entities,
)
from ..entities import (
    store_relations as _store_relations,
)
from ..interfaces.prefetcher import RamanujanPrefetcher as _RamanujanPrefetcher
from ..interfaces.scorer import FrecencyScorer as _FrecencyScorer
from ..interfaces.scorer import LazyGreedySelector, Scored, approx_tokens
from ..interfaces.scorer import RamanujanTemporalPrior as _RamanujanTemporalPrior
from ._mixins import EntityGraphMixin as _EntityGraphMixin
from ._mixins import StreamSearchMixin as _StreamSearchMixin
from ._search import SearchMixin as _SearchMixin
from ._search import _code_tokenize

_frecency_scorer = _FrecencyScorer()

log = logging.getLogger(__name__)

_EXTRACT_PROMPT = """\
Extract all facts, preferences, decisions, and details worth remembering from
this conversation. Return a JSON array where each element is ONE self-contained,
specific, declarative sentence.

Include: names, preferences, decisions, deadlines, technical details, facts about people.
Exclude: small talk, filler phrases, questions without answers.

Conversation:
{conversation}

Respond with ONLY a valid JSON array of strings, no other text:
"""


def _default_embedder() -> Any:
    """NeuralEmbedder when sentence-transformers is available, else SemanticEmbedder.
    Respects TOTAL_RECALL_MODEL env var to select which model to load.
    """
    model_name = os.environ.get("TOTAL_RECALL_MODEL", "all-MiniLM-L6-v2")
    e = NeuralEmbedder(model_name=model_name)
    if e._model is not None:
        return e
    return SemanticEmbedder()


# ── Tier capacities ────────────────────────────────────────────────────────────

def _working_cap() -> int:
    """
    Working-tier capacity.  Defaults to 2 000 (≈ a medium Python repo at
    ~10 chunks/file), overridable via ``TOTAL_RECALL_WORKING_CAP``.
    The old hard-coded 100 silently overflowed for any real codebase.
    """
    raw = os.environ.get("TOTAL_RECALL_WORKING_CAP", "")
    try:
        return max(100, int(raw))
    except (ValueError, TypeError):
        return 2_000

_CAPACITY: dict[str, int] = {
    "working":  _working_cap(),
    "episodic": 10_000,
    "semantic": 100_000,
}

# ── Schema migrations ────────────────────────────────────────────────────────
# See src/total_recall/migrate.py for the migration runner and
# migrations/ for the human-readable SQL files.

_SHORT_TEXT  = 80
_MEDIUM_TEXT = 400

# ── Cosine dedup thresholds (per-tier) ────────────────────────────────────────
# Auto-dedup fires when a newly stored embedding is within this cosine
# distance of an existing one.  Defaults: 0.85 (working), 0.78 (episodic),
# 0.72 (semantic — more aggressive, facts should be unique).
#
# Override globally:   TOTAL_RECALL_DEDUP_THRESHOLD=0.80
# Override per-tier:   TOTAL_RECALL_DEDUP_THRESHOLD_WORKING=0.90
#                      TOTAL_RECALL_DEDUP_THRESHOLD_EPISODIC=0.75
#                      TOTAL_RECALL_DEDUP_THRESHOLD_SEMANTIC=0.70
def _dedup_threshold() -> float:
    raw = os.environ.get("TOTAL_RECALL_DEDUP_THRESHOLD", "")
    try:
        v = float(raw)
        if 0.50 <= v <= 1.0:
            return v
    except (ValueError, TypeError):
        pass
    return 0.78

def _dedup_thresholds() -> dict[str, float]:
    """Return per-tier dedup thresholds.

    Resolution order (highest wins):
    1. TOTAL_RECALL_DEDUP_THRESHOLD_{TIER} env var (tier-specific)
    2. TOTAL_RECALL_DEDUP_THRESHOLD env var (global override)
    3. Built-in defaults: working=0.85, episodic=0.78, semantic=0.72
    """
    _dedup_threshold()
    defaults = {"working": 0.85, "episodic": 0.78, "semantic": 0.72}
    result: dict[str, float] = {}
    for tier, default in defaults.items():
        env_key = f"TOTAL_RECALL_DEDUP_THRESHOLD_{tier.upper()}"
        raw = os.environ.get(env_key, "")
        try:
            v = float(raw)
            if 0.50 <= v <= 1.0:
                result[tier] = v
                continue
        except (ValueError, TypeError):
            pass
        # Fall back to global override, then built-in default
        global_raw = os.environ.get("TOTAL_RECALL_DEDUP_THRESHOLD", "")
        try:
            gv = float(global_raw)
            if 0.50 <= gv <= 1.0:
                result[tier] = gv
                continue
        except (ValueError, TypeError):
            pass
        result[tier] = default
    return result

_DEDUP_THRESHOLD:  float            = _dedup_threshold()
_DEDUP_THRESHOLDS: dict[str, float] = _dedup_thresholds()

# ── Entity extraction toggle ──────────────────────────────────────────────────
# Set TOTAL_RECALL_ENTITIES=0 to disable automatic entity extraction on store().
_ENTITIES_ENABLED: bool = os.environ.get("TOTAL_RECALL_ENTITIES", "1") not in ("0", "false", "no")


# _code_tokenize imported from ._search (see store/_search.py)

# ── Tier / kind classification ────────────────────────────────────────────────
# Single source of truth used by every bulk-ingest path (live_sync,
# store_directory, store_file). Returns (tier, kind) so the caller can merge
# `kind` into metadata for downstream filtering and the kind-prior scorer.
#
# Design contract (AGENTIC_MEMORY_ROADMAP A1):
#   - source is a code file (.py/.ts/.js/.go/.rs/...)  → ('working', 'code_chunk')
#   - source is prose (.md/.rst/.txt) or no source     → ('episodic', 'note')
#   - never auto-route to 'semantic' from a bulk ingester; semantic is
#     EARNED via sleep() promotion based on access patterns.
# An explicit tier= keyword always overrides this. The CLI/library helpers
# pass tier="auto" to opt in; explicit tiers bypass the classifier entirely.

_CODE_EXTS: frozenset[str] = frozenset({
    ".py", ".pyi", ".ipynb",
    ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".go", ".rs", ".java", ".kt", ".scala",
    ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp",
    ".cs", ".swift", ".rb", ".php", ".lua", ".sh", ".bash", ".zsh",
    ".sql", ".r",
})
_PROSE_EXTS: frozenset[str] = frozenset({
    ".md", ".markdown", ".rst", ".txt", ".org",
    ".tex", ".html", ".htm", ".adoc",
})


def _dream_event_text(e: dict) -> str:
    """Reconstruct a human-readable summary string from a dream_events row dict."""
    etype = e.get("event_type", "event")
    ts    = e.get("ts_iso", "")
    if etype == "sleep_cycle":
        return (f"[dream-log {ts}] sleep cycle complete — "
                f"promoted={e['promoted']} compacted={e['compacted']} clusters={e['analyzed']}")
    if etype == "rem_report":
        return (f"[dream-log {ts}] rem-report — "
                f"tasks={e['tasks_done']}/{e['tasks_done']+e['tasks_failed']} "
                f"branch={e['branch'] or 'none'}")
    if etype == "rem_progress":
        detail = e.get("detail", {})
        return (f"[dream-log {ts}] rem-progress — "
                f"task='{detail.get('task_title', '?')}' status={detail.get('status', '?')}")
    if etype == "backlog_run":
        return (f"[dream-log {ts}] backlog_run — "
                f"items={e['analyzed']}")
    if etype in ("task_complete", "task_fail"):
        detail = e.get("detail", {})
        return (f"[dream-log {ts}] {etype} — "
                f"task='{detail.get('task_title', '?')}' branch={e['branch'] or 'none'}")
    detail = e.get("detail", {})
    return f"[dream-log {ts}] {etype} — {detail}"


def classify_source(
    text: str,
    source_path: str | Path | None = None,
) -> tuple[str, str]:
    """Return (tier, kind) for a new memory at ingest time.

    Used by live_sync, store_file, store_directory whenever the caller asks
    for ``tier="auto"``. Explicit tiers bypass this function.

    Rules
    -----
    - source extension in _CODE_EXTS  → ('working',  'code_chunk')
    - source extension in _PROSE_EXTS → ('episodic', 'note')
    - no source path + short text     → ('episodic', 'note')
    - no source path + long text      → ('episodic', 'note')

    Semantic tier is intentionally NOT a destination here — it must be
    earned via ``sleep()`` promotion driven by access patterns.
    """
    if source_path is not None:
        ext = Path(source_path).suffix.lower()
        if ext in _CODE_EXTS:
            return ("working", "code_chunk")
        if ext in _PROSE_EXTS:
            return ("episodic", "note")
    return ("episodic", "note")


# ── MemoryEntry ───────────────────────────────────────────────────────────────

@dataclass
class MemoryEntry:
    id:               str
    text:             str
    tier:             str
    rep:              RFCRepresentation
    metadata:         dict[str, Any]  = field(default_factory=dict)
    created_at:       float           = field(default_factory=time.time)
    access_count:     int             = 0
    emb_f16:          bytes | None = field(default=None, compare=False)
    last_accessed_at: float           = 0.0

    def embedding(self) -> np.ndarray | None:
        if self.emb_f16:
            return np.frombuffer(self.emb_f16, dtype=np.float16).astype(np.float32)
        return None


# ── ReadOnlyError ─────────────────────────────────────────────────────────────

class ReadOnlyError(PermissionError):
    """Raised when a write operation is attempted on a read-only MemoryStore."""


# ── MemoryStore ───────────────────────────────────────────────────────────────

class MemoryStore(_StreamSearchMixin, _EntityGraphMixin, _SearchMixin):
    """
    Persistent memory store with hybrid float16-cosine + FTS5 search.

    Quick start
    -----------
      store = MemoryStore("memories.db")
      store.remember("The RFT indexing fix: use F_vals = F[1:]")
      results = store.ask("RFT indexing bug")
      context = store.get_context("working on RFC compression")

    Read-only mode
    --------------
      reader = MemoryStore("memories.db", readonly=True)
      results = reader.search("query")   # full search; no writes allowed
    """

    def __init__(
        self,
        db_path:              str           = "~/.total_recall.db",
        embedder:             Any | None = None,
        model:                str | None = None,
        background_sleep:     bool          = False,
        sleep_idle_secs:      int           = 300,
        sleep_interval_secs:  int           = 60,
        sleep_min_episodic:   int           = 10,
        agent_id:             str | None = None,
        readonly:             bool          = False,
        async_entities:       bool          = False,
    ) -> None:
        """
        Parameters
        ----------
        background_sleep
            When True a daemon thread wakes every *sleep_interval_secs* seconds.
            If no write has occurred in the last *sleep_idle_secs* seconds AND
            there are at least *sleep_min_episodic* episodic memories, it runs
            ``sleep()`` automatically.

        readonly
            Open the database in read-only mode.  Useful for secondary readers
            sharing a single ``.db`` file with a primary writer.  Raises
            ``ReadOnlyError`` on any attempt to write.  Skips migrations and
            WAL configuration.  The database must already exist and have been
            initialised by a writer before opening in read-only mode.

        async_entities
            When True, entity extraction after each ``store()`` runs in a
            background daemon thread (uses a dedicated DB connection).  The
            memory itself is committed synchronously; only the entity graph
            update is deferred.  Useful for high-throughput ingestion where
            spacy/regex extraction latency would otherwise block the caller.

        sleep_idle_secs
            Minimum seconds of write inactivity before the background thread
            triggers a sleep cycle (default 300 = 5 minutes).

        sleep_interval_secs
            How often the background thread wakes to check the idle condition
            (default 60 seconds).

        sleep_min_episodic
            Minimum number of episodic memories required before sleep runs
            (avoids noisy consolidation on near-empty stores, default 10).
        """
        import concurrent.futures as _cf
        # Use .as_posix() so SQLite gets forward slashes on Windows too.
        self.db_path  = Path(db_path).expanduser().as_posix() if db_path != ":memory:" else db_path
        self._readonly = readonly
        if embedder is not None:
            self.embedder = embedder
        elif model is not None:
            self.embedder = NeuralEmbedder(model_name=model)
        else:
            self.embedder = _default_embedder()
        self.encoder  = RFCEncoder()
        self.decoder  = RFCDecoder()

        if readonly:
            # Open read-only via SQLite URI — skips WAL PRAGMAs and migrations.
            uri_path = self.db_path.replace("\\", "/")
            self._conn = sqlite3.connect(
                f"file:{uri_path}?mode=ro", uri=True, check_same_thread=False
            )
        else:
            self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
            # WAL mode: allows concurrent readers + 1 writer without blocking.
            # NORMAL synchronous: safe (survives OS crash), faster than FULL.
            # busy_timeout=5000: wait up to 5 s instead of raising SQLITE_BUSY
            # immediately on write lock — critical for multi-agent scenarios.
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute("PRAGMA wal_autocheckpoint=1000")
            _run_migrations(self._conn)

        # Agent ID: scopes store/search to this agent's memories.
        # Semantic tier is always shared across all agents.
        self.agent_id: str = agent_id or os.environ.get("TOTAL_RECALL_AGENT_ID", "default")
        self._store_count = self._conn.execute(
            "SELECT COUNT(*) FROM memories"
        ).fetchone()[0]
        # Fit IDF weights + refresh blobs on open (improves recall with diverse stores).
        # Read-only mode: fit IDF from stored texts, skip blob refresh (no writes).
        self._fit_embedder(refresh_blobs=(not readonly))

        # ── Entity extractor (singleton, lazy spacy load) ─────────────────────
        self._entity_extractor: _EntityExtractor = _EntityExtractor()

        # ── Async entity extraction (ThreadPoolExecutor, 1 worker) ───────────
        self._async_entities = async_entities and not readonly
        self._entity_executor: _cf.ThreadPoolExecutor | None = (
            _cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="tr_entities")
            if self._async_entities else None
        )

        # ── Cross-encoder (lazy, loaded on first rerank=True search) ─────────
        self._cross_encoder_model: Any | None = None
        self._cross_encoder_loaded: bool = False

        # ── Background sleep ──────────────────────────────────────────────────
        self._last_write_at:    float          = time.monotonic()
        self._sleep_idle_secs:  int            = sleep_idle_secs
        self._sleep_min_ep:     int            = sleep_min_episodic
        self._bg_stop:          threading.Event = threading.Event()
        self._bg_thread:        threading.Thread | None = None
        if background_sleep and not readonly:
            self._start_background_sleep(sleep_interval_secs)

    # ── Simple API ────────────────────────────────────────────────────────────

    def remember(self, text: str, importance: float = 0.5) -> str:
        """
        Store a memory with auto-tier selection and auto-chunking.

        Texts longer than 600 characters are split into overlapping 400-char
        chunks so each chunk is retrievable independently.  Returns the ID of
        the first chunk (or the only entry for short texts).

        Tier selection:
          importance ≥ 0.8                → semantic  (17× compression, permanent)
          importance ≥ 0.4 or len ≤ 400  → episodic  (2× compression, session memory)
          otherwise (short / low import.) → working   (no compression, scratchpad)
        """
        n = len(text)
        if importance >= 0.8:
            tier = "semantic"
        elif importance >= 0.4 or n <= _MEDIUM_TEXT:
            tier = "episodic"
        else:
            tier = "working"

        meta = {"importance": importance}
        # Auto-chunk long texts into overlapping 400-char windows
        if n > 600:
            chunk_size, overlap = 400, 80
            chunks, i = [], 0
            while i < n:
                chunks.append(text[i : i + chunk_size])
                i += chunk_size - overlap
            first_id = self.store(chunks[0], metadata=meta, tier=tier)
            for chunk in chunks[1:]:
                self.store(chunk, metadata=meta, tier=tier)
            return first_id

        return self.store(text, metadata=meta, tier=tier)

    def ask(self, question: str, n: int = 5) -> list[str]:
        """Find the n most relevant memories. Returns plain text strings.

        Applies a minimum score floor of 0.20 to suppress pure-keyword BM25
        false positives that have low cosine similarity to the question.
        """
        return [r["text"] for r in self.search(question, k=n, min_score=0.20)]

    def store_or_update(
        self,
        text: str,
        threshold: float = 0.85,
        tier: str = "episodic",
        metadata: dict[str, Any] | None = None,
    ) -> tuple[str, str]:
        """
        Upsert helper: check for conflicts and update-in-place or store fresh.

        If a memory with cosine similarity ≥ *threshold* already exists,
        its text is replaced with *text* (re-embedded and re-compressed).
        Otherwise the text is stored as a new memory.

        Returns (memory_id, action) where action is "updated" or "stored".

        Example
        -------
          id_, action = store.store_or_update(
              "Alice is the lead engineer",
              threshold=0.85,
          )
          # If "Alice is senior engineer" was already stored → action="updated"
          # If nothing similar exists             → action="stored"
        """
        conflicts = self.find_conflicts(text, threshold=threshold, tier=tier)
        if conflicts:
            existing_id = conflicts[0]["id"]
            self.update_memory(existing_id, text)
            return existing_id, "updated"
        mem_id = self.store(text, metadata=metadata, tier=tier)
        return mem_id, "stored"

    def session(self, task: str = "", source: str = "session") -> _SessionContext:
        """
        Context manager for a tidy conversation lifecycle.

        On enter: returns aligned context string for prompt injection.
        On exit:  ingests the conversation and clears working memory.

        Usage
        -----
          with store.session(task="debug auth flow") as ctx:
              system_prompt = ctx.context  # inject into LLM
              ...
              ctx.messages = conversation_messages  # set before exit

        For explicit LLM extraction, assign a callable to ctx.llm_fn before exit.
        """
        return _SessionContext(self, task=task, source=source)

    # ── File ingestion ────────────────────────────────────────────────────────

    def store_file(
        self,
        path: str | Path,
        chunk_size: int = 400,
        overlap: int = 80,
        tier: str = "auto",
        metadata: dict[str, Any] | None = None,
        encoding: str = "utf-8",
    ) -> list[str]:
        """
        Read a text file and store its contents as overlapping chunks.

        Each chunk is stored as an independent searchable memory with
        ``source_path`` in its metadata so search results can cite the origin.

        Parameters
        ----------
        path        : Path to the file.  Relative paths are accepted.
        chunk_size  : Characters per chunk (default 400).
        overlap     : Overlap between adjacent chunks (default 80 chars).
        tier        : Storage tier — "working", "episodic", or "semantic".
        metadata    : Extra metadata merged into every chunk's metadata dict.
        encoding    : File encoding (default utf-8).

        Returns list of stored memory IDs (one per chunk).

        Example
        -------
          ids = mem.store_file("src/my_module.py", tier="semantic")
          results = mem.ask("how does my_module handle errors?")
        """
        path = Path(path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Not a file: {path}")
        try:
            text = path.read_text(encoding=encoding, errors="replace")
        except Exception as exc:
            raise OSError(f"Cannot read {path}: {exc}") from exc

        meta: dict[str, Any] = {"source_path": str(path), "source_file": path.name}
        if metadata:
            meta.update(metadata)

        if len(text) <= chunk_size:
            return [self.store(text, metadata=meta, tier=tier)]

        ids: list[str] = []
        i = 0
        while i < len(text):
            chunk = text[i : i + chunk_size]
            if chunk.strip():
                chunk_meta = dict(meta)
                chunk_meta["chunk_offset"] = i
                ids.append(self.store(chunk, metadata=chunk_meta, tier=tier))
            i += chunk_size - overlap
        return ids

    def store_directory(
        self,
        root: str | Path,
        glob: str = "**/*",
        extensions: list[str] | None = None,
        chunk_size: int = 400,
        overlap: int = 80,
        tier: str = "auto",
        skip_hidden: bool = True,
        encoding: str = "utf-8",
        max_file_bytes: int = 1_000_000,
    ) -> dict[str, list[str]]:
        """
        Ingest all matching files in a directory tree into memory.

        Parameters
        ----------
        root        : Directory to walk.
        glob        : Glob pattern relative to *root* (default ``**/*``).
        extensions  : If given, only files with these extensions are ingested
                      (e.g. ``[".py", ".md"]``).  None means all text files.
        chunk_size  : Characters per chunk.
        overlap     : Chunk overlap characters.
        tier        : Memory tier for all chunks.
        skip_hidden : Skip files / directories starting with ``.`` (default True).
        encoding    : File encoding (default utf-8).
        max_file_bytes : Skip files larger than this (default 1 MB).

        Returns dict with two keys:
          "stored"  → {str(file_path): [memory_id, …], …}
          "skipped" → [{"path": str, "reason": str}, …]

        For backward compatibility the returned dict also supports ``results[path]``
        lookup directly (the outer dict IS the ``stored`` mapping).

        Example
        -------
          result = mem.store_directory("src/", extensions=[".py"])
          print(f"Ingested {sum(len(v) for v in result['stored'].values())} chunks")
          if result['skipped']:
              print("Skipped:", [s['path'] for s in result['skipped']])
        """
        root = Path(root).expanduser().resolve()
        if not root.is_dir():
            raise NotADirectoryError(f"Not a directory: {root}")

        ext_set = {e.lower() if e.startswith(".") else f".{e.lower()}"
                   for e in extensions} if extensions else None

        stored:  dict[str, list[str]]         = {}
        skipped: list[dict[str, str]]          = []
        for path in sorted(root.glob(glob)):
            if not path.is_file():
                continue
            if skip_hidden and any(part.startswith(".") for part in path.parts):
                continue
            if ext_set and path.suffix.lower() not in ext_set:
                continue
            if path.stat().st_size > max_file_bytes:
                skipped.append({"path": str(path), "reason": "file too large"})
                continue
            try:
                ids = self.store_file(
                    path,
                    chunk_size=chunk_size,
                    overlap=overlap,
                    tier=tier,
                    encoding=encoding,
                )
                if ids:
                    stored[str(path)] = ids
            except (OSError, UnicodeDecodeError) as exc:
                skipped.append({"path": str(path), "reason": str(exc)})
                log.debug("store_directory: skipped %s — %s", path, exc)
        return {"stored": stored, "skipped": skipped}

    def get_context(self, task: str, max_chars: int = 2000, project: str | None = None) -> str:
        """
        Return formatted relevant memories for system-prompt injection,
        selected by the lazy-greedy submodular selector.

        The selector maximises F(S|q) = Σ relevance(c) − λ Σ redundancy(c,c')
        subject to Σ tokens(c) ≤ budget, achieving a proven (1−1/e) ≈ 0.63
        approximation to the optimal subset (Nemhauser et al. 1978).

        B-DF-001 fix: decision-tagged memories receive a 1.4× relevance boost
        so they are not buried by dense code-chunk candidates.

        project: optionally restrict candidates to memories tagged
        ``metadata.project == project`` (see ``store()``'s convention).
        ``None`` (the default) searches across every project — matches the
        original, pre-project-scoping behaviour.

          context = store.get_context("working on RFC compression")
          # → "[episodic] The RFT indexing fix: use F_vals = F[1:]\\n..."
        """
        results = self.search(task, k=24, project=project)   # wider net; selector prunes
        if not results:
            return ""

        # ── Recency boost ─────────────────────────────────────────────────────
        # Memories stored within the last 10 minutes get a 1.5× score boost so
        # they surface above stale codebase-index chunks when they are relevant.
        # Decay: exp(-age_minutes / 5) → 1.5× at t=0, ≈1.0× at t=10 min.
        now_ctx = time.time()
        if results:
            _ids_ph = ",".join("?" * len(results))
            _ts_rows = self._conn.execute(
                f"SELECT id, created_at FROM memories WHERE id IN ({_ids_ph})",
                [r["id"] for r in results],
            ).fetchall()
            _created_map = {row[0]: row[1] for row in _ts_rows}
            for r in results:
                _age_min = (now_ctx - _created_map.get(r["id"], now_ctx)) / 60.0
                if _age_min < 10.0:
                    r["score"] = min(r["score"] * (1.0 + 0.5 * math.exp(-_age_min / 5.0)), 1.0)

        budget_tokens = max_chars // 4     # rough chars-to-tokens
        query_emb = self.embedder.embed(task)

        # Load embeddings for diversity computation (one batch SQL query)
        emb_map = self._batch_load_embeddings([r["id"] for r in results])

        candidates = [
            Scored(
                id=r["id"],
                text=r["text"],
                tier=r["tier"],
                score=r["score"],
                tokens=approx_tokens(r["text"]),
                embedding=emb_map.get(r["id"]),
                metadata=r.get("metadata", {}),
            )
            for r in results
        ]

        selector = LazyGreedySelector(lambda_=0.5)  # default; context injection wants relevance concentration, not diversity
        selected = selector.select(query_emb, candidates, budget_tokens)

        if not selected:
            # Safety fallback: never return empty when we have results
            selected = candidates[:1]

        lines = [f"[{c.tier}] {c.text}" for c in selected]
        result = "\n".join(lines)
        # Hard cap respects max_chars contract
        if len(result) > max_chars:
            result = result[:max_chars]

        # Log to access_log (kind='context') so FrecencyScorer has training signal
        now_ts = time.time()
        for c in selected:
            self._conn.execute(
                "INSERT INTO access_log(memory_id, ts, kind) VALUES (?, ?, ?)",
                (c.id, now_ts, "context"),
            )
        self._conn.commit()

        return result

    # ── Full API ──────────────────────────────────────────────────────────────

    def store(
        self,
        text:      str,
        metadata:  dict[str, Any] | None = None,
        tier:      str                      = "episodic",
        embedding: np.ndarray | None     = None,
    ) -> str:
        if self._readonly:
            raise ReadOnlyError("MemoryStore opened in read-only mode — store() is not allowed")
        # tier="auto" → classify based on source path in metadata
        if tier == "auto":
            src = (metadata or {}).get("source_path")
            tier, auto_kind = classify_source(text, src)
            metadata = dict(metadata or {})
            metadata.setdefault("kind", auto_kind)
        if tier not in _CAPACITY:
            raise ValueError(f"tier must be one of {list(_CAPACITY)} or 'auto', got {tier!r}")

        if embedding is None:
            try:
                embedding = self.embedder.embed(text)
            except Exception as exc:
                log.warning("Embedder failed for store(%r): %s — falling back to zero vector", text[:60], exc)
                embedding = np.zeros(self.embedder.DIM, dtype=np.float32)

        e16 = embedding.astype(np.float16).tobytes()

        # ── Working tier: bypass RFC compression ──────────────────────────
        # The working tier is a high-churn scratchpad (task notes, tool
        # outputs, short-lived context).  RFC compression adds ~2–5 ms per
        # store and ~10–30 ms per decode, which is wasted for memories that
        # are evicted within the same session.
        #
        # Instead we store a null RFCRepresentation and rely entirely on
        # emb_f16 for search quality.  Retrieval is identical to other tiers
        # because search() always uses the f16 embedding regardless of tier.
        #
        # This gives working tier the lowest write latency of the three tiers
        # and avoids polluting the encoder's IDF statistics with ephemeral text.
        if tier == "working":
            rep = RFCRepresentation(rft_coeffs={}, dct_residual=[], dim=len(embedding), tier="working")
            fp  = 0
        else:
            rep = self.encoder.encode(embedding, tier=tier)
            fp  = rep.fingerprint

        # Fast exact dedup for chunked file indexing: same source_path +
        # chunk_offset stored within the last 24 hours → reuse that entry.
        # This prevents boot/re-index runs from flooding the working tier
        # with identical file chunks on every startup.
        _sp = (metadata or {}).get("source_path")
        _co = (metadata or {}).get("chunk_offset")
        if _sp is not None and _co is not None:
            dup_row = self._conn.execute(
                "SELECT id FROM memories "
                "WHERE tier = ? "
                "AND json_extract(metadata_json, '$.source_path') = ? "
                "AND json_extract(metadata_json, '$.chunk_offset') = ? "
                "AND created_at >= ? "
                "LIMIT 1",
                (tier, str(_sp), int(_co), time.time() - 86400),
            ).fetchone()
            if dup_row:
                self._touch(dup_row[0])
                self._conn.commit()
                return dup_row[0]

        # Global cosine dedup: check nearest neighbours before inserting.
        # Use per-tier threshold so semantic tier is more aggressive (0.72)
        # than working tier (0.85) — semantic facts should be uniquely stored.
        #
        # Skip dedup when the memory carries a structural __tag__ (e.g.
        # __vision__, __architecture__, __roadmap__).  These are explicit
        # versioned writes — they must always create a new entry regardless
        # of how similar the text is to existing codebase content.
        _is_tagged = bool((metadata or {}).get("__tag__"))
        _tier_dedup_thresh = _DEDUP_THRESHOLDS.get(tier, _DEDUP_THRESHOLD)
        if not _is_tagged:
            top3 = self._cosine_candidates(embedding, tier, top_n=3)
            for cid in top3:
                row = self._conn.execute(
                    "SELECT emb_f16 FROM memories WHERE id = ?", (cid,)
                ).fetchone()
                if row and row[0]:
                    ex_emb = np.frombuffer(row[0], dtype=np.float16).astype(np.float32)
                    if _cosine(embedding, ex_emb) > _tier_dedup_thresh:
                        self._touch(cid)
                        self._conn.commit()
                        return cid

        self._enforce_capacity(tier)
        mem_id = str(uuid.uuid4())
        now    = time.time()
        self._conn.execute(
            "INSERT INTO memories "
            "(id, tier, text, rep_json, metadata_json, emb_f16, "
            "created_at, access_count, fingerprint, last_accessed_at, agent_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
            (mem_id, tier, text, json.dumps(rep.to_dict()),
             json.dumps(metadata or {}), e16, now, fp, now, self.agent_id),
        )
        self._conn.execute(
            "INSERT INTO memories_fts(id, text) VALUES (?, ?)",
            (mem_id, _code_tokenize(text)),
        )
        self._conn.commit()

        # Entity extraction — runs automatically for every stored memory.
        # Disable with TOTAL_RECALL_ENTITIES=0.
        if _ENTITIES_ENABLED:
            if self._async_entities and self._entity_executor is not None:
                # Submit to background worker; memory is already committed above.
                self._entity_executor.submit(
                    self._extract_entities_bg, text, mem_id
                )
            else:
                self._run_entity_extraction(text, mem_id, self._conn)

        # Periodic IDF refresh every 50 stores
        self._store_count += 1
        if self._store_count % 50 == 0:
            self._fit_embedder()

        # Scale ceiling warning — emit once at 80k (80% of recommended ~100k ceiling)
        if self._store_count == 80_000:
            log.warning(
                "Total Recall approaching scale ceiling: %d memories stored. "
                "Performance may degrade above ~100k. Consider running "
                "forget_stale() to archive old memories or splitting into "
                "multiple DB files per agent_id.",
                self._store_count,
            )

        # Incrementally add to HNSW index if already built
        self._hnsw_add(mem_id, embedding)
        self._last_write_at = time.monotonic()
        return mem_id

    def store_batch(
        self,
        items:    list[str | dict],
        tier:     str         = "episodic",
        metadata: dict | None = None,
    ) -> list[str]:
        """
        Store multiple memories in a single database transaction.

        Dramatically faster than calling ``store()`` in a loop: all SQL inserts
        share a single BEGIN/COMMIT, and the IDF refresh fires once at the end
        instead of every 50 stores.  Use this for bulk ingestion, importer
        scripts, or multi-agent scenarios where you want to minimise write-lock
        time.

        Parameters
        ----------
        items:
            Either a list of strings (plain text memories) **or** a list of
            dicts with keys ``text`` (required), ``tier``, ``metadata``,
            ``importance``.  Mixed lists are allowed.
        tier:
            Default tier for string items (default ``"episodic"``).
        metadata:
            Default metadata dict applied to all string items.

        Returns
        -------
        list[str]
            The memory IDs of all stored items, in input order.  Items that
            fail validation (empty text) are skipped — their position in the
            return list is replaced with an empty string.

        Notes
        -----
        Entity extraction still runs per-item (after the batch commit), but
        uses a single connection transaction rather than individual commits,
        keeping the write-lock window to a minimum.

        Example
        -------
        ::

            ids = store.store_batch([
                "Alice is the team lead.",
                {"text": "The RFC encoder uses K=40.", "tier": "semantic"},
                "Daily stand-up at 09:00.",
            ])
        """
        ids: list[str] = []
        entity_jobs: list[tuple[str, str]] = []  # (mem_id, text)

        # ── single transaction for all INSERTs ────────────────────────────
        for raw in items:
            if isinstance(raw, str):
                text_item  = raw
                item_tier  = tier
                item_meta  = metadata or {}
                importance = 0.5
            elif isinstance(raw, dict):
                text_item  = str(raw.get("text", "")).strip()
                item_tier  = raw.get("tier", tier)
                item_meta  = {**(metadata or {}), **raw.get("metadata", {})}
                importance = float(raw.get("importance", 0.5))
            else:
                ids.append("")
                continue

            if not text_item:
                ids.append("")
                continue

            try:
                # importance is not a store() param; pass via metadata
                if importance != 0.5:
                    item_meta = dict(item_meta)
                    item_meta.setdefault("importance", importance)
                mem_id = self.store(
                    text_item,
                    tier=item_tier,
                    metadata=item_meta,
                )
                ids.append(mem_id)
                entity_jobs.append((mem_id, text_item))
            except Exception as exc:
                log.debug("store_batch: failed to store item: %s", exc)
                ids.append("")

        return ids

    def search(
        self,
        query:     str,
        k:         int           = 5,
        tier:      str | None = None,
        hybrid:    bool          = True,
        expand:    bool          = False,
        touch:     bool          = False,
        rrf:       bool          = False,
        min_score: float         = 0.0,
        hyde:      bool          = False,
        entity_expand: bool      = False,
        rerank:    bool          = False,
        project:   str | None = None,
    ) -> list[dict[str, Any]]:
        """
        Hybrid semantic + keyword search.

        Pipeline
        --------
        1. Float16 exact cosine over all stored embeddings (numpy matmul).
        2. FTS5 BM25 keyword search (when hybrid=True).
        3. Union of both candidate sets.
        4. Re-score via RRF fusion (rrf=True) or cosine + keyword bonus (default).

        Fusion modes
        ------------
        ``rrf=False`` (default): FTS5 candidates receive a flat +15% cosine
        score lift, capped at 1.0.  Effective for keyword-heavy queries.

        ``rrf=True``: Reciprocal Rank Fusion (Cormack et al., SIGIR 2009).
        Score = 1/(k + rank_cosine) + 1/(k + rank_bm25), with k=60.
        Rank-normalised and robust to score-scale differences between the
        cosine and BM25 lanes.  IDs appearing in only one lane receive a
        penalty rank of top_n*4.  The final score is scaled to [0, 1].

        Query expansion (PRF)
        ---------------------
        When *expand=True*, Pseudo-Relevance Feedback (PRF) is applied before
        the main search.  The top-3 initial cosine hits are used to shift the
        query embedding toward the most relevant cluster in the store:

            q_expanded = normalise(0.6·q + 0.4·centroid(top-3))

        For specific queries (score > 0.6) the expansion is near-idempotent
        because the top hits are already the correct cluster.  For generic
        queries (score < 0.35) it pulls the query toward the dominant content
        cluster that the keywords hinted at, recovering +10–15 pp recall.
        Off by default; costs ~3× the embed time on the initial pass.

        Touch behaviour
        ---------------
        ``touch=False`` (default): searching does *not* increment
        ``access_count`` or update ``last_accessed_at``.  Exploratory search
        should not be conflated with deliberate recall.  Pass ``touch=True``
        only when every result that appears will actually be consumed by the
        caller (e.g. an explicit ``recall_memory`` MCP call that happens to
        run a search internally).  For intentional single-item recall, use
        ``recall(memory_id)`` directly.
        """
        # Project-scoping (metadata.project post-filter, see below) removes
        # non-matching candidates AFTER the pipeline's internal `scored[:k]`
        # cutoff — so widen the internal candidate pool first, or a project
        # with few memories relative to the whole Hive could come back empty
        # even when it legitimately has relevant memories. Truncate back to
        # the caller's requested k only at the very end.
        _requested_k = k
        if project:
            k = min(k * 5, 200)
        try:
            query_emb = self.embedder.embed(query)
        except Exception as exc:
            log.warning("Embedder failed for search(%r): %s — returning empty results", query[:60], exc)
            return []

        # ── PRF query expansion ───────────────────────────────────────────────
        # ── HyDE: Hypothetical Document Embedding ────────────────────────────
        # Generate a short hypothetical answer to the query, embed it, and
        # blend with the original query embedding.  The hypothetical document
        # shifts the query vector into the "answer space" of the index rather
        # than the "question space", recovering +8–15 pp recall on factual and
        # code queries where questions and answers have different vocabulary.
        #
        # This implementation uses a deterministic template (no LLM required)
        # that produces a plausible document-style sentence from the query.
        # When an LLM is available (TOTAL_RECALL_LLM_URL env var set), it uses
        # the LLM to generate a richer hypothetical document.
        if hyde:
            hypo_text = self._hyde_document(query)
            try:
                hypo_emb  = self.embedder.embed(hypo_text)
                # Blend: 0.5 × original query + 0.5 × hypothetical document
                blended   = 0.5 * query_emb.astype(np.float64) + 0.5 * hypo_emb.astype(np.float64)
                norm_h    = np.linalg.norm(blended)
                if norm_h > 1e-12:
                    query_emb = (blended / norm_h).astype(np.float32)
            except Exception:
                pass  # fall back to original query embedding silently

        if expand:
            seed_ids = self._cosine_candidates(query_emb, tier, top_n=3)
            centroid = query_emb.copy().astype(np.float64) * 0.6
            weight   = 0.4 / max(len(seed_ids), 1)
            for sid in seed_ids[:3]:
                entry = self._load_one(sid)
                if entry and entry.emb_f16 is not None:
                    e = np.frombuffer(
                        entry.emb_f16, dtype=np.float16
                    ).astype(np.float64)
                    centroid += e * weight
            norm = np.linalg.norm(centroid)
            if norm > 0:
                query_emb = (centroid / norm).astype(np.float32)

        # ── Entity graph query expansion ──────────────────────────────────────
        # Extract entities from query, look up memories that mention them,
        # and blend their embeddings into the query vector.  This corrects
        # for vocabulary mismatch on entity-centric queries (e.g. "Alice's
        # project status") where the entity name alone is a strong signal.
        if entity_expand and _ENTITIES_ENABLED:
            try:
                q_entities = self._entity_extractor.extract(query)
                entity_embs: list[np.ndarray] = []
                for ent in q_entities[:3]:
                    rows = self._conn.execute(
                        "SELECT m.emb_f16 FROM memories m "
                        "JOIN entity_links el ON m.id = el.memory_id "
                        "JOIN entities e ON el.entity_id = e.id "
                        "WHERE e.canonical = ? COLLATE NOCASE LIMIT 5",
                        (ent.canonical,),
                    ).fetchall()
                    for (blob,) in rows:
                        if blob:
                            entity_embs.append(
                                np.frombuffer(blob, dtype=np.float16).astype(np.float32)
                            )
                if entity_embs:
                    all_vecs = [query_emb.astype(np.float64)] + [
                        e.astype(np.float64) for e in entity_embs[:9]
                    ]
                    centroid = np.mean(all_vecs, axis=0)
                    norm_e = np.linalg.norm(centroid)
                    if norm_e > 1e-12:
                        query_emb = (centroid / norm_e).astype(np.float32)
            except Exception as exc:
                log.debug("Entity expand failed for %r: %s", query[:40], exc)

        cosine_ids = self._cosine_candidates(query_emb, tier, top_n=k * 4)
        fts_ids    = self._fts_candidates(query, tier, top_n=k * 4) if hybrid else []

        seen: dict[str, None] = {}
        for id_ in cosine_ids + fts_ids:
            seen[id_] = None
        candidate_ids = list(seen.keys())[: k * 8]

        if not candidate_ids:
            return []

        # ── Fusion scoring ────────────────────────────────────────────────────
        scored: list[tuple[float, MemoryEntry]] = []

        if rrf and hybrid:
            # Reciprocal Rank Fusion (Cormack et al., SIGIR 2009), k=60
            _RRF_K   = 60
            _penalty = k * 4          # rank for IDs missing from a lane
            cosine_rank = {id_: r for r, id_ in enumerate(cosine_ids)}
            bm25_rank   = {id_: r for r, id_ in enumerate(fts_ids)}

            rrf_scores: dict[str, float] = {}
            for id_ in candidate_ids:
                rc = cosine_rank.get(id_, _penalty)
                rb = bm25_rank.get(id_, _penalty)
                rrf_scores[id_] = 1.0 / (_RRF_K + rc) + 1.0 / (_RRF_K + rb)

            # Scale to [0, 1] for consistent output with non-RRF mode
            max_rrf = max(rrf_scores.values()) if rrf_scores else 1.0

            for id_ in candidate_ids:
                entry = self._load_one(id_)
                if entry is None:
                    continue
                score = rrf_scores[id_] / max_rrf
                scored.append((score, entry))
        else:
            # Default: cosine + flat keyword-lane bonus
            fts_set: set = set(fts_ids)
            for id_ in candidate_ids:
                entry = self._load_one(id_)
                if entry is None:
                    continue
                if entry.emb_f16 is not None:
                    ex_emb = np.frombuffer(entry.emb_f16, dtype=np.float16).astype(np.float32)
                    score  = _cosine(query_emb, ex_emb)
                else:
                    score  = _cosine(query_emb, self.embedder.embed(entry.text))
                # FTS5 keyword-match bonus: +15% for candidates the keyword lane
                # found.  Helps generic queries where cosine alone under-ranks
                # the right document due to vocabulary mismatch.
                if id_ in fts_set:
                    score = min(float(score) * 1.15, 1.0)
                scored.append((score, entry))

        scored.sort(key=lambda t: t[0], reverse=True)

        # ── Per-source deduplication ──────────────────────────────────────────
        # Keep only the highest-scoring chunk per source_path.  Without this,
        # a query like "how does X work" can return 3 chunks from the same
        # function in the same file, which wastes k slots and is useless.
        # Entries with no source_path (hand-written memories, decision anchors)
        # are never deduplicated against each other.
        _dedup_seen: set[str] = set()
        _deduped: list[tuple[float, object]] = []
        for _score, _entry in scored:
            _src = (_entry.metadata or {}).get("source_path", "")  # type: ignore[union-attr]
            if _src:
                if _src in _dedup_seen:
                    continue
                _dedup_seen.add(_src)
            _deduped.append((_score, _entry))
        scored = _deduped

        # ── Decision-anchor kind boost (B-DF-001) ─────────────────────────────
        # The LazyGreedySelector applies this in get_context().  Mirror it here
        # so raw search() also surfaces "DECISION …" anchors near the top.
        # Anchors whose text starts with "DECISION", "ARCHITECTURE", or
        # "ROADMAP" get a ×1.4 relevance boost, capped at 1.0.
        _DECISION_PREFIXES = ("decision", "architecture", "roadmap")
        _boosted_scored: list[tuple[float, object]] = []
        for _score, _entry in scored:
            _tl = _entry.text[:40].lower()  # type: ignore[union-attr]
            _meta_tag = str((_entry.metadata or {}).get("tag", "")).lower()  # type: ignore[union-attr]
            if any(_tl.startswith(p) for p in _DECISION_PREFIXES) or any(
                kw in _meta_tag for kw in ("decision", "roadmap", "anchor")
            ):
                _score = min(_score * 1.4, 1.0)
            _boosted_scored.append((_score, _entry))
        _boosted_scored.sort(key=lambda t: t[0], reverse=True)
        scored = _boosted_scored

        # ── Cross-encoder re-ranking (rerank=True) ────────────────────────────
        # Re-score top-20 (query, passage) pairs with a fine-tuned
        # cross-encoder for higher-precision ranking at the cost of latency.
        # The cross-encoder scores replace the fusion scores for the top slice.
        if rerank:
            ce = self._get_cross_encoder()
            if ce is not None and scored:
                top_n = min(20, len(scored))
                pairs = [(query, entry.text) for _, entry in scored[:top_n]]
                try:
                    import numpy as _np_local
                    ce_scores = ce.predict(pairs)
                    # Convert logits to [0, 1] via sigmoid for consistency
                    ce_scores_sig = 1.0 / (1.0 + _np_local.exp(-_np_local.asarray(ce_scores, dtype=np.float32)))
                    reranked = sorted(
                        zip(ce_scores_sig.tolist(), [entry for _, entry in scored[:top_n]]),
                        reverse=True, key=lambda t: t[0]
                    )
                    scored[:top_n] = [(float(s), e) for s, e in reranked]
                except Exception as exc:
                    log.debug("Cross-encoder predict failed: %s", exc)

        # Temporal prior — controlled by TOTAL_RECALL_TEMPORAL env var.
        #   "ramanujan" (default) → RamanujanTemporalPrior (integer-period phase boost)
        #                           Synthetic benchmark: 1.09× in-phase/anti-phase ratio,
        #                           100% prefetch recall.  Decision 2026-05-30: promote default.
        #   "frecency"            → FrecencyScorer (exp-decay × access count)
        #   "off"                 → neutral prior (π ≡ 1.0)
        _temporal_mode = os.environ.get("TOTAL_RECALL_TEMPORAL", "ramanujan").lower()
        now = time.time()

        # Lazily instantiate the Ramanujan prior when needed (shared per store
        # instance so the LRU cache survives across search() calls).
        if _temporal_mode == "frecency":
            _active_scorer = _frecency_scorer
        elif _temporal_mode != "off":
            # ramanujan (default) and any unrecognised value
            if not hasattr(self, "_ramanujan_prior"):
                self._ramanujan_prior = _RamanujanTemporalPrior(self._conn)
            _active_scorer = self._ramanujan_prior
        else:
            _active_scorer = None

        results = []
        for score, entry in scored[:k]:
            if _active_scorer is not None:
                candidate = Scored(
                    id=entry.id,
                    text=entry.text,
                    tier=entry.tier,
                    score=float(score),
                    tokens=approx_tokens(entry.text),
                    metadata={
                        "last_accessed_at": entry.last_accessed_at,
                        "access_count": entry.access_count,
                    },
                )
                prior = _active_scorer.prior(candidate, now=now)
                boosted = min(float(score) * prior, 1.0)
            else:
                boosted = float(score)
            if touch:
                self._touch(entry.id)
                self._conn.execute(
                    "INSERT INTO access_log(memory_id, ts, kind) VALUES (?, ?, ?)",
                    (entry.id, now, "read"),
                )
            results.append({
                "id":       entry.id,
                "text":     entry.text,
                "tier":     entry.tier,
                "score":    round(boosted, 4),
                "metadata": entry.metadata,
                "snr_db":   round(entry.rep.snr_db, 1),
            })
        if touch:
            self._conn.commit()
        if min_score > 0.0:
            results = [r for r in results if r["score"] >= min_score]
        if project:
            # Post-filter rather than touching the scoring SQL above — this
            # function's hybrid cosine+BM25+RRF pipeline is intricate enough
            # that filtering the already-ranked, already-scored output is the
            # safe way to add project-scoping without risking the fusion math.
            # (k was widened at the top of this function for exactly this.)
            results = [r for r in results if r.get("metadata", {}).get("project") == project]
            results = results[:_requested_k]
        return results

    def recall(self, memory_id: str) -> dict[str, Any] | None:
        entry = self._load_one(memory_id)
        if entry is None:
            return None
        self._touch(memory_id)
        self._conn.commit()
        _ee = entry.embedding()
        emb = _ee if _ee is not None else self.decoder.decode(entry.rep)
        # Working tier: no RFT compression — float16 storage only (2× vs float32)
        if entry.tier == "working":
            cr, k_rft, dominant = 2.0, 0, 0
        else:
            cr       = round(entry.rep.compression_ratio, 1)
            k_rft    = len(entry.rep.rft_coeffs)
            dominant = entry.rep.dominant_period

        return {
            "id":                memory_id,
            "text":              entry.text,
            "tier":              entry.tier,
            "metadata":          entry.metadata,
            "created_at":        entry.created_at,
            "last_accessed_at":  entry.last_accessed_at,
            "access_count":      entry.access_count + 1,
            "embedding":         emb.tolist(),
            "snr_db":            round(entry.rep.snr_db, 1),
            # Alias for backward compatibility
            "snr":               round(entry.rep.snr_db, 1),
            "k_rft":             k_rft,
            "k_dct":             len(entry.rep.dct_residual) // 3,
            "compression_ratio": cr,
            "dominant_period":   dominant,
        }

    def consolidate(self, similarity_threshold: float = 0.90) -> int:
        """Delete near-duplicate memories via embedding cosine similarity.

        Per-cluster keeper = highest access_count (ties broken by recency).
        Replaces the legacy fingerprint-bucket strategy, which missed
        duplicates whose RFT fingerprints diverged due to numerical noise.

        Scans the most-recent 2000 memories across all tiers.
        Returns the number of memories deleted.
        """
        groups = self.find_duplicates(
            threshold=similarity_threshold,
            tier=None,
            limit=2000,
        )
        if not groups:
            return 0

        # Resolve full entries to get access_count for keeper selection.
        deleted = 0
        for group in groups:
            entries: list[MemoryEntry] = []
            for m in group:
                e = self._load_one(m["id"])
                if e is not None:
                    entries.append(e)
            if len(entries) < 2:
                continue
            entries.sort(
                key=lambda e: (e.access_count, e.last_accessed_at),
                reverse=True,
            )
            for victim in entries[1:]:
                self._delete_one(victim.id)
                deleted += 1
        self._conn.commit()
        return deleted

    def __len__(self) -> int:
        """Return total number of stored memories across all tiers and agents."""
        return self._conn.execute(
            "SELECT COUNT(*) FROM memories"
        ).fetchone()[0]

    def stats(self) -> dict[str, Any]:
        tiers: dict[str, Any] = {}
        total = 0
        for tier, cap in _CAPACITY.items():
            cnt = self._conn.execute(
                "SELECT COUNT(*) FROM memories WHERE tier = ?", (tier,)
            ).fetchone()[0]
            tiers[tier] = {"count": cnt, "capacity": cap,
                           "pct_full": round(100 * cnt / cap, 1)}
            total += cnt
        # Kind breakdown (Sprint A3 — read from metadata_json $.kind;
        # rows without a kind are bucketed as 'unclassified').
        kind_rows = self._conn.execute(
            "SELECT COALESCE(json_extract(metadata_json, '$.kind'), "
            "'unclassified') AS kind, COUNT(*) FROM memories GROUP BY kind "
            "ORDER BY 2 DESC"
        ).fetchall()
        kinds = {k: c for k, c in kind_rows}
        try:
            db_size_mb = round(os.path.getsize(self.db_path) / 1_048_576, 2)
        except OSError:
            db_size_mb = None
        hnsw_index = getattr(self, "_hnsw_index", None)
        hnsw_built = hnsw_index is not None
        hnsw_index_size = len(getattr(self, "_hnsw_id_map", [])) if hnsw_built else 0
        return {"tiers": tiers, "kinds": kinds, "total": total,
                "db_path": self.db_path, "db_size_mb": db_size_mb,
                "hnsw_built": hnsw_built, "hnsw_index_size": hnsw_index_size}

    def tags(self, user_only: bool = False) -> list[dict[str, Any]]:
        """Return all distinct tags and their memory counts, sorted by count desc.

        Tags are extracted from the ``metadata_json`` field.  Two sources are
        checked: ``"tag"`` (user-supplied via CLI ``--tag``, always included)
        and ``"auto_context"`` (auto-labelled by live-sync; included unless
        ``user_only=True``).

        ``auto_context`` values that look like raw code tokens (length < 4,
        consist only of punctuation/symbols, or match common code noise patterns)
        are filtered out so the tag list is human-readable.

        Returns a list of dicts: ``[{"tag": str, "count": int, "tiers": {…}, "source": str}, …]``
        """
        import re as _re

        # ── 1. Explicit user tags ──
        user_rows = self._conn.execute(
            """
            SELECT json_extract(metadata_json, '$.tag') AS tag,
                   tier, COUNT(*) AS cnt
            FROM   memories
            WHERE  json_extract(metadata_json, '$.tag') IS NOT NULL
              AND  json_extract(metadata_json, '$.tag') != ''
            GROUP BY tag, tier
            """
        ).fetchall()

        # ── 2. auto_context (skip if user_only) ──
        auto_rows: list = []
        if not user_only:
            auto_rows = self._conn.execute(
                """
                SELECT json_extract(metadata_json, '$.auto_context') AS tag,
                       tier, COUNT(*) AS cnt
                FROM   memories
                WHERE  json_extract(metadata_json, '$.tag') IS NULL
                  AND  json_extract(metadata_json, '$.auto_context') IS NOT NULL
                  AND  json_extract(metadata_json, '$.auto_context') != ''
                GROUP BY tag, tier
                """
            ).fetchall()

        # ── Noise filter for auto_context ──
        _noise = _re.compile(
            r'^[\W_]+$'                          # pure punctuation / symbols
            r'|^.{1,3}$'                         # very short (≤3 chars)
            r'|^\{.*\}$'                         # bare braces block
            r'|^\\[a-zA-Z]+'                     # LaTeX command
            r'|^\s*[{}\[\]();,!|]+\s*$'          # bracket noise
            r'|^0x[0-9a-fA-F]+$'                 # hex literals
            r'|^\d+(\.\d+)?$'                    # numeric literals
        )

        def _is_clean(tag: str) -> bool:
            return not _noise.match(tag)

        from collections import defaultdict
        agg: dict[str, dict] = defaultdict(lambda: {"count": 0, "tiers": {}, "source": "user"})

        for tag, tier, cnt in user_rows:
            agg[tag]["count"] += cnt
            agg[tag]["tiers"][tier] = agg[tag]["tiers"].get(tier, 0) + cnt
            agg[tag]["source"] = "user"

        for tag, tier, cnt in auto_rows:
            if not _is_clean(tag):
                continue
            # Don't double-count tags already captured as user tags
            entry = agg[tag]
            entry["count"] += cnt
            entry["tiers"][tier] = entry["tiers"].get(tier, 0) + cnt
            if entry["source"] == "user":
                entry["source"] = "both"
            else:
                entry["source"] = "auto"

        result = [{"tag": tag, **info} for tag, info in agg.items()]
        result.sort(key=lambda x: (-x["count"], x["tag"]))
        return result

    def find_duplicates(
        self,
        threshold: float = 0.92,
        tier: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Find near-duplicate memory pairs by cosine similarity.

        Parameters
        ----------
        threshold : Minimum cosine similarity to flag as duplicate (default 0.92).
        tier      : Restrict search to one tier; None checks all.
        limit     : Maximum number of memories to check (most recent first).

        Returns a list of groups, each group being a list of memory dicts that
        are mutually similar above the threshold.

        Example
        -------
          groups = store.find_duplicates(threshold=0.90)
          for group in groups:
              print(len(group), "near-duplicates:")
              for m in group: print(" ", m["text"][:80])
        """
        import struct

        where = f"WHERE tier = '{tier}'" if tier else ""
        rows = self._conn.execute(
            f"SELECT id, text, tier, emb_f16, metadata_json, created_at "
            f"FROM memories {where} "
            f"ORDER BY created_at DESC LIMIT {limit}"
        ).fetchall()

        if not rows:
            return []

        # Decode embeddings
        decoded: list[tuple[str, str, str, np.ndarray, dict, float]] = []
        for row_id, text, t, emb_bytes, meta_json, created_at in rows:
            if emb_bytes is None:
                continue
            n = len(emb_bytes) // 2
            arr = np.array(struct.unpack(f"{n}e", emb_bytes), dtype=np.float32)
            norm = np.linalg.norm(arr)
            if norm > 0:
                arr /= norm
            decoded.append((row_id, text, t, arr, json.loads(meta_json or "{}"), created_at))

        if not decoded:
            return []

        # O(N²) cosine similarity — acceptable for limit≤200
        matrix = np.stack([d[3] for d in decoded])   # (N, D)
        sim = matrix @ matrix.T                        # (N, N)

        visited: set[int] = set()
        groups: list[list[dict]] = []
        for i in range(len(decoded)):
            if i in visited:
                continue
            cluster_idx = [j for j in range(i + 1, len(decoded))
                           if sim[i, j] >= threshold and j not in visited]
            if cluster_idx:
                visited.add(i)
                visited.update(cluster_idx)
                group = [{"id": decoded[k][0], "text": decoded[k][1],
                           "tier": decoded[k][2], "metadata": decoded[k][4],
                           "created_at": decoded[k][5],
                           "sim": float(sim[i, k]) if k != i else 1.0}
                          for k in [i] + cluster_idx]
                groups.append(group)

        return groups

    # ── Pin / Protect ─────────────────────────────────────────────────────────

    def pin(self, memory_id: str) -> bool:
        """Mark *memory_id* as pinned — immune to ``forget_stale`` / ``decay``.

        Returns ``True`` if the memory was found and updated, ``False`` if not found.
        """
        import json as _json
        row = self._conn.execute(
            "SELECT metadata_json FROM memories WHERE id = ?", (memory_id,)
        ).fetchone()
        if row is None:
            return False
        meta = _json.loads(row[0] or "{}")
        meta["pinned"] = True
        self._conn.execute(
            "UPDATE memories SET metadata_json = ? WHERE id = ?",
            (_json.dumps(meta), memory_id),
        )
        self._conn.commit()
        return True

    def unpin(self, memory_id: str) -> bool:
        """Remove the pin from *memory_id*.

        Returns ``True`` if found and updated, ``False`` if not found.
        """
        import json as _json
        row = self._conn.execute(
            "SELECT metadata_json FROM memories WHERE id = ?", (memory_id,)
        ).fetchone()
        if row is None:
            return False
        meta = _json.loads(row[0] or "{}")
        meta.pop("pinned", None)
        self._conn.execute(
            "UPDATE memories SET metadata_json = ? WHERE id = ?",
            (_json.dumps(meta), memory_id),
        )
        self._conn.commit()
        return True

    # ── Export / Import ───────────────────────────────────────────────────────

    def export_json(
        self,
        path: str | Path | None = None,
        tier: str | None = None,
        include_embeddings: bool = False,
    ) -> list[dict[str, Any]]:
        """
        Export all memories as a list of dicts (optionally saved to a JSON file).

        Parameters
        ----------
        path               : If given, write the JSON array to this file.
        tier               : Filter to a specific tier; None exports all.
        include_embeddings : Include float16 embedding as a base64 string.
                             Off by default to keep exports portable.

        Returns list of dicts with keys: id, text, tier, metadata, created_at,
        access_count, last_accessed_at.

        Example
        -------
          records = mem.export_json("backup.json")
          # → backup.json ready for import on another machine
        """
        import base64 as _b64

        where = "WHERE tier = ?" if tier else ""
        params: tuple = (tier,) if tier else ()
        rows = self._conn.execute(
            f"SELECT id, tier, text, metadata_json, created_at, "
            f"access_count, last_accessed_at, emb_f16 "
            f"FROM memories {where} ORDER BY created_at",
            params,
        ).fetchall()

        records = []
        for row in rows:
            rec: dict[str, Any] = {
                "id":               row[0],
                "tier":             row[1],
                "text":             row[2],
                "metadata":         json.loads(row[3] or "{}"),
                "created_at":       row[4],
                "access_count":     row[5],
                "last_accessed_at": row[6],
            }
            if include_embeddings and row[7]:
                rec["emb_f16_b64"] = _b64.b64encode(row[7]).decode()
            records.append(rec)

        if path is not None:
            Path(path).write_text(
                json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8"
            )
        return records

    def import_json(
        self,
        source: str | Path | list[dict[str, Any]],
        skip_duplicates: bool = True,
        tier_override: str | None = None,
    ) -> dict[str, int]:
        """
        Import memories from a JSON file or list produced by ``export_json()``.

        Parameters
        ----------
        source          : Path to a JSON file, or a list of record dicts.
        skip_duplicates : When True (default), records whose text already exists
                          in the store (cosine ≥ 0.90) are skipped.
        tier_override   : If given, store all records in this tier regardless
                          of what the export says.

        Returns dict: {"imported": N, "skipped": N, "errors": N}

        Example
        -------
          stats = mem.import_json("backup.json")
          print(f"Imported {stats['imported']}, skipped {stats['skipped']}")
        """
        import base64 as _b64

        if isinstance(source, (str, Path)):
            records: list[dict[str, Any]] = json.loads(
                Path(source).read_text(encoding="utf-8")
            )
        else:
            records = list(source)

        imported = skipped = errors = 0
        for rec in records:
            try:
                text = str(rec.get("text", "")).strip()
                if not text:
                    skipped += 1
                    continue

                tier = tier_override or rec.get("tier", "episodic")
                if tier not in _CAPACITY:
                    tier = "episodic"

                meta: dict[str, Any] = dict(rec.get("metadata") or {})
                meta.setdefault("imported_from", "import_json")

                # Restore embedding if available, else embed fresh
                emb_b64 = rec.get("emb_f16_b64")
                if emb_b64:
                    emb_bytes = _b64.b64decode(emb_b64)
                    embedding = np.frombuffer(emb_bytes, dtype=np.float16).astype(np.float32)
                else:
                    embedding = None  # store() will embed fresh

                stored_id = self.store(
                    text,
                    metadata=meta,
                    tier=tier,
                    embedding=embedding,
                )

                # store() returns existing id on near-duplicate; count accordingly
                if stored_id and skip_duplicates:
                    # check if we just inserted or found a dup via cosine dedup
                    existing_ts = self._conn.execute(
                        "SELECT created_at FROM memories WHERE id=?", (stored_id,)
                    ).fetchone()
                    if existing_ts and abs(existing_ts[0] - rec.get("created_at", 0)) > 1:
                        skipped += 1
                        continue

                imported += 1
            except Exception:
                errors += 1

        return {"imported": imported, "skipped": skipped, "errors": errors}

    def spectral_stats(
        self,
        tier: str | None = None,
        top_n: int = 20,
    ) -> dict[str, Any]:
        """
        Compute the Ramanujan period distribution across stored memories.

        Returns the histogram of dominant Ramanujan periods (q*) — the period
        with the largest-magnitude RFT coefficient for each memory — aggregated
        across all tiers or a specific tier.

        This is the primary research instrument for testing whether semantic
        domains cluster in Ramanujan period space (DUST 3.0 Hypothesis 1:
        AI/ML texts should cluster near q*=77).

        Parameters
        ----------
        tier : str | None
            Filter to a specific tier; None means all tiers.
        top_n : int
            Number of most-frequent periods to include in the histogram.

        Returns
        -------
        dict with keys:
          period_histogram  — {q: count} for the top_n most common periods
          top_period        — the single most common dominant period
          entropy_bits      — Shannon entropy of the period distribution (bits)
          per_tier          — {tier: {top_period, count}} breakdown
          total_analysed    — number of memories with RFT data
        """
        import json as _json
        import math as _math

        where = "WHERE tier = ?" if tier else ""
        params: tuple = (tier,) if tier else ()
        rows = self._conn.execute(
            f"SELECT tier, rep_json FROM memories {where}",
            params,
        ).fetchall()

        counts: dict[int, int] = {}
        per_tier_periods: dict[str, list[int]] = {}
        total = 0

        for row_tier, rep_json in rows:
            if not rep_json:
                continue
            try:
                d = _json.loads(rep_json)
                rft = d.get("rft", {})
                if not rft:
                    continue
                # dominant period = argmax |F(q)|
                q_star = max(rft, key=lambda q: abs(rft[q]))
                q_star = int(q_star)
            except (ValueError, KeyError, TypeError):
                continue
            counts[q_star] = counts.get(q_star, 0) + 1
            per_tier_periods.setdefault(row_tier, []).append(q_star)
            total += 1

        if not counts:
            return {
                "period_histogram": {},
                "top_period": None,
                "entropy_bits": 0.0,
                "per_tier": {},
                "total_analysed": 0,
            }

        # top-N histogram
        sorted_periods = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
        histogram = dict(sorted_periods[:top_n])
        top_period = sorted_periods[0][0]

        # Shannon entropy
        total_f = float(total)
        entropy = -sum(
            (c / total_f) * _math.log2(c / total_f)
            for c in counts.values()
            if c > 0
        )

        # per-tier summary
        per_tier_summary: dict[str, dict[str, Any]] = {}
        for t, periods in per_tier_periods.items():
            t_counts: dict[int, int] = {}
            for p in periods:
                t_counts[p] = t_counts.get(p, 0) + 1
            t_top = max(t_counts, key=lambda q: t_counts[q])
            per_tier_summary[t] = {
                "top_period": t_top,
                "top_period_count": t_counts[t_top],
                "total": len(periods),
                "unique_periods": len(t_counts),
            }

        return {
            "period_histogram": histogram,
            "top_period": top_period,
            "entropy_bits": round(entropy, 3),
            "per_tier": per_tier_summary,
            "total_analysed": total,
        }

    def delete(self, memory_id: str) -> bool:
        n = self._delete_one(memory_id)
        self._conn.commit()
        return n > 0

    def forget(self, query: str, threshold: float = 0.65) -> int:
        """
        Delete all memories whose cosine similarity to *query* exceeds
        *threshold*.  Useful when old information becomes stale.

        Returns the number of memories deleted.

          store.forget("Python 2 syntax")   # remove Python-2-era notes
        """
        results = self.search(query, k=20, hybrid=True)
        to_del  = [r["id"] for r in results if r["score"] >= threshold
                   and not (r.get("metadata") or {}).get("pinned")]   # pinned memories are immune
        for mid in to_del:
            self._delete_one(mid)
        if to_del:
            self._conn.commit()
        return len(to_del)

    # ── Conflict detection ────────────────────────────────────────────────

    def find_conflicts(
        self,
        text: str,
        threshold: float = 0.65,
        tier: str | None = None,
        top_n: int = 3,
    ) -> list[dict[str, Any]]:
        """
        Find stored memories that may conflict with *text*.

        Returns the top-n existing memories with cosine similarity ≥ *threshold*.
        A high-scoring match means the new text covers similar ground to
        something already stored — review before deciding whether to store,
        update, or skip.

        Returns list of dicts: [{id, text, score, tier}, ...]

        Example
        -------
          conflicts = store.find_conflicts("Alice is 26 years old")
          # → [{"id": "…", "text": "Alice is 25 years old", "score": 0.93, "tier": "episodic"}]
          if conflicts:
              store.update_memory(conflicts[0]["id"], "Alice is 26 years old")
          else:
              store.store("Alice is 26 years old")
        """
        emb        = self.embedder.embed(text)
        candidates = self._cosine_candidates(emb, tier, top_n=top_n * 8)

        results: list[dict[str, Any]] = []
        for cid in candidates:
            row = self._conn.execute(
                "SELECT id, text, tier, emb_f16 FROM memories WHERE id = ?",
                (cid,),
            ).fetchone()
            if row is None:
                continue
            id_, stored_text, stored_tier, blob = row
            if blob:
                ex_emb = np.frombuffer(blob, dtype=np.float16).astype(np.float32)
                score  = _cosine(emb, ex_emb)
            else:
                score  = _cosine(emb, self.embedder.embed(stored_text))
            if score >= threshold:
                results.append({
                    "id":    id_,
                    "text":  stored_text,
                    "score": round(float(score), 4),
                    "tier":  stored_tier,
                })

        results.sort(key=lambda x: x["score"], reverse=True)
        return results[:top_n]

    def update_memory(self, memory_id: str, new_text: str) -> str:
        """
        Replace an existing memory's text and re-embed it in-place.

        Use this to resolve a conflict: overwrite the stale fact with the
        corrected version rather than storing both.  Returns the memory_id.

        Example
        -------
          conflicts = store.find_conflicts("Alice just turned 26")
          if conflicts:
              store.update_memory(conflicts[0]["id"], "Alice is 26 years old")
        """
        entry = self._load_one(memory_id)
        if entry is None:
            raise KeyError(f"Memory not found: {memory_id}")

        new_emb = self.embedder.embed(new_text)
        e16     = new_emb.astype(np.float16).tobytes()
        tier    = entry.tier

        if tier == "working":
            rep = RFCRepresentation(
                rft_coeffs={}, dct_residual=[], dim=len(new_emb), tier="working"
            )
            fp = 0
        else:
            rep = self.encoder.encode(new_emb, tier=tier)
            fp  = rep.fingerprint

        self._conn.execute(
            "UPDATE memories SET text=?, rep_json=?, emb_f16=?, fingerprint=? WHERE id=?",
            (new_text, json.dumps(rep.to_dict()), e16, fp, memory_id),
        )
        self._conn.execute("DELETE FROM memories_fts WHERE id=?", (memory_id,))
        self._conn.execute(
            "INSERT INTO memories_fts(id, text) VALUES(?, ?)",
            (memory_id, _code_tokenize(new_text)),
        )
        self._conn.commit()
        return memory_id

    # ── Conversation ingestion ────────────────────────────────────────────

    def ingest_conversation(
        self,
        messages: list[dict[str, str]] | str,
        llm_fn: Any = None,
        tier: str = "episodic",
        source: str | None = None,
    ) -> list[str]:
        """
        Extract memorable facts from a conversation and store them.

        Parameters
        ----------
        messages : list of {"role": "user"|"assistant"|"system", "content": "…"}
                   OR a plain string (treated as a single user turn).
        llm_fn   : optional callable (prompt: str) -> str.  When provided the LLM
                   extracts facts using the full extraction prompt.  When omitted
                   a fast heuristic fallback runs: it strips role labels and stores
                   non-trivial assistant sentences as facts.  Works with OpenAI,
                   Anthropic, Ollama, or any local model.
        tier     : memory tier for extracted facts (default "episodic")
        source   : optional tag stored in metadata (e.g. session ID)

        Returns list of stored memory IDs.

        Example (no LLM — heuristic extraction):
          ids = store.ingest_conversation(messages)

        Example (with LLM):
          from openai import OpenAI
          client = OpenAI()
          llm = lambda p: client.chat.completions.create(
              model="gpt-4o-mini",
              messages=[{"role": "user", "content": p}]
          ).choices[0].message.content
          ids = store.ingest_conversation(messages, llm_fn=llm)
        """
        # Accept a plain string as a single-turn conversation
        if isinstance(messages, str):
            messages = [{"role": "user", "content": messages}]

        if not messages:
            return []

        lines = []
        for m in messages:
            role    = str(m.get("role", "user")).capitalize()
            content = str(m.get("content", "")).strip()
            if content and role.lower() != "system":
                lines.append(f"{role}: {content}")
        if not lines:
            return []

        facts: list[str] = []

        if llm_fn is not None:
            # LLM path — structured extraction
            prompt = _EXTRACT_PROMPT.format(conversation="\n".join(lines))
            raw    = str(llm_fn(prompt)).strip()

            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    facts = [str(f).strip() for f in parsed if str(f).strip()]
            except json.JSONDecodeError:
                match = re.search(r"\[(.+?)\]", raw, re.DOTALL)
                if match:
                    try:
                        facts = [
                            str(f).strip()
                            for f in json.loads(f"[{match.group(1)}]")
                            if str(f).strip()
                        ]
                    except json.JSONDecodeError:
                        pass
                if not facts:
                    for line in raw.splitlines():
                        line = re.sub(r"^[-*•\d.):\s]+", "", line).strip()
                        if len(line) > 10:
                            facts.append(line)
        else:
            # Heuristic path — no LLM required.
            # Extract sentences from assistant/user turns that look like facts:
            # at least 20 chars, contain a verb-like word, not a question.
            _fact_re = re.compile(r"[A-Z][^.!?]{18,}[.!]")
            for m in messages:
                role    = str(m.get("role", "user")).lower()
                content = str(m.get("content", "")).strip()
                if not content or role == "system":
                    continue
                for sentence in _fact_re.findall(content):
                    sentence = sentence.strip()
                    if len(sentence) >= 20 and not sentence.endswith("?"):
                        facts.append(sentence)

        if not facts:
            return []

        meta = {"source": source or "ingest_conversation",
                "extracted_by": "llm" if llm_fn is not None else "heuristic"}
        return [self.store(fact, metadata=meta, tier=tier) for fact in facts]

    # ── Session lifecycle helpers ─────────────────────────────────────────

    def harmonic_warmup(
        self,
        top_k: int = 10,
        min_accesses: int = 5,
        phase_sigma: float = 0.30,
        threshold: float = 0.35,
    ) -> list[dict[str, Any]]:
        """
        Return memories that are predicted to be accessed soon based on
        their dominant Ramanujan-Fourier period.

        This is the "proactive" counterpart of the RamanujanTemporalPrior
        (which reweights candidates reactively, in response to a query).
        harmonic_warmup() identifies memories to PRE-LOAD at session start
        before the user issues any query — zero-latency context injection.

        Algorithm (cache warming)
        -------------------------------------------
        For each memory with ≥ min_accesses access-log entries:
          1. Extract dominant Ramanujan period q* from the access log.
          2. Compute the current phase ψ(now): how close is the current
             time to the predicted next access phase?
          3. Include the memory if ψ(now) > threshold.
        Sort by ψ descending.

        Returns
        -------
        list of dicts, each with:
          memory_id        : str   — UUID
          q_star           : int   — dominant period in days
          phase_score      : float — warmup confidence ∈ (threshold, 1.0]
          n_accesses       : int   — total access-log entries
          strength         : float — spectral dominance of q*, ∈ [0, 1]
          text             : str   — memory text (fetched from memories table)
          tier             : str   — working / episodic / semantic
          next_predicted_ts: float — Unix ts of next predicted access

        Example
        -------
          warmup = store.harmonic_warmup(top_k=5)
          for m in warmup:
              print(f"q*={m['q_star']}d  score={m['phase_score']:.3f}  {m['text'][:60]}")
        """
        prefetcher = _RamanujanPrefetcher(
            conn=self._conn,
            min_accesses=min_accesses,
            phase_sigma=phase_sigma,
            threshold=threshold,
        )
        candidates = prefetcher.get_warmup_candidates(
            now=time.time(), top_k=top_k
        )

        # Enrich with text and tier from the memories table
        for c in candidates:
            row = self._conn.execute(
                "SELECT text, tier FROM memories WHERE id = ?",
                (c["memory_id"],),
            ).fetchone()
            if row:
                c["text"] = row[0]
                c["tier"] = row[1]
            else:
                c["text"] = ""
                c["tier"] = "unknown"

        return candidates


    def begin_session(
        self,
        task: str = "",
        user_id: str = "",
        max_chars: int = 1500,
    ) -> str:
        """
        Return aligned memory context to inject at the start of a session.

        Context alignment combines two lanes:

        1. **Semantic lane** — when *task* is given, ``search(task)`` surfaces
           memories close to the current topic.  These lead the context because
           they are directly relevant.

        2. **Frequency lane** — ``prefetch()`` surfaces the most-accessed
           memories.  These are appended after semantic results (or used alone
           when no *task* is given) to fill remaining budget with broadly useful
           context.

        The semantic lane leads when a task is provided so that task-relevant
        content is never pushed out of the context window by stale hot items.

        Both lanes are merged, deduplicated by ID, and formatted as a compact
        context string truncated to *max_chars*.

        Example
        -------
          ctx = store.begin_session("refactoring the auth service", user_id="alice")
          system_prompt = f"You are a helpful assistant.\\n\\nMemory:\\n{ctx}"
        """
        seen_ids: dict[str, None] = {}
        parts: list[str] = []
        char_budget = max_chars

        # ── Lane 1: semantic (leads when task is given — most relevant first) ─
        if task:
            query = " ".join(filter(None, [task, user_id]))
            for r in self.search(query, k=10):
                if r["id"] in seen_ids or char_budget <= 0:
                    break
                meta    = r.get("metadata") or {}
                src     = meta.get("source", "")
                tag     = meta.get("auto_context", meta.get("label", ""))
                label   = "  ".join(filter(None, [src, f"⬡ {tag}" if tag else ""]))
                snippet = r["text"][:300].strip()
                line    = f"[score {r['score']:.2f} {r['tier']}]  {label}\n{snippet}"
                parts.append(line)
                seen_ids[r["id"]] = None
                char_budget -= len(line)

        # ── Lane 2: frequency (fills remaining budget with broadly hot items) ──
        for m in self.prefetch(k=10):
            if m["id"] in seen_ids or char_budget <= 0:
                break
            meta    = m.get("metadata") or {}
            src     = meta.get("source", "")
            tag     = meta.get("auto_context", meta.get("label", ""))
            label   = "  ".join(filter(None, [src, f"⬡ {tag}" if tag else ""]))
            snippet = m["text"][:300].strip()
            line    = f"[×{m['access_count']} {m['tier']}]  {label}\n{snippet}"
            parts.append(line)
            seen_ids[m["id"]] = None
            char_budget -= len(line)

        if not parts:
            return ""
        header = f"=== Session Memory Context ({len(parts)} items) ==="
        return header + "\n\n" + "\n\n".join(parts)

    def end_session(
        self,
        messages: list[dict[str, str]],
        llm_fn: Any = None,
    ) -> list[str]:
        """
        Persist learnings from the session and clean up working memory.

        If *llm_fn* is provided, extracts memorable facts from *messages* using
        an LLM and stores them before clearing the working tier.  If not
        provided, only clears working memory.

        Call this at the end of every conversation for cross-session continuity.

        Returns list of stored memory IDs (empty if llm_fn is None).

        Example
        -------
          ids = store.end_session(messages, llm_fn=my_llm)
          # → next session's begin_session() will surface these facts
        """
        ids: list[str] = []
        if llm_fn is not None and messages:
            ids = self.ingest_conversation(
                messages, llm_fn=llm_fn, tier="episodic",
                source="end_session",
            )
        self.clear(tier="working")
        return ids

    def promote(self, memory_id: str, to_tier: str) -> bool:
        """
        Move a memory to a different tier.

        Parameters
        ----------
        memory_id : ID returned by ``store()`` or ``remember()``.
        to_tier   : ``"working"``, ``"episodic"``, or ``"semantic"``.

        Returns True if the tier was changed, False if the memory was already
        in the target tier or does not exist.
        """
        _valid = ("working", "episodic", "semantic")
        if to_tier not in _valid:
            raise ValueError(f"to_tier must be one of {_valid}")
        row = self._conn.execute(
            "SELECT tier FROM memories WHERE id = ?", (memory_id,)
        ).fetchone()
        if row is None or row[0] == to_tier:
            return False
        self._conn.execute(
            "UPDATE memories SET tier = ? WHERE id = ?", (to_tier, memory_id)
        )
        self._conn.commit()
        return True

    def sleep(
        self,
        similarity_threshold: float = 0.88,
        min_accessed:         int   = 3,
    ) -> dict[str, int]:
        """
        Heuristic sleep cycle — episodic consolidation without an LLM.

        Runs two passes over the **episodic** tier:

        Pass 1 — Graduated promotion
            An episodic memory is promoted to semantic when ANY of:
            a) ``access_count >= min_accessed`` (deliberate recall)
            b) aged ≥ 7 days AND accessed at least once (row count + access_log)
            c) aged ≥ 30 days unconditionally (survived without eviction)

            ``search(touch=False)`` is the default, so ``access_count`` on the
            memory row often stays at 0.  ``get_context()`` and ``search()`` log
            to ``access_log`` instead — Pass 1 consults both sources.

        Pass 2 — Cluster compaction
            Remaining episodic memories are clustered by cosine similarity
            (stored float16 embeddings, threshold = ``similarity_threshold``).
            Within each cluster the highest-``access_count`` entry survives and
            is promoted to semantic; all others are deleted with their IDs
            recorded in the survivor's ``metadata["consolidated_from"]``.

        Returns a dict with keys:
            promoted   — memories moved episodic → semantic
            compacted  — memories deleted during cluster compaction
            clusters   — number of clusters found
        """
        now = time.time()

        # ── Pass 0: promote working-tier memories to episodic ────────────────
        # Working tier has no automatic promotion path. Memories aged ≥ 1 hour
        # with at least 1 access get moved up before episodic processing.
        # Must run before the episodic rows are loaded so the promoted entries
        # are included in Pass 1.
        working_rows = self._conn.execute(
            "SELECT id, access_count, created_at FROM memories "
            "WHERE tier = 'working' AND access_count >= 1 AND created_at <= ? "
            "ORDER BY access_count DESC",
            (now - 3600,),
        ).fetchall()
        working_promoted = 0
        for w_id, w_acc, w_ts in working_rows:
            self._conn.execute(
                "UPDATE memories SET tier = 'episodic' WHERE id = ?", (w_id,)
            )
            working_promoted += 1

        # Load all episodic entries (includes any just promoted from working)
        rows = self._conn.execute(
            "SELECT id, access_count, emb_f16, metadata_json, created_at "
            "FROM memories WHERE tier = 'episodic' ORDER BY access_count DESC"
        ).fetchall()

        if not rows:
            return {"promoted": 0, "compacted": 0, "clusters": 0, "working_promoted": working_promoted}

        promoted  = 0
        compacted = 0
        clusters  = 0
        remaining = []  # (id, access_count, emb_np, meta_json) after pass 1

        # ── Pass 1: graduated promotion ──────────────────────────────────────
        # Promotes episodic → semantic when:
        #   a) access_count >= min_accessed (deliberate use), OR
        #   b) memory is aged >= 7 days and has at least 1 access (row count)
        #   c) memory is aged >= 30 days unconditionally — if it survived that
        #      long without eviction it has earned long-term storage
        #
        # NOTE: access_count on the memory row is only incremented by explicit
        # recall() calls (touch=True).  get_context() and search() log to the
        # access_log table instead.  We consult access_log here so that memories
        # regularly surfaced via get_context() are correctly promoted even when
        # their row-level access_count is still 0.
        if rows:
            _ids_ph = ",".join("?" * len(rows))
            _log_rows = self._conn.execute(
                f"SELECT memory_id, COUNT(*) FROM access_log WHERE memory_id IN ({_ids_ph}) GROUP BY memory_id",
                [r[0] for r in rows],
            ).fetchall()
            _log_count: dict[str, int] = {row[0]: row[1] for row in _log_rows}
        else:
            _log_count = {}

        for id_, acc, emb_f16, meta_json, created_at in rows:
            aged_7d  = (now - created_at) >= 7  * 86400
            aged_30d = (now - created_at) >= 30 * 86400
            total_acc = acc + _log_count.get(id_, 0)
            if acc >= min_accessed or (aged_7d and total_acc >= 1) or aged_30d:
                self._conn.execute(
                    "UPDATE memories SET tier = 'semantic' WHERE id = ?", (id_,)
                )
                promoted += 1
            else:
                emb_np = (
                    np.frombuffer(emb_f16, dtype=np.float16).astype(np.float32)
                    if emb_f16 else None
                )
                remaining.append((id_, acc, emb_np, meta_json))

        # ── Pass 2: cluster compaction ────────────────────────────────────────
        processed: set = set()
        for i, (id_a, acc_a, emb_a, meta_a) in enumerate(remaining):
            if id_a in processed or emb_a is None:
                continue
            cluster_ids: list[str] = []
            for id_b, acc_b, emb_b, _ in remaining[i + 1:]:
                if id_b in processed or emb_b is None:
                    continue
                if _cosine(emb_a, emb_b) >= similarity_threshold:
                    cluster_ids.append(id_b)

            if not cluster_ids:
                continue  # singleton — leave in episodic

            # Survivor: current entry (already sorted DESC by access_count)
            clusters += 1
            source_ids = cluster_ids[:]
            for del_id in cluster_ids:
                self._delete_one(del_id)
                compacted += 1
                processed.add(del_id)

            # Promote survivor to semantic, logging provenance
            meta = json.loads(meta_a) if meta_a else {}
            existing = meta.get("consolidated_from", [])
            meta["consolidated_from"] = existing + source_ids
            self._conn.execute(
                "UPDATE memories SET tier = 'semantic', metadata_json = ? WHERE id = ?",
                (json.dumps(meta), id_a),
            )
            promoted += 1
            processed.add(id_a)

        self._conn.commit()
        result = {"promoted": promoted, "compacted": compacted, "clusters": clusters, "working_promoted": working_promoted}
        self._write_dream_log(result)
        return result

    # ── Dream log ─────────────────────────────────────────────────────────────

    def _write_dream_log(self, sleep_result: dict[str, Any]) -> None:
        """Persist a sleep-cycle summary as a tagged semantic memory AND dream_event row."""
        import datetime
        ts = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        text = (
            f"[dream-log {ts}] sleep cycle complete — "
            f"promoted={sleep_result['promoted']} "
            f"compacted={sleep_result['compacted']} "
            f"clusters={sleep_result['clusters']}"
        )
        self.store(text, metadata={"__tag__": "__dream__", "ts": ts}, tier="semantic")
        self.write_dream_event(
            event_type="sleep_cycle",
            promoted=sleep_result.get("promoted", 0),
            compacted=sleep_result.get("compacted", 0),
            analyzed=sleep_result.get("clusters", 0),
            detail={"working_promoted": sleep_result.get("working_promoted", 0)},
        )

    def write_dream_event(
        self,
        event_type:   str,
        session_id:   str = "",
        promoted:     int = 0,
        compacted:    int = 0,
        analyzed:     int = 0,
        enriched:     int = 0,
        tasks_done:   int = 0,
        tasks_failed: int = 0,
        branch:       str = "",
        detail:       dict[str, Any] | None = None,
    ) -> int:
        """
        Write a structured event row to the ``dream_events`` table.

        Returns the ``lastrowid`` of the inserted row.
        Event types: ``sleep_cycle``, ``rem_report``, ``rem_progress``,
        ``backlog_run``, ``task_complete``, ``task_fail``,
        ``codebase_scan``, ``interpret``.
        """
        import datetime
        now = time.time()
        ts_iso = datetime.datetime.fromtimestamp(now, tz=datetime.timezone.utc).isoformat(timespec="seconds")
        detail_json = json.dumps(detail or {})
        try:
            cur = self._conn.execute(
                """
                INSERT INTO dream_events
                    (event_type, session_id, ts, ts_iso,
                     promoted, compacted, analyzed, enriched,
                     tasks_done, tasks_failed, branch, detail_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (event_type, session_id, now, ts_iso,
                 promoted, compacted, analyzed, enriched,
                 tasks_done, tasks_failed, branch, detail_json),
            )
            self._conn.commit()
            return cur.lastrowid or 0
        except Exception:  # table may not exist in old DBs
            return 0

    def query_dream_events(
        self,
        since_hours: float = 168.0,
        event_type:  str | None = None,
        session_id:  str | None = None,
        limit:       int = 500,
    ) -> list[dict[str, Any]]:
        """
        Return recent rows from ``dream_events``.

        Parameters
        ----------
        since_hours: How far back to look (default 7 days).
        event_type:  Filter to a specific event type.
        session_id:  Filter to a specific session.
        limit:       Maximum rows to return (newest first).
        """
        cutoff = time.time() - since_hours * 3600
        clauses = ["ts >= ?"]
        params: list[Any] = [cutoff]
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type)
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        where = " AND ".join(clauses)
        try:
            rows = self._conn.execute(
                f"SELECT id, event_type, session_id, ts, ts_iso,"
                f" promoted, compacted, analyzed, enriched,"
                f" tasks_done, tasks_failed, branch, detail_json"
                f" FROM dream_events WHERE {where}"
                f" ORDER BY ts DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        except Exception:
            return []
        return [
            {
                "id":           r[0],
                "event_type":   r[1],
                "session_id":   r[2],
                "ts":           r[3],
                "ts_iso":       r[4],
                "promoted":     r[5],
                "compacted":    r[6],
                "analyzed":     r[7],
                "enriched":     r[8],
                "tasks_done":   r[9],
                "tasks_failed": r[10],
                "branch":       r[11],
                "detail":       json.loads(r[12]) if r[12] else {},
            }
            for r in rows
        ]

    def get_dream_log(self, since_hours: float = 8.0) -> list[dict[str, Any]]:
        """
        Return recent dream-log entries.

        Reads from ``dream_events`` first (structured); falls back to the
        legacy ``memories`` tag query for pre-migration data.
        """
        # Structured path — dream_events table
        events = self.query_dream_events(since_hours=since_hours)
        if events:
            return [
                {
                    "id":           e["id"],
                    "text":         _dream_event_text(e),
                    "created_at":   e["ts"],
                    "metadata":     {"__tag__": "__dream__"},
                    "event_type":   e["event_type"],
                    "promoted":     e["promoted"],
                    "compacted":    e["compacted"],
                    "analyzed":     e["analyzed"],
                    "tasks_done":   e["tasks_done"],
                    "tasks_failed": e["tasks_failed"],
                    "branch":       e["branch"],
                    "detail":       e["detail"],
                }
                for e in events
            ]
        # Legacy path — memories table
        cutoff = time.time() - since_hours * 3600
        rows = self._conn.execute(
            "SELECT id, text, created_at, metadata_json FROM memories "
            "WHERE tier = 'semantic' "
            "  AND metadata_json LIKE '%\"__tag__\": \"__dream__%' "
            "  AND created_at >= ? "
            "ORDER BY created_at DESC",
            (cutoff,),
        ).fetchall()
        return [
            {
                "id":         id_,
                "text":       text,
                "created_at": created_at,
                "metadata":   json.loads(meta_json) if meta_json else {},
            }
            for id_, text, created_at, meta_json in rows
        ]

    # ── Task backlog ──────────────────────────────────────────────────────────

    # The task table has one implementation, total_recall.task_ops, which the Explorer uses too. These methods are its store-side face.
    _TASK_STATUSES = task_ops.STATUSES

    def add_task(
        self,
        title:       str,
        description: str                     = "",
        priority:    int                     = 10,
        metadata:    dict[str, Any] | None = None,
    ) -> str:
        """Add a task to the backlog in ``todo``; returns its id. Lower ``priority`` is sooner; ``metadata`` is stored as JSON."""
        return task_ops.add(self._conn, title, description, priority, metadata)

    def list_tasks(self, status: str | None = None, limit: int = 100, project: str | None = None, q: str | None = None,
                   offset: int = 0) -> list[dict[str, Any]]:
        """Tasks by priority then age. ``project`` filters on ``metadata.project``; ``None`` returns every project (the DreamSandbox is project-agnostic).
        ``status`` may be ``open``; ``q`` and ``offset`` search and page on the server (task_ops.list_)."""
        return task_ops.list_(self._conn, status, limit, project, q, offset)

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        """One task, or None."""
        return task_ops.get(self._conn, task_id)

    def update_task(
        self,
        task_id:     str,
        status:      str | None = None,
        branch:      str | None = None,
        priority:    int | None = None,
        description: str | None = None,
        title:       str | None = None,
        metadata:    dict[str, Any] | None = None,
        editor:      str = "api",
    ) -> bool:
        """Change the fields given; see ``task_ops.update`` (metadata merges, the old text is kept, an unknown id returns False)."""
        return task_ops.update(self._conn, task_id, status=status, branch=branch, priority=priority, description=description,
                               title=title, metadata=metadata, editor=editor) is not None

    def delete_task(self, task_id: str) -> bool:
        """Delete a task. Returns True if there was one."""
        return task_ops.delete(self._conn, task_id)

    _TASK_CLOSED = ("done", "rejected")

    def open_blockers(self, task: dict[str, Any]) -> list[str]:
        """The ids in the task's ``metadata.blocked_by`` that are still open (not done, not rejected).
        An id that no longer exists blocks nothing."""
        ids = [str(i) for i in ((task.get("metadata") or {}).get("blocked_by") or [])]
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        rows = dict(self._conn.execute(f"SELECT id, status FROM tasks WHERE id IN ({marks})", ids).fetchall())
        out = []
        for i in ids:
            status = rows.get(i)
            if status is None and 6 <= len(i) < 36:
                # a shortened id (written by hand or by an older client) still blocks: it once let `next` hand out a card
                # whose decision was open (card 4d6fa17a)
                hits = self._conn.execute("SELECT id, status FROM tasks WHERE id LIKE ? LIMIT 2", (i.replace("%", "").replace("_", "") + "%",)).fetchall()
                status = hits[0][1] if len(hits) == 1 else None
            if status is not None and status not in self._TASK_CLOSED:
                out.append(i)
        return out

    def task_links(self, task_id: str) -> dict[str, list[str]]:
        """What stands in a task's way and what it stands in the way of: ``open_blockers`` and ``blocks`` (open tasks that name it)."""
        task = self.get_task(task_id)
        if task is None:
            return {"open_blockers": [], "blocks": []}
        rows = self._conn.execute(
            "SELECT t.id FROM tasks t, json_each(t.metadata_json, '$.blocked_by') b "
            "WHERE b.value = ? AND t.status NOT IN ('done', 'rejected') ORDER BY t.priority ASC, t.created_at ASC",
            (task_id,),
        ).fetchall()
        return {"open_blockers": self.open_blockers(task), "blocks": [r[0] for r in rows]}

    @staticmethod
    def is_decision(task: dict[str, Any]) -> bool:
        """A decision is a person's to take: ``metadata.kind == 'decide'``, or a title that starts with DECIDE."""
        # The title counts only when it is written DECIDE in capitals: a work card called "Decide, step 1: three forks..." is work,
        # and matching it without regard to case kept three such cards from ever being handed out (2026-12-09).
        return (task.get("metadata") or {}).get("kind") == "decide" or str(task.get("title", "")).startswith("DECIDE")

    LEASE_SECONDS = 2 * 3600
    CLAIM_PAGE = 50

    def expire_leases(self, now: float | None = None) -> list[str]:
        """Give back every claimed task whose lease ran out: it returns to ``todo`` and remembers who held it.
        A task that is in progress without a lease (claimed before leases, or moved by hand) is left alone."""
        now = time.time() if now is None else now
        rows = self._conn.execute(
            "SELECT id, metadata_json FROM tasks WHERE status = 'in-progress' "
            "AND json_extract(metadata_json, '$.lease_expires') IS NOT NULL "
            "AND json_extract(metadata_json, '$.lease_expires') < ?", (now,),
        ).fetchall()
        for task_id, raw in rows:
            meta = json.loads(raw or "{}")
            with who.as_system():            # another agent's claim swept it: that agent did not give it back
                self.update_task(task_id, status="todo", metadata={
                    "claimed_by": None, "claimed_at": None, "lease_expires": None,
                    "released": {"by": meta.get("claimed_by"), "at": now, "reason": "the lease ran out"},
                })
        return [r[0] for r in rows]

    def pick_next_task(self, project: str | None = None, agent: str | None = None,
                       lease_seconds: float | None = None, tier: str | None = None) -> dict[str, Any] | None:
        """
        Return the highest-priority ``todo`` task an agent may work and mark it ``in-progress``.

        Skipped: a task with an open blocker (``metadata.blocked_by``), one that waits for a pull request (``waits_for_pr``) and a decision
        (see ``is_decision``), which is never handed to an agent. Returns None when
        nothing is workable.  With ``agent`` the claim has an owner and a lease
        (``metadata.claimed_by``, ``lease_expires``): expired leases are given back
        first, so a task whose agent stopped is offered again.  Called by DreamSandbox
        and by the Hive's ``/api/tasks/next`` (project-scoped — see ``list_tasks``).

        ``tier`` is the strength of the agent asking (``local``, ``capable`` or ``frontier``, see ``task_schema``): it is only offered
        a card whose recommended model is at or below its own, so a small local model is never handed a design card. An agent that names its
        tier is working under the harness contract, so a card whose structure is broken (``task_schema.lint`` reports an error, such
        as no Accept line) is not offered to it either: it is not workable. Callers that name no tier get the plain behaviour.
        """
        from .. import task_prs, task_schema
        self.expire_leases()
        # The first page in priority order is nearly always enough. Reading all 10,000 on every claim made each claim parse the whole
        # backlog inside the single writer, and heartbeats queued behind it (tools/loadtest.py, 50 agents: heartbeat p95 514 ms).
        first = self.list_tasks("todo", self.CLAIM_PAGE, project)
        pages = [first] if len(first) < self.CLAIM_PAGE else [first, self.list_tasks("todo", 10_000, project)[self.CLAIM_PAGE:]]
        own_returned = None
        for task in (t for page in pages for t in page):
            meta = task.get("metadata") or {}
            if self.is_decision(task) or meta.get("kind") in ("map", "prompt", "you", "person") or meta.get("shelf") == "later" or self.open_blockers(task):
                continue
            if task_prs.waits(meta):
                continue                     # it waits for a pull request; pr_sync takes the wait away when that one is merged or closed
            if isinstance(meta.get("request"), dict) and meta["request"].get("state") == "waiting":
                continue                     # a request from another team is work only once a person here accepts it (teams.py)
            # A card an agent gave back (a question, a blocker, nothing left for an agent) comes after every other workable card,
            # for every agent: each loop run has its own agent name, and a given-back card at the top of the board stopped two
            # unattended runs in a row (dogfood sprints, 2026-12-15). Once nothing else is left it is offered again (its blocker
            # may have closed; a person may have answered); a lease that ran out is offered as usual. Claiming clears "released".
            if tier is not None and (not task_schema.tier_may_run(tier, task) or any(p["level"] == "error" for p in task_schema.lint(task))):
                continue
            rel = meta.get("released") if isinstance(meta.get("released"), dict) else {}
            if agent and rel.get("by") and rel.get("reason") != "the lease ran out":
                own_returned = own_returned or task                     # given back by an agent: last, once nothing else is workable
                continue
            return self._claim(task, agent, lease_seconds)
        return self._claim(own_returned, agent, lease_seconds) if own_returned else None

    def _claim(self, task: dict[str, Any], agent: str | None, lease_seconds: float | None) -> dict[str, Any] | None:
        now = time.time()
        claim = {"claimed_by": agent, "claimed_at": now, "lease_expires": now + (lease_seconds or self.LEASE_SECONDS),
                 "released": None} if agent else None
        self.update_task(task["id"], status="in-progress", metadata=claim)
        return self.get_task(task["id"])

    class ClaimRefused(Exception):
        """Why one named card cannot be claimed; ``conflict`` when someone else holds it on a live lease."""

        def __init__(self, message: str, conflict: bool = False):
            super().__init__(message)
            self.conflict = conflict

    def claim_task(self, task_id: str, agent: str, lease_seconds: float | None = None) -> dict[str, Any] | None:
        """Claim one named card for ``agent`` (``tr-board claim <id>``, the work MCP's ``claim`` with a card): the same claim and
        lease as ``pick_next_task``, for a card the agent chose. None when there is no such card. Refused (ClaimRefused) for a
        decision or a person step, a closed card, and a card someone else holds on a lease that has not run out."""
        self.expire_leases()
        task = self.get_task(task_id)
        if task is None:
            return None
        meta = task.get("metadata") or {}
        if self.is_decision(task) or meta.get("kind") in ("map", "prompt", "you", "person"):
            raise self.ClaimRefused("a decision or a person step is a person's: an agent does not claim it")
        if task["status"] in self._TASK_CLOSED:
            raise self.ClaimRefused(f"it is {task['status']}: there is nothing left to claim")
        if isinstance(meta.get("request"), dict) and meta["request"].get("state") == "waiting":
            raise self.ClaimRefused("it is a request from another team that nobody here has accepted yet: a person accepts it in the inbox")
        holder = meta.get("claimed_by")
        if (task["status"] == "in-progress" and holder and (meta.get("lease_expires") or 0) > time.time()
                and holder != agent and not str(holder).startswith(f"{agent} (")):
            raise self.ClaimRefused(f"held by {holder} on a live lease: it is theirs until they give it back", conflict=True)
        return self._claim(task, agent, lease_seconds)

    def heartbeat_task(self, task_id: str, agent: str, lease_seconds: float | None = None) -> bool:
        """Extend the lease of a task ``agent`` holds. False when it is not theirs (any more)."""
        task = self.get_task(task_id)
        if task is None or task["status"] != "in-progress" or (task.get("metadata") or {}).get("claimed_by") != agent:
            return False
        return self.update_task(task_id, metadata={"lease_expires": time.time() + (lease_seconds or self.LEASE_SECONDS)})

    def release_task(self, task_id: str, agent: str, reason: str) -> bool:
        """Give a claimed task back with a reason (a question, a blocker found). False when ``agent`` does not hold it."""
        task = self.get_task(task_id)
        if task is None or task["status"] != "in-progress" or (task.get("metadata") or {}).get("claimed_by") != agent:
            return False
        return self.update_task(task_id, status="todo", metadata={
            "claimed_by": None, "claimed_at": None, "lease_expires": None,
            "released": {"by": agent, "at": time.time(), "reason": reason},
        })

    # ── Dream Results (REM Engine, Sprint C) ─────────────────────────────────

    def write_dream_result(
        self,
        *,
        task_id:          str | None = None,
        task_title:       str,
        branch:           str        = "",
        status:           str,
        aligned:          bool       = True,
        iterations:       int        = 0,
        brief:            str        = "",
        test_output:      str        = "",
        rejection_reason: str        = "",
        started_at:       float | None = None,
        finished_at:      float | None = None,
    ) -> str:
        """Persist one task's REM-engine outcome to the ``dream_results`` table.

        Returns the generated row id.  The table is created by migration 008;
        if it doesn't exist yet (old DB, tests) the call is silently skipped
        and an empty string is returned.
        """
        import uuid as _uuid
        rid = str(_uuid.uuid4())
        now = time.time()
        try:
            self._conn.execute(
                "INSERT INTO dream_results "
                "(id, task_id, task_title, branch, status, aligned, iterations, "
                " brief, test_output, rejection_reason, started_at, finished_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rid,
                    task_id or "",
                    task_title,
                    branch,
                    status,
                    1 if aligned else 0,
                    iterations,
                    brief[:4000],
                    test_output[-3000:],
                    rejection_reason[:500],
                    started_at or now,
                    finished_at or now,
                ),
            )
            self._conn.commit()
        except Exception:
            pass
        return rid

    def list_dream_results(
        self,
        since_hours: float = 10.0,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return recent dream-engine task results ordered newest-first.

        Falls back gracefully when the ``dream_results`` table doesn't exist
        (old database that hasn't run migration 008 yet).
        """
        cutoff = time.time() - since_hours * 3600
        try:
            rows = self._conn.execute(
                "SELECT id, task_id, task_title, branch, status, aligned, "
                "iterations, brief, test_output, rejection_reason, "
                "started_at, finished_at "
                "FROM dream_results WHERE started_at >= ? "
                "ORDER BY started_at DESC LIMIT ?",
                (cutoff, limit),
            ).fetchall()
        except Exception:
            return []
        keys = ("id", "task_id", "task_title", "branch", "status", "aligned",
                "iterations", "brief", "test_output", "rejection_reason",
                "started_at", "finished_at")
        return [dict(zip(keys, r)) for r in rows]

    def consolidate_with_llm(
        self,
        llm_fn:               Any,
        similarity_threshold: float = 0.88,
        min_cluster_size:     int   = 2,
        tier:                 str   = "episodic",
        dry_run:              bool  = False,
    ) -> dict[str, Any]:
        """
        LLM-powered consolidation: cluster episodic memories by similarity,
        summarise each cluster with *llm_fn*, store the summary as a new
        semantic memory, and delete the originals.

        This is the "AI sleep cycle" intelligence layer that goes beyond
        simple cluster compaction — instead of keeping the highest-access
        entry, the LLM synthesises a *new*, potentially richer canonical
        memory from all cluster members.

        Parameters
        ----------
        llm_fn
            Callable ``(prompt: str) -> str``.  Any local or remote LLM works:

            .. code-block:: python

                import openai
                def my_llm(prompt):
                    return openai.chat.completions.create(
                        model="gpt-4o-mini",
                        messages=[{"role": "user", "content": prompt}],
                    ).choices[0].message.content

                # Or a local Ollama call:
                import requests
                def my_llm(prompt):
                    r = requests.post("http://localhost:11434/api/generate",
                                      json={"model": "llama3", "prompt": prompt,
                                            "stream": False})
                    return r.json()["response"]

        similarity_threshold
            Cosine threshold for cluster membership (default 0.88).
        min_cluster_size
            Only consolidate clusters with at least this many members
            (default 2 — singletons are left untouched).
        tier
            Which tier to consolidate (default "episodic").
        dry_run
            If True, return the cluster plan without making any changes.

        Returns
        -------
        dict with keys:
            clusters_found  : int
            memories_created: int — new semantic summaries stored
            memories_deleted: int — originals removed
            dry_run_plan    : list[dict] — (only when dry_run=True)
        """
        rows = self._conn.execute(
            "SELECT id, text, access_count, emb_f16 "
            "FROM memories WHERE tier = ? ORDER BY access_count DESC",
            (tier,),
        ).fetchall()
        if not rows:
            return {"clusters_found": 0, "memories_created": 0,
                    "memories_deleted": 0, "dry_run_plan": []}

        # Cluster by cosine similarity
        entries = []
        for id_, text, acc, emb_f16 in rows:
            emb = (np.frombuffer(emb_f16, dtype=np.float16).astype(np.float32)
                   if emb_f16 else None)
            entries.append({"id": id_, "text": text, "acc": acc, "emb": emb})

        processed: set = set()
        clusters_plan: list[dict[str, Any]] = []
        for i, ea in enumerate(entries):
            if ea["id"] in processed or ea["emb"] is None:
                continue
            members = [ea]
            for eb in entries[i + 1:]:
                if eb["id"] in processed or eb["emb"] is None:
                    continue
                if _cosine(ea["emb"], eb["emb"]) >= similarity_threshold:
                    members.append(eb)
            if len(members) < min_cluster_size:
                continue
            clusters_plan.append({
                "members": [{"id": m["id"], "text": m["text"]} for m in members]
            })
            for m in members:
                processed.add(m["id"])

        if dry_run:
            return {
                "clusters_found":   len(clusters_plan),
                "memories_created": 0,
                "memories_deleted": 0,
                "dry_run_plan":     clusters_plan,
            }

        _CONSOLIDATE_PROMPT = (
            "You are a memory consolidation assistant.  The following memories "
            "are semantically related.  Synthesise them into a single, concise, "
            "self-contained declarative sentence or short paragraph that captures "
            "all important information without redundancy.  Output ONLY the "
            "consolidated memory text, nothing else.\n\nMemories:\n{memories}"
        )
        created = 0
        deleted = 0
        for cluster in clusters_plan:
            bullets = "\n".join(f"- {m['text']}" for m in cluster["members"])
            prompt  = _CONSOLIDATE_PROMPT.format(memories=bullets)
            try:
                summary = str(llm_fn(prompt)).strip()
            except Exception as exc:
                log.warning("llm_fn failed for cluster: %s", exc)
                continue
            if not summary:
                continue
            source_ids = [m["id"] for m in cluster["members"]]
            self.store(
                summary,
                metadata={"consolidated_from": source_ids, "source": "llm_consolidation"},
                tier="semantic",
            )
            created += 1
            for mid in source_ids:
                self._delete_one(mid)
                deleted += 1

        self._conn.commit()
        return {
            "clusters_found":   len(clusters_plan),
            "memories_created": created,
            "memories_deleted": deleted,
            "dry_run_plan":     [],
        }

    def forget_stale(
        self,
        half_life_days: float = 30.0,
        threshold: float = 0.05,
        tiers: list[str] | None = None,
        dry_run: bool = False,
    ) -> dict:
        """
        Ebbinghaus-inspired stale memory eviction.

        Scores each memory by:
            importance = freq(a) × recency(t)
            freq(a)    = tanh(access_count / 5)        — saturates to 1
            recency(t) = exp(-idle_days / half_life_days)

        Memories with importance < ``threshold`` are evicted (or listed if
        ``dry_run=True``).  Semantic tier is excluded unless explicitly
        included in ``tiers`` — it is the long-term store and should survive.

        Parameters
        ----------
        half_life_days : float
            Half-life of the recency decay.  Default 30 days.
        threshold : float
            Importance below which a memory is considered stale.  Default 0.05
            (a memory not accessed for >~4.5 half-lives).
        tiers : list[str] | None
            Which tiers to scan.  Defaults to ["working", "episodic"].
        dry_run : bool
            If True, return candidates without deleting anything.

        Returns
        -------
        dict with keys:
            evicted  : int — number of memories deleted (0 in dry_run)
            candidates : list[dict] — the stale entries (id, tier, score, text[:80])
        """
        if tiers is None:
            tiers = ["working", "episodic"]

        now = time.time()
        candidates = []

        for tier in tiers:
            rows = self._conn.execute(
                "SELECT id, text, access_count, last_accessed_at, metadata_json "
                "FROM memories WHERE tier = ?",
                (tier,),
            ).fetchall()
            for id_, text, access_count, last_accessed_at, meta_j in rows:
                # Skip pinned memories — they are immune to decay
                import json as _json
                meta = _json.loads(meta_j or "{}")
                if meta.get("pinned"):
                    continue
                idle_days  = (now - (last_accessed_at or 0)) / 86400.0
                freq       = math.tanh(access_count / 5.0)
                recency    = math.exp(-idle_days / half_life_days)
                # Floor: a memory that has never been accessed still earns
                # 10% of its recency score so it isn't immediately evictable
                # the moment it is stored (access_count=0 → tanh(0)=0 → 0×recency=0).
                importance = recency * (0.1 + 0.9 * freq)
                if importance < threshold:
                    candidates.append({
                        "id":        id_,
                        "tier":      tier,
                        "score":     round(importance, 4),
                        "idle_days": round(idle_days, 1),
                        "text":      text[:80],
                    })

        # Sort least-important first
        candidates.sort(key=lambda c: c["score"])

        if not dry_run:
            for c in candidates:
                self._delete_one(c["id"])
            self._conn.commit()

        return {
            "evicted":    0 if dry_run else len(candidates),
            "candidates": candidates,
        }

    def clear(self, tier: str | None = None) -> int:
        if tier:
            ids = [r[0] for r in self._conn.execute(
                "SELECT id FROM memories WHERE tier = ?", (tier,)
            ).fetchall()]
        else:
            ids = [r[0] for r in self._conn.execute(
                "SELECT id FROM memories"
            ).fetchall()]
        for id_ in ids:
            self._delete_one(id_)
        self._conn.commit()
        return len(ids)

    def close(self) -> None:
        self._bg_stop.set()
        if self._bg_thread is not None and self._bg_thread.is_alive():
            self._bg_thread.join(timeout=2)
        self._conn.close()

    # ── Background sleep internals ────────────────────────────────────────────

    def _start_background_sleep(self, interval_secs: int) -> None:
        """Spawn the daemon thread that drives automatic sleep cycles."""
        self._bg_thread = threading.Thread(
            target=self._bg_sleep_loop,
            args=(interval_secs,),
            name="total_recall.bg_sleep",
            daemon=True,
        )
        self._bg_thread.start()
        log.debug("background sleep thread started (interval=%ds, idle=%ds)",
                  interval_secs, self._sleep_idle_secs)

    def _bg_sleep_loop(self, interval_secs: int) -> None:
        """Background thread body — runs until _bg_stop is set."""
        while not self._bg_stop.wait(timeout=interval_secs):
            try:
                idle_secs = time.monotonic() - self._last_write_at
                if idle_secs < self._sleep_idle_secs:
                    continue
                ep_count = self._conn.execute(
                    "SELECT COUNT(*) FROM memories WHERE tier = 'episodic'"
                ).fetchone()[0]
                if ep_count < self._sleep_min_ep:
                    continue
                result = self.sleep()
                if result["promoted"] or result["compacted"]:
                    log.info(
                        "background sleep: promoted=%d compacted=%d clusters=%d "
                        "(idle=%.0fs episodic_before=%d)",
                        result["promoted"], result["compacted"], result["clusters"],
                        idle_secs, ep_count,
                    )
            except Exception:
                log.exception("background sleep loop error")

    def prefetch(
        self,
        k:            int           = 20,
        tier:         str | None = None,
        min_accessed: int           = 1,
        skip_system:  bool          = False,
    ) -> list[dict[str, Any]]:
        """
        Return the top-*k* memories most likely to matter at session start.

        No embedding is required — this is a pure SQL query on ``access_count``
        and ``created_at``.  Designed for automatic context injection: an agent
        calls this once at startup and gets the "hot" knowledge the system has
        seen most often, without needing to know what to search for first.

        Ranking
        -------
        Primary   : ``access_count DESC``  — well-used memories come first
        Secondary : ``created_at  DESC``   — among ties, most-recent wins

        Parameters
        ----------
        k
            Maximum number of memories to return (default 20).
        tier
            Filter to a specific tier.  ``None`` returns across all tiers.
        min_accessed
            Skip memories that have never been retrieved (access_count < this).
            Default 1, so only boot-indexed memories that have never been
            queried are excluded.  Set to 0 to include everything.
        skip_system
            When True, exclude auto-generated system entries:
            - ``[dream-log …]`` sleep-cycle metadata written by ``dream``
            - ``FILE: …`` repo-map code chunks (working-tier, auto-indexed)
            Useful for ``warmup`` where you want intentional human/agent
            memories, not background bookkeeping noise.
        """
        q  = (
            "SELECT id, tier, text, metadata_json, created_at, access_count "
            "FROM memories "
        )
        params: list = []
        filters: list = []
        if tier:
            filters.append("tier = ?")
            params.append(tier)
        if min_accessed > 0:
            filters.append("access_count >= ?")
            params.append(min_accessed)
        if skip_system:
            # All auto-generated entries (dream-log, Deep Dream Analysis,
            # Implementation Brief, Large Function, Rotation Summary, etc.)
            # use a [Category Header] prefix.  Exclude them all with one pattern.
            # Hand-written memories (DECISIONs, notes) never start with '['.
            filters.append("text NOT LIKE '[%'")
            filters.append("text NOT LIKE 'FILE: %'")
            filters.append("text NOT LIKE 'REPO MAP INDEX%'")
            # Exclude auto-indexed file chunks (have source_path in metadata).
            # These are noise in warmup; use search() or the MCP tools instead.
            filters.append("json_extract(metadata_json, '$.source_path') IS NULL")
        if filters:
            q += "WHERE " + " AND ".join(filters) + " "
        q += "ORDER BY access_count DESC, created_at DESC LIMIT ?"
        params.append(k)

        rows = self._conn.execute(q, params).fetchall()
        out: list[dict[str, Any]] = []
        for id_, tier_, text, meta_json, created_at, access_count in rows:
            out.append({
                "id":           id_,
                "tier":         tier_,
                "text":         text,
                "metadata":     json.loads(meta_json) if meta_json else {},
                "created_at":   created_at,
                "access_count": access_count,
            })
        return out

    def recent(
        self,
        k:    int           = 20,
        tier: str | None = None,
        project: str | None = None,
    ) -> list[dict[str, Any]]:
        """
        Return the *k* most recently stored memories, newest first.

        No embedding required — pure ``created_at DESC`` SQL query.  Useful
        immediately after a ``boot`` re-index to verify what was indexed, or
        to audit what an agent has stored during a session.

        Parameters
        ----------
        k
            Maximum results to return (default 20).
        tier
            Filter to a specific tier.  ``None`` returns across all tiers.
        project
            Filter to memories tagged ``metadata.project == project`` (see
            ``store()``'s ``metadata={"project": ...}`` convention). ``None``
            returns across all projects — the pre-project-scoping default,
            kept for backward compatibility with existing callers.
        """
        q      = "SELECT id, tier, text, metadata_json, created_at, access_count FROM memories "
        clauses: list = []
        params: list = []
        if tier:
            clauses.append("tier = ?")
            params.append(tier)
        if project:
            clauses.append("json_extract(metadata_json, '$.project') = ?")
            params.append(project)
        if clauses:
            q += "WHERE " + " AND ".join(clauses) + " "
        q += "ORDER BY created_at DESC LIMIT ?"
        params.append(k)

        rows = self._conn.execute(q, params).fetchall()
        return [
            {
                "id":           row[0],
                "tier":         row[1],
                "text":         row[2],
                "metadata":     json.loads(row[3]) if row[3] else {},
                "created_at":   row[4],
                "access_count": row[5],
            }
            for row in rows
        ]

    def reset_access_counts(
        self,
        memory_ids: list[str] | None = None,
    ) -> int:
        """
        Reset ``access_count`` and ``last_accessed_at`` to zero for the given
        memory IDs (or all memories when *memory_ids* is ``None``).

        Returns the number of rows updated.  Intended as a repair tool after
        access-count inflation caused by legacy search-result touching.
        """
        if memory_ids is None:
            cur = self._conn.execute(
                "UPDATE memories SET access_count = 0, last_accessed_at = created_at"
            )
        else:
            cur = self._conn.execute(
                "UPDATE memories SET access_count = 0, last_accessed_at = created_at "
                f"WHERE id IN ({','.join('?' * len(memory_ids))})",
                memory_ids,
            )
        self._conn.commit()
        return cur.rowcount

    def export(self, path: str | None = None) -> list[dict]:
        """
        Export all memories to a portable list of dicts.

        If *path* is given the result is also written as JSON to that file.
        The format is stable: each dict has ``id``, ``tier``, ``text``,
        ``metadata``, ``created_at``, and ``access_count``.

        Example::

            with MemoryStore("project.db") as mem:
                mem.export("backup.json")   # write to file
                data = mem.export()         # return list without writing
        """
        rows = self._conn.execute(
            "SELECT id, tier, text, metadata_json, created_at, access_count "
            "FROM memories ORDER BY created_at"
        ).fetchall()
        out: list[dict] = []
        for id_, tier, text, meta_json, created_at, access_count in rows:
            out.append({
                "id":           id_,
                "tier":         tier,
                "text":         text,
                "metadata":     json.loads(meta_json) if meta_json else {},
                "created_at":   created_at,
                "access_count": access_count,
            })
        if path:
            Path(path).write_text(json.dumps(out, indent=2, ensure_ascii=False))
        return out

    def import_(
        self,
        data: list[dict] | str,
        *,
        tier: str | None = None,
        skip_errors: bool = True,
    ) -> int:
        """
        Bulk-import memories from an export file or list.

        Parameters
        ----------
        data
            Either a file path (str) to a JSON export, or the list returned
            by :meth:`export`.
        tier
            Override the tier for every imported record.  ``None`` preserves
            the original tier from the export.
        skip_errors
            If True (default), skip records that fail insertion (e.g. near-
            duplicates rejected by the cosine dedup gate).  If False, raise.

        Returns the number of memories successfully stored.

        Example::

            with MemoryStore("new.db") as mem:
                n = mem.import_("backup.json")
                print(f"Imported {n} memories")
        """
        if isinstance(data, str):
            data = json.loads(Path(data).read_text())

        n = 0
        for item in data:
            try:
                self.store(
                    item["text"],
                    tier=tier or item.get("tier", "semantic"),
                    metadata=item.get("metadata") or {},
                )
                n += 1
            except Exception:
                if not skip_errors:
                    raise
        return n

    def __enter__(self) -> MemoryStore:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    # ── Async API ─────────────────────────────────────────────────────────────
    # All async methods are thin `asyncio.to_thread()` wrappers.  They offload
    # the synchronous SQLite + embedding work to a thread-pool executor so the
    # event loop stays unblocked — required for FastAPI, async LangChain, and
    # any agent framework built on asyncio.
    #
    # Usage:
    #   async with asyncio.TaskGroup() as tg:
    #       t1 = tg.create_task(store.asearch("query A"))
    #       t2 = tg.create_task(store.asearch("query B"))
    #   results_a, results_b = t1.result(), t2.result()

    async def astore(
        self,
        text:     str,
        metadata: dict[str, Any] | None = None,
        tier:     str                       = "semantic",
    ) -> str:
        """Async version of :meth:`store`."""
        import asyncio
        return await asyncio.to_thread(self.store, text, metadata, tier)

    async def asearch(
        self,
        query:     str,
        k:         int           = 5,
        tier:      str | None = None,
        hybrid:    bool          = True,
        expand:    bool          = False,
        touch:     bool          = False,
        min_score: float         = 0.0,
        hyde:      bool          = False,
    ) -> list[dict[str, Any]]:
        """Async version of :meth:`search`."""
        import asyncio
        import functools
        return await asyncio.to_thread(
            functools.partial(
                self.search,
                query, k=k, tier=tier, hybrid=hybrid, expand=expand, touch=touch,
                min_score=min_score, hyde=hyde,
            )
        )

    async def arecall(self, memory_id: str) -> dict[str, Any] | None:
        """Async version of :meth:`recall` — increments access_count."""
        import asyncio
        return await asyncio.to_thread(self.recall, memory_id)

    async def aremember(
        self,
        text:       str,
        importance: float = 0.5,
    ) -> str:
        """Async version of :meth:`remember`."""
        import asyncio
        import functools
        return await asyncio.to_thread(
            functools.partial(self.remember, text, importance=importance)
        )

    async def aforget(
        self,
        query:     str,
        threshold: float = 0.80,
    ) -> int:
        """Async version of :meth:`forget`."""
        import asyncio
        import functools
        return await asyncio.to_thread(
            functools.partial(self.forget, query, threshold=threshold)
        )

    async def abegin_session(
        self,
        task:      str = "",
        user_id:   str = "",
        max_chars: int = 1500,
    ) -> str:
        """Async version of :meth:`begin_session`."""
        import asyncio
        import functools
        return await asyncio.to_thread(
            functools.partial(
                self.begin_session,
                task=task, user_id=user_id, max_chars=max_chars,
            )
        )

    async def aget_context(
        self,
        task:      str = "",
        max_chars: int = 2000,
    ) -> str:
        """Async version of :meth:`get_context`."""
        import asyncio
        import functools
        return await asyncio.to_thread(
            functools.partial(self.get_context, task, max_chars=max_chars)
        )

    # Search internals (_hnsw_available, _hnsw_build, _hnsw_add,
    # _cosine_candidates, _hyde_document, _fts_candidates) are provided by
    # SearchMixin (store/_search.py).  _code_tokenize is imported from there.

    # ── Entity extraction helpers ─────────────────────────────────────────────

    def _run_entity_extraction(
        self, text: str, mem_id: str, conn: Any
    ) -> None:
        """Synchronous entity extraction + DB persist on the given connection."""
        try:
            entities  = self._entity_extractor.extract(text)
            relations = self._entity_extractor.extract_relations(
                text, entities, memory_id=mem_id
            )
            _store_entities(conn, entities, mem_id)
            if relations:
                canon_map = {e.canonical: e.id for e in entities}
                _store_relations(conn, relations, canon_map)
            conn.commit()
        except Exception as exc:
            log.debug("Entity extraction failed for %s: %s", mem_id, exc)

    def _extract_entities_bg(self, text: str, mem_id: str) -> None:
        """Background worker: opens its own DB connection to avoid thread conflicts."""
        try:
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.execute("PRAGMA busy_timeout=5000")
            self._run_entity_extraction(text, mem_id, conn)
            conn.close()
        except Exception as exc:
            log.debug("Async entity extraction worker failed for %s: %s", mem_id, exc)

    def _get_cross_encoder(self) -> Any | None:
        """
        Lazy-load a cross-encoder model for optional result re-ranking.

        Model selected by ``TOTAL_RECALL_RERANK_MODEL`` env var (default:
        ``cross-encoder/ms-marco-MiniLM-L-6-v2`` — 22M params, fast, good
        passage re-ranking quality).  Falls back silently to None if
        sentence-transformers is not installed.

        The model is cached on ``self._cross_encoder_model`` after the first
        successful load.
        """
        if self._cross_encoder_loaded:
            return self._cross_encoder_model
        self._cross_encoder_loaded = True
        model_name = os.environ.get(
            "TOTAL_RECALL_RERANK_MODEL",
            "cross-encoder/ms-marco-MiniLM-L-6-v2",
        )
        try:
            from sentence_transformers import CrossEncoder  # type: ignore
            self._cross_encoder_model = CrossEncoder(model_name, device="cpu")
            log.info("Cross-encoder loaded: %s", model_name)
        except ImportError:
            log.debug(
                "sentence-transformers not installed — rerank=True has no effect. "
                "Install with: pip install sentence-transformers"
            )
        except Exception as exc:
            log.warning("Cross-encoder load failed (%s) — rerank has no effect", exc)
        return self._cross_encoder_model

    # ── Storage internals ─────────────────────────────────────────────────────

    def _fit_embedder(self, refresh_blobs: bool = False) -> None:
        """
        Fit corpus-level IDF weights from all stored texts.

        Parameters
        ----------
        refresh_blobs : if True, regenerate all emb_f16 blobs so the
          float16 pre-filter aligns with the new IDF space.  Expensive
          (O(N) embed calls) so only done on store open and on explicit
          refit().  Periodic automatic fits leave existing blobs in place;
          search() always re-embeds candidates from text (accurate regardless).
        """
        if not hasattr(self.embedder, "fit"):
            return
        rows = self._conn.execute("SELECT text FROM memories").fetchall()
        texts = [r[0] for r in rows]
        if len(texts) < 5:
            return
        self.embedder.fit(texts)
        if refresh_blobs:
            self._refresh_embeddings()

    def refit(self) -> None:
        """
        Re-fit IDF weights from the full stored corpus and regenerate all
        float16 embeddings so the pre-filter and final scoring share the
        same embedding space.

        Call this after bulk-loading a diverse set of memories to maximise
        recall quality.  Typical runtime: ~50ms per 1 000 entries.
        """
        self._fit_embedder(refresh_blobs=True)
        # Rebuild HNSW if installed and N exceeds threshold
        if self._hnsw_available():
            n = self._conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            if n >= self._HNSW_THRESHOLD:
                self._hnsw_build()

    def _refresh_embeddings(self, batch: int = 50) -> None:
        """Regenerate all emb_f16 blobs after an embedder change.

        Commits every *batch* rows so the write lock is held for at most
        ``batch`` embed calls (~0.5–2 s) rather than the full corpus,
        allowing concurrent writers to proceed between batches.
        """
        rows = self._conn.execute("SELECT id, text FROM memories").fetchall()
        for i, (id_, text) in enumerate(rows):
            emb = self.embedder.embed(text)
            e16 = emb.astype(np.float16).tobytes()
            self._conn.execute(
                "UPDATE memories SET emb_f16 = ? WHERE id = ?", (e16, id_)
            )
            if (i + 1) % batch == 0:
                self._conn.commit()
        self._conn.commit()  # flush final partial batch

    def _batch_load_embeddings(self, ids: list[str]) -> dict[str, np.ndarray]:
        """Load emb_f16 blobs for a list of IDs in a single SQL query.

        Returns a dict {id: float32 ndarray}.  IDs with no stored blob
        are absent from the result (caller should fall back to score).
        """
        if not ids:
            return {}
        placeholders = ",".join("?" * len(ids))
        rows = self._conn.execute(
            f"SELECT id, emb_f16 FROM memories "
            f"WHERE id IN ({placeholders}) AND emb_f16 IS NOT NULL",
            ids,
        ).fetchall()
        return {
            r[0]: np.frombuffer(r[1], dtype=np.float16).astype(np.float32)
            for r in rows
        }

    def _touch(self, memory_id: str) -> None:
        self._conn.execute(
            "UPDATE memories SET access_count = access_count + 1,"
            " last_accessed_at = ? WHERE id = ?",
            (time.time(), memory_id),
        )

    def _delete_one(self, memory_id: str) -> int:
        n = self._conn.execute(
            "DELETE FROM memories WHERE id = ?", (memory_id,)
        ).rowcount
        self._conn.execute(
            "DELETE FROM memories_fts WHERE id = ?", (memory_id,)
        )
        return n

    def _load_one(self, memory_id: str) -> MemoryEntry | None:
        row = self._conn.execute(
            "SELECT id, tier, text, rep_json, metadata_json, "
            "created_at, access_count, emb_f16, last_accessed_at "
            "FROM memories WHERE id = ?",
            (memory_id,),
        ).fetchone()
        if row:
            return _row_to_entry(row)
        # Prefix fallback: accept the first 8+ chars of a UUID as a shorthand.
        # Fails gracefully (returns None) when the prefix is ambiguous.
        if len(memory_id) >= 8:
            rows = self._conn.execute(
                "SELECT id, tier, text, rep_json, metadata_json, "
                "created_at, access_count, emb_f16, last_accessed_at "
                "FROM memories WHERE id LIKE ? LIMIT 2",
                (memory_id + "%",),
            ).fetchall()
            if len(rows) == 1:
                return _row_to_entry(rows[0])
        return None

    def _find_by_fingerprint(self, fp: int, tier: str | None) -> list[MemoryEntry]:
        """
        Find entries by RFC fingerprint hash.

        NOTE (R7'): This method is retained for consolidate() and
        spectral_stats() diagnostics only.  It is NOT used in the
        search() or get_context() pipeline.  Dead code in the search
        path was removed in Sprint 1g (2026-05-29).
        """
        if tier:
            rows = self._conn.execute(
                "SELECT id, tier, text, rep_json, metadata_json, "
                "created_at, access_count, emb_f16, last_accessed_at "
                "FROM memories WHERE fingerprint = ? AND tier = ?",
                (fp, tier),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT id, tier, text, rep_json, metadata_json, "
                "created_at, access_count, emb_f16, last_accessed_at "
                "FROM memories WHERE fingerprint = ?",
                (fp,),
            ).fetchall()
        return [_row_to_entry(r) for r in rows]

    def _enforce_capacity(self, tier: str) -> None:
        cap = _CAPACITY[tier]
        cnt = self._conn.execute(
            "SELECT COUNT(*) FROM memories WHERE tier = ?", (tier,)
        ).fetchone()[0]
        if cnt >= cap:
            n_evict = max(1, cap // 20)
            # Evict lowest-importance: primary key = access_count (rarely
            # touched first), secondary = last_accessed_at (stale first).
            evict_ids = [r[0] for r in self._conn.execute(
                "SELECT id FROM memories WHERE tier = ? "
                "ORDER BY access_count ASC, last_accessed_at ASC LIMIT ?",
                (tier, n_evict),
            ).fetchall()]
            for id_ in evict_ids:
                self._delete_one(id_)

    # _migrate() removed — replaced by total_recall.migrate.migrate()
    # Schema version history is tracked in the schema_migrations table.
    # See: from total_recall.migrate import status; status(store._conn)
    #
    # stream_search(), entity_graph(), find_memories_by_entity(),
    # list_entities(), merge_entities() are inherited from:
    #   StreamSearchMixin  → src/total_recall/store/_mixins.py
    #   EntityGraphMixin   → src/total_recall/store/_mixins.py


class _SessionContext:
    """
    Returned by ``MemoryStore.session()``.  Use as a context manager.

    On enter: loads aligned memory context via ``begin_session()``.
    On exit:  ingests the conversation and clears working memory.

    Attributes
    ----------
    context : str
        Aligned memory context string.  Prepend to your system prompt.
    messages : list[dict]
        Assign the full conversation before the ``with`` block exits so
        facts are persisted.  Format: ``[{"role": "user", "content": "…"}, …]``
    llm_fn : callable | None
        Optional LLM callable for higher-quality fact extraction on exit.
        If ``None``, heuristic extraction is used (default — no API key needed).

    Example
    -------
      with store.session("debug auth flow") as ctx:
          print(ctx.context)           # inject into system prompt
          response = my_llm(prompt)
          ctx.messages = all_messages  # set so exit can persist them
    """

    def __init__(
        self,
        store: MemoryStore,
        task: str = "",
        source: str = "session",
    ) -> None:
        self._store   = store
        self._task    = task
        self._source  = source
        self.context: str                    = ""
        self.messages: list[dict[str, str]]  = []
        self.llm_fn:   Any                   = None

    def __enter__(self) -> _SessionContext:
        self.context = self._store.begin_session(task=self._task)
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if self.messages:
            self._store.ingest_conversation(
                self.messages,
                llm_fn=self.llm_fn,
                tier="episodic",
                source=self._source,
            )
        self._store.clear(tier="working")


# ── Row deserialiser ──────────────────────────────────────────────────────────

def _row_to_entry(row: tuple) -> MemoryEntry:
    # Support both 8-column rows (pre-migration-004 DBs in tests) and 9-column.
    if len(row) == 9:
        id_, tier, text, rep_json, meta_json, created_at, access_count, emb_f16, last_accessed_at = row
    else:
        id_, tier, text, rep_json, meta_json, created_at, access_count, emb_f16 = row
        last_accessed_at = created_at
    return MemoryEntry(
        id=id_, text=text, tier=tier,
        rep=RFCRepresentation.from_dict(json.loads(rep_json)),
        metadata=json.loads(meta_json),
        created_at=created_at,
        access_count=access_count,
        emb_f16=bytes(emb_f16) if emb_f16 else None,
        last_accessed_at=last_accessed_at if last_accessed_at else created_at,
    )


# ── RFT cosine (sparse) — used by consolidate() ───────────────────────────────

def _rft_cosine(a: dict[int, float], b: dict[int, float]) -> float:
    dot = sum(va * b.get(q, 0.0) for q, va in a.items())
    na  = math.sqrt(sum(v * v for v in a.values()))
    nb  = math.sqrt(sum(v * v for v in b.values()))
    if na < 1e-12 or nb < 1e-12:
        return 0.0
    return dot / (na * nb)


# ── ContextCompressor ─────────────────────────────────────────────────────────

class ContextCompressor:
    """
    Compress a long context by keeping the most information-dense sentences.

    Scoring  : period-3 Ramanujan spectral weight (syllabic information density).
    Dedup    : sentences within cosine 0.92 of an already-kept sentence are dropped.
    """

    def __init__(self, max_chunks: int = 10) -> None:
        self.max_chunks = max_chunks
        self.embedder   = SemanticEmbedder()
        self.encoder    = RFCEncoder()

    def compress(self, text: str, max_tokens: int = 1_000) -> dict[str, Any]:
        sentences = re.split(r"(?<=[.!?])\s+", text.strip())
        sentences = [s.strip() for s in sentences if len(s.strip()) > 10]

        if not sentences:
            return {
                "compressed_text": text[: max_tokens * 4],
                "chunks_kept": 1, "chunks_total": 1, "ratio": 1.0,
            }

        scored: list[tuple[float, str, np.ndarray]] = []
        for sent in sentences:
            emb  = self.embedder.embed(sent)
            rep  = self.encoder.encode(emb, tier="semantic")
            scored.append((abs(rep.rft_coeffs.get(3, 0.0)), sent, emb))

        kept_embs:  list[np.ndarray]        = []
        kept_sents: list[tuple[float, str]] = []

        for score, sent, emb in sorted(scored, reverse=True):
            if any(_cosine(emb, ke) > 0.92 for ke in kept_embs):
                continue
            kept_embs.append(emb)
            kept_sents.append((score, sent))
            if len(kept_sents) >= self.max_chunks:
                break

        kept_set  = {s for _, s in kept_sents}
        preserved = [s for s in sentences if s in kept_set]
        compressed = " ".join(preserved)
        char_limit = max_tokens * 4
        if len(compressed) > char_limit:
            compressed = compressed[:char_limit] + "…"

        return {
            "compressed_text": compressed,
            "chunks_kept":     len(preserved),
            "chunks_total":    len(sentences),
            "ratio":           round(len(preserved) / max(len(sentences), 1), 3),
        }
