"""
total_recall/server.py — MCP server implementation
=================================================
Exposes 26 tools to any MCP-compatible AI agent via JSON-RPC over stdio.

Simple API (start here)
-----------------------
  remember             Store a memory — auto-selects tier by importance
  ask                  Find relevant memories, return plain text list
  get_context          Get formatted context string for prompt injection
  begin_session        Inject aligned context at conversation start
  end_session          Persist learnings and clear working memory

Full-control tools
------------------
  store_memory         Store with explicit tier control
  search_memories      Hybrid semantic+keyword+RRF search, full result dicts
  recall_memory        Full recall of a specific memory by ID
  update_memory        Replace an existing memory's text in-place
  delete_memory        Delete a specific memory by ID
  find_conflicts       Find memories that may conflict with a new fact
  consolidate_memories Deduplicate near-identical entries
  compress_context     Shrink a long conversation context

Session & lifecycle tools
--------------------------
  get_session_context  Most-accessed memories (no embedding, instant)
  sleep_consolidate    Promote episodic→semantic and compact duplicates
  forget_stale         Ebbinghaus decay eviction of low-importance memories
  ingest_conversation  Extract + store facts from a conversation (heuristic)

File & codebase tools
---------------------
  store_file           Ingest a text file as searchable chunks
  store_directory      Ingest an entire directory tree
  get_repo_map         Compact Python symbol map of a project directory
  log_file_access      Record a file access event (telemetry for prefetch)
  get_prefetch_candidates  Return files likely needed next (co-occurrence)

Stats & diagnostics
--------------------
  get_memory_stats     Usage per tier

Task backlog (DreamSandbox)
---------------------------
  add_task             Queue an autonomous coding task
  list_tasks           List tasks by status
  update_task          Move tasks through the lifecycle

Configuration (environment variables)
--------------------------------------
  TOTAL_RECALL_DB       path to SQLite database (default: ~/.total_recall.db)
  TOTAL_RECALL_MODEL    sentence-transformers model name (default: all-MiniLM-L6-v2)
  TOTAL_RECALL_TEMPORAL ramanujan (default) | frecency | off
  TOTAL_RECALL_BG_SLEEP 1 = enable background sleep/consolidation thread
  TOTAL_RECALL_WORKING_CAP override working-tier capacity (default 2000)
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from ._telemetry import trace as _trace
from .store import ContextCompressor, MemoryStore

# ── Singletons ────────────────────────────────────────────────────────────────

_DB_PATH     = os.environ.get("TOTAL_RECALL_DB", str(Path.home() / ".total_recall.db"))
# Set TOTAL_RECALL_BG_SLEEP=1 to enable the background consolidation thread.
_BG_SLEEP    = os.environ.get("TOTAL_RECALL_BG_SLEEP", "0") not in ("0", "", "false", "no")
_store:      MemoryStore | None        = None
_compressor: ContextCompressor | None = None


def _get_store() -> MemoryStore:
    global _store
    if _store is None:
        _store = MemoryStore(_DB_PATH, background_sleep=_BG_SLEEP)
    return _store


def _get_compressor() -> ContextCompressor:
    global _compressor
    if _compressor is None:
        _compressor = ContextCompressor(max_chunks=10)
    return _compressor


# ── Tool definitions ──────────────────────────────────────────────────────────

_TOOLS: list[types.Tool] = [
    # ── Simple API tools (prefer these) ──────────────────────────────────
    types.Tool(
        name="remember",
        description=(
            "Store a memory. Tier is selected automatically based on importance:\n"
            "  importance ≥ 0.8 → semantic (permanent long-term, 17× compression, 100k cap)\n"
            "  importance ≥ 0.4 OR text ≤ 400 chars → episodic (session facts, 2× compression, 10k cap)\n"
            "  otherwise → working (volatile scratchpad, no compression, 2k cap)\n"
            "Use importance=0.9 for critical facts you always want to remember, "
            "importance=0.5 for useful context, importance=0.1 for scratch notes.\n"
            "Deduplicates automatically (cosine ≥ 0.90 → returns existing ID). Returns memory UUID."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "text":       {"type": "string", "description": "Text to remember."},
                "importance": {"type": "number", "default": 0.5, "minimum": 0.0, "maximum": 1.0,
                               "description": "0=background fact, 0.5=useful, 0.9=critical"},
            },
            "required": ["text"],
        },
    ),
    types.Tool(
        name="ask",
        description=(
            "Find the n most relevant stored memories. Returns plain text strings "
            "(no IDs, no metadata). Use this for simple recall. "
            "Uses hybrid float16-cosine + FTS5 keyword search. "
            "Applies a minimum score floor of 0.20 to suppress low-quality keyword-only matches."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "What to remember."},
                "n":        {"type": "integer", "default": 5, "minimum": 1, "maximum": 20},
            },
            "required": ["question"],
        },
    ),
    types.Tool(
        name="get_context",
        description=(
            "Return a formatted block of relevant memories for system-prompt injection. "
            "Call at session start with a description of the current task. "
            "Format: '[tier] memory text\\n[tier] memory text…'. "
            "Example: get_context('working on RFC compression and DUST research')"
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "task":      {"type": "string", "description": "Current task or situation description."},
                "max_chars": {"type": "integer", "default": 2000, "minimum": 200, "maximum": 8000},
            },
            "required": ["task"],
        },
    ),
    # ── Full-control tools ────────────────────────────────────────────────
    types.Tool(
        name="store_memory",
        description=(
            "Compress and store a text memory in the RFC agentic memory store. "
            "Returns the memory ID (UUID). Automatically deduplicates near-identical entries. "
            "Use tier='semantic' for facts/knowledge (17× compression, lossy), "
            "'episodic' (default) for conversation history, "
            "'working' for current-session short-term context (no compression)."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "text":     {"type": "string", "description": "Text to store."},
                "metadata": {"type": "object", "description": "Optional key-value metadata.", "default": {}},
                "tier":     {"type": "string", "enum": ["working", "episodic", "semantic"], "default": "episodic"},
            },
            "required": ["text"],
        },
    ),
    types.Tool(
        name="store_memories_batch",
        description=(
            "Store multiple memories in a single database transaction. "
            "Much faster than calling store_memory in a loop: all inserts share one BEGIN/COMMIT, "
            "minimising SQLite write-lock time. "
            "Each item can be a plain string or an object with 'text', 'tier', 'metadata', 'importance' keys. "
            "Returns a list of memory IDs (or empty strings for items that failed validation). "
            "Ideal for bulk ingestion, importer scripts, or multi-agent scenarios."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "description": "List of memories to store. Each item is a string or an object with 'text' (required), 'tier', 'metadata', 'importance'.",
                    "items": {
                        "oneOf": [
                            {"type": "string"},
                            {
                                "type": "object",
                                "properties": {
                                    "text":       {"type": "string"},
                                    "tier":       {"type": "string", "enum": ["working", "episodic", "semantic"]},
                                    "metadata":   {"type": "object"},
                                    "importance": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                                },
                                "required": ["text"],
                            },
                        ],
                    },
                },
                "tier": {
                    "type": "string",
                    "enum": ["working", "episodic", "semantic"],
                    "default": "episodic",
                    "description": "Default tier for string items.",
                },
            },
            "required": ["items"],
        },
    ),
    types.Tool(
        name="search_memories",
        description=(
            "Hybrid semantic + keyword search. Returns full result dicts with id, score, tier, metadata.\n"
            "Pipeline: float16 cosine (stage 1) + FTS5 BM25 keyword (stage 2) + re-rank.\n"
            "Fusion modes:\n"
            "  rrf=false (default): FTS5 hits get a flat +15% score lift.\n"
            "  rrf=true: Reciprocal Rank Fusion — rank-normalised, robust to scale differences.\n"
            "Query expansion:\n"
            "  expand=true: PRF — blends top-3 initial hits into the query vector. +10–15 pp recall.\n"
            "  hyde=true:   HyDE — generates a hypothetical answer doc, blends with query. "
            "+8–15 pp on factual/code queries with mismatched question/answer vocabulary.\n"
            "For simple text recall use the 'ask' tool instead."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "query":  {"type": "string", "description": "Search query."},
                "k":      {"type": "integer", "default": 5, "minimum": 1, "maximum": 50},
                "tier":   {"type": "string", "enum": ["working", "episodic", "semantic"],
                           "description": "Restrict search to one tier (optional)."},
                "expand": {
                    "type": "boolean",
                    "default": False,
                    "description": "PRF query expansion. +10–15 pp recall on generic queries at ~3× embed cost.",
                },
                "rrf": {
                    "type": "boolean",
                    "default": False,
                    "description": "Use Reciprocal Rank Fusion instead of flat score bonus. More robust for mixed queries.",
                },
                "hyde": {
                    "type": "boolean",
                    "default": False,
                    "description": (
                        "HyDE query expansion. Generates a hypothetical answer document, "
                        "embeds it, and blends 50/50 with the query embedding. "
                        "Best for factual and code queries where question/answer vocabulary differs. "
                        "Uses TOTAL_RECALL_LLM_URL if set; otherwise uses a deterministic template."
                    ),
                },
            },
            "required": ["query"],
        },
    ),
    types.Tool(
        name="recall_memory",
        description=(
            "Retrieve a specific memory by its ID, including decoded embedding, "
            "compression ratio, dominant Ramanujan period, and access count."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "memory_id": {"type": "string", "description": "UUID of the memory to recall."},
            },
            "required": ["memory_id"],
        },
    ),
    types.Tool(
        name="compress_context",
        description=(
            "Compress a long conversation context to fit in a limited token window. "
            "Keeps the most information-dense sentences (ranked by period-3 Ramanujan "
            "spectral weight = syllabic information density). Returns compressed text "
            "and statistics."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "text":       {"type": "string", "description": "Long context text to compress."},
                "max_tokens": {"type": "integer", "default": 1000, "minimum": 100, "maximum": 8000},
            },
            "required": ["text"],
        },
    ),
    types.Tool(
        name="consolidate_memories",
        description=(
            "Merge near-duplicate memories to free storage. Two entries are merged "
            "when their cosine similarity exceeds the threshold. Returns count of "
            "entries deleted."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "similarity_threshold": {
                    "type": "number", "default": 0.90,
                    "minimum": 0.5, "maximum": 1.0,
                },
            },
        },
    ),
    types.Tool(
        name="get_memory_stats",
        description="Get memory usage statistics (count, capacity, fill %) per tier.",
        inputSchema={"type": "object", "properties": {}},
    ),
    types.Tool(
        name="find_conflicts",
        description=(
            "Find stored memories that may conflict with a new fact before storing it. "
            "Returns memories with cosine similarity ≥ threshold to the new text. "
            "Use this before store_memory when updating a fact that may already exist. "
            "Workflow: find_conflicts(new_fact) → if conflicts found, call update_memory "
            "with conflicts[0]['id'] and the corrected text, or call delete_memory to remove the stale entry."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "text":      {"type": "string", "description": "The new fact you want to store."},
                "threshold": {"type": "number", "default": 0.65, "minimum": 0.5, "maximum": 1.0,
                              "description": "Similarity cutoff. 0.65 catches rephrased duplicates after RFC compression (raw cosine scores compress into 0.50–0.85 range)."},
                "tier":      {"type": "string", "enum": ["working", "episodic", "semantic"],
                              "description": "Restrict search to one tier (optional)."},
            },
            "required": ["text"],
        },
    ),
    types.Tool(
        name="update_memory",
        description=(
            "Replace an existing memory's text in-place and re-embed it. "
            "Use after find_conflicts to overwrite a stale fact with the corrected version. "
            "Workflow: find_conflicts(new_fact) → update_memory(conflicts[0]['id'], new_fact). "
            "Returns the memory ID and updated compression stats."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "memory_id": {"type": "string", "description": "UUID of the memory to update."},
                "new_text":  {"type": "string", "description": "Replacement text."},
            },
            "required": ["memory_id", "new_text"],
        },
    ),
    types.Tool(
        name="delete_memory",
        description=(
            "Delete a specific memory by its UUID. "
            "Use to remove outdated, incorrect, or unwanted entries. "
            "Returns whether the deletion succeeded."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "memory_id": {"type": "string", "description": "UUID of the memory to delete."},
            },
            "required": ["memory_id"],
        },
    ),
    types.Tool(
        name="ingest_conversation",
        description=(
            "Extract memorable facts from a conversation using heuristic sentence extraction "
            "and store them. Identifies factual statements from the message history. "
            "For higher-quality LLM-powered extraction, use the Python API directly: "
            "store.ingest_conversation(messages, llm_fn=your_llm). "
            "Returns the list of stored memory IDs. "
            "Call this at the end of each session for cross-session continuity."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "messages": {
                    "type": "array",
                    "description": "Conversation messages as [{role, content}, ...]",
                    "items": {
                        "type": "object",
                        "properties": {
                            "role":    {"type": "string"},
                            "content": {"type": "string"},
                        },
                    },
                },
                "extraction_prompt_override": {
                    "type": "string",
                    "description": "Optional: replace the default extraction prompt.",
                },
                "tier":   {"type": "string", "enum": ["episodic", "semantic"], "default": "episodic"},
                "source": {"type": "string", "description": "Optional session tag for metadata."},
            },
            "required": ["messages"],
        },
    ),
    types.Tool(
        name="get_session_context",
        description=(
            "Return the most frequently-accessed memories to orient the agent at session start.\n\n"
            "Call this ONCE at the beginning of a new conversation to inject hot context "
            "without knowing what to search for.  No embedding is needed — results are "
            "ranked purely by access_count so this returns instantly.\n\n"
            "The returned 'context_block' field is a ready-to-paste string suitable for "
            "prepending to a system prompt.\n\n"
            "Use search_memories() for targeted retrieval once you know what you need; "
            "use get_session_context() when you don't yet know what you need."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "k": {
                    "type": "integer",
                    "description": "Maximum number of memories to return (default 20).",
                    "default": 20,
                },
                "tier": {
                    "type": "string",
                    "enum": ["working", "episodic", "semantic"],
                    "description": "Filter to a specific tier (default: all tiers).",
                },
                "min_accessed": {
                    "type": "integer",
                    "description": "Skip memories accessed fewer than this many times (default 1).",
                    "default": 1,
                },
            },
        },
    ),
    types.Tool(
        name="begin_session",
        description=(
            "Return aligned memory context for injection at conversation start.\n\n"
            "Combines two lanes:\n"
            "  1. Frequency lane — most-accessed memories (no model load, instant).\n"
            "  2. Semantic lane  — memories matching the task description.\n\n"
            "Call this at the VERY START of every session and prepend the returned "
            "'context' string to your system prompt.  This gives the agent continuity "
            "across conversation resets without any manual bookkeeping.\n\n"
            "If you know the current task, pass it as 'task' for better context alignment."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": "Short description of what this session is about.",
                },
                "user_id": {
                    "type": "string",
                    "description": "Optional user identifier for personalised context.",
                },
                "max_chars": {
                    "type": "integer",
                    "description": "Max characters in the returned context string (default 1500).",
                    "default": 1500,
                },
            },
        },
    ),
    types.Tool(
        name="end_session",
        description=(
            "Persist learnings from this session and clear working memory.\n\n"
            "Pass the full conversation message list.  If an LLM extraction function "
            "is not available (MCP context), a heuristic extractor is used instead.\n\n"
            "Call this at the END of every conversation.  The stored facts will "
            "surface in begin_session() next time."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "messages": {
                    "type": "array",
                    "description": "Conversation messages as [{role, content}, ...]",
                    "items": {
                        "type": "object",
                        "properties": {
                            "role":    {"type": "string"},
                            "content": {"type": "string"},
                        },
                    },
                },
                "source": {
                    "type": "string",
                    "description": "Optional session label stored in metadata.",
                },
            },
            "required": ["messages"],
        },
    ),
    types.Tool(
        name="sleep_consolidate",
        description=(
            "Run the heuristic sleep cycle — episodic → semantic consolidation.\n\n"
            "Two passes:\n"
            "  1. Graduated promotion: frequently-accessed episodic memories are "
            "promoted to semantic (they've proven their value).\n"
            "  2. Cluster compaction: near-duplicate episodic memories are clustered "
            "by cosine similarity; the best survivor in each cluster is promoted to "
            "semantic and the rest are deleted with provenance logged.\n\n"
            "No LLM required.  Safe to call at any time.  Typical use: call once "
            "at the end of a long working session, or schedule nightly.\n\n"
            "Returns counts: promoted, compacted, clusters."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "similarity_threshold": {
                    "type": "number",
                    "description": "Cosine similarity above which two episodic memories are considered duplicates (default 0.88).",
                    "default": 0.88,
                },
                "min_accessed": {
                    "type": "integer",
                    "description": "Episodic memories accessed >= this many times are promoted unconditionally (default 3).",
                    "default": 3,
                },
            },
        },
    ),    types.Tool(
        name="forget_stale",
        description=(
            "Ebbinghaus decay eviction: score all working/episodic memories by\n"
            "  importance = exp(-idle_days/half_life) × (0.1 + 0.9 × tanh(access_count/5))\n"
            "and delete those below the threshold.\n"
            "The 0.1 floor prevents brand-new memories (access_count=0) from being\n"
            "immediately evicted — they decay naturally over half_life days.\n\n"
            "The semantic tier is excluded by default (it is the long-term store).\n"
            "Use dry_run=true to preview what would be evicted without deleting anything.\n\n"
            "Typical use: call at the start of a fresh session to evict short-lived\n"
            "working-tier context from the previous session."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "half_life_days": {
                    "type": "number",
                    "description": "Recency half-life in days (default 30).",
                    "default": 30.0,
                },
                "threshold": {
                    "type": "number",
                    "description": "Importance below which a memory is evicted (default 0.05).",
                    "default": 0.05,
                },
                "tiers": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["working", "episodic", "semantic"]},
                    "description": "Tiers to scan (default: ['working', 'episodic']).",
                },
                "dry_run": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, return candidates without deleting.",
                },
            },
        },
    ),
    # ── Task backlog tools ────────────────────────────────────────────────────
    types.Tool(
        name="add_task",
        description=(
            "Add a task to the autonomous backlog.  The DreamSandbox picks 'todo' tasks\n"
            "during idle cycles, drafts code on a git branch, and moves the task to\n"
            "'needs-review' for human approval.\n\n"
            "Returns: {task_id, title, status}"
        ),
        inputSchema={
            "type": "object",
            "required": ["title"],
            "properties": {
                "title":       {"type": "string", "description": "Short task label."},
                "description": {"type": "string", "description": "Full task spec passed to the LLM during execution.", "default": ""},
                "priority":    {"type": "integer", "description": "Lower = higher priority (default 10).", "default": 10},
            },
        },
    ),
    types.Tool(
        name="list_tasks",
        description=(
            "List tasks from the backlog, optionally filtered by status.\n\n"
            "Statuses: todo | in-progress | needs-review | done | rejected\n"
            "Returns: list of {id, title, description, status, priority, branch, created_at}"
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["todo", "in-progress", "needs-review", "done", "rejected"],
                    "description": "Filter by status.  Omit to return all tasks.",
                },
                "limit": {"type": "integer", "default": 50, "description": "Max tasks to return."},
            },
        },
    ),
    types.Tool(
        name="update_task",
        description=(
            "Update a task's status, branch, priority, or description.\n\n"
            "Use this to move tasks through the lifecycle:\n"
            "  todo → in-progress → needs-review → done\n"
            "Or mark them rejected.  Returns {updated: bool}."
        ),
        inputSchema={
            "type": "object",
            "required": ["task_id"],
            "properties": {
                "task_id":     {"type": "string", "description": "Task UUID."},
                "status":      {"type": "string", "enum": ["todo", "in-progress", "needs-review", "done", "rejected"]},
                "branch":      {"type": "string", "description": "Git branch created for this task."},
                "priority":    {"type": "integer"},
                "description": {"type": "string"},
            },
        },
    ),
    types.Tool(
        name="log_file_access",
        description=(
            "Record that the agent has read or written a file during this session.\n\n"
            "Call this whenever you open, read, or modify a source file so that\n"
            "the memory store can learn which files co-occur in the same workflow.\n"
            "This data feeds get_prefetch_candidates() and, after 14 days, the\n"
            "temporal Ramanujan scorer.\n\n"
            "Returns: {logged: true, path, ts}"
        ),
        inputSchema={
            "type": "object",
            "required": ["path"],
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute or repo-relative path of the accessed file.",
                },
                "session_id": {
                    "type": "string",
                    "description": "Optional session tag for grouping (e.g. a conversation UUID).",
                    "default": "",
                },
            },
        },
    ),
    types.Tool(
        name="get_prefetch_candidates",
        description=(
            "Return files likely to be needed in the current session, ranked by\n"
            "recent co-occurrence with already-accessed files.\n\n"
            "Algorithm: count how often each unseen file appeared in the same\n"
            "session as any file already accessed this session.  Rank by that\n"
            "co-occurrence count, then by overall recency.\n\n"
            "On day 0 (no data yet) this returns the globally most-recently-\n"
            "accessed files as a sensible fallback.\n\n"
            "Returns: [{path, co_occurrences, last_seen_ts}, ...]"
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Current session tag (same value passed to log_file_access).",
                    "default": "",
                },
                "k": {
                    "type": "integer",
                    "description": "Maximum candidates to return (default 10).",
                    "default": 10,
                },
                "lookback_days": {
                    "type": "number",
                    "description": "Only consider access history within this many days (default 30).",
                    "default": 30.0,
                },
            },
        },
    ),
    types.Tool(
        name="get_repo_map",
        description=(
            "Return a compact outline of a project directory: one entry per file\n"
            "with top-level Python symbol signatures (functions, classes, methods)\n"
            "or a text header for non-Python files.\n\n"
            "If a fresh map is already cached in working memory (built within\n"
            "`max_age_minutes`), it is returned from the store.  Otherwise the\n"
            "directory is walked on-the-fly and the result is stored for reuse.\n\n"
            "Returns: {files: [{path, entry}, ...], source: 'cache'|'fresh', root: str}"
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "root": {
                    "type": "string",
                    "description": "Root directory to map (default: current working directory).",
                    "default": "",
                },
                "max_age_minutes": {
                    "type": "number",
                    "description": "Serve cached map if it is newer than this many minutes (default 60).",
                    "default": 60.0,
                },
                "k": {
                    "type": "integer",
                    "description": "Max file entries to return (default 100).",
                    "default": 100,
                },
            },
        },
    ),
    types.Tool(
        name="store_file",
        description=(
            "Ingest a text file into memory as searchable chunks.  "
            "Each chunk is embedded and indexed for semantic + keyword search.  "
            "Use this to make the contents of a file retrievable via get_context "
            "or search_memories.  The source file path is stored in chunk metadata."
        ),
        inputSchema={
            "type": "object",
            "required": ["path"],
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Absolute or relative path to the file to ingest.",
                },
                "tier": {
                    "type": "string",
                    "enum": ["working", "episodic", "semantic"],
                    "description": "Memory tier (default: semantic).",
                    "default": "semantic",
                },
                "chunk_size": {
                    "type": "integer",
                    "description": "Characters per chunk (default: 400).",
                    "default": 400,
                },
                "overlap": {
                    "type": "integer",
                    "description": "Overlap characters between adjacent chunks (default: 80).",
                    "default": 80,
                },
            },
        },
    ),
    types.Tool(
        name="store_directory",
        description=(
            "Ingest all matching files in a directory tree into memory.  "
            "Walks the directory recursively and stores each file as overlapping "
            "searchable chunks.  Use to index an entire codebase or doc tree.  "
            "Hidden files and files > max_file_bytes are skipped automatically."
        ),
        inputSchema={
            "type": "object",
            "required": ["root"],
            "properties": {
                "root": {
                    "type": "string",
                    "description": "Root directory to walk.",
                },
                "extensions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "File extensions to include, e.g. [\".py\", \".md\"]. Omit for all text files.",
                },
                "tier": {
                    "type": "string",
                    "enum": ["working", "episodic", "semantic"],
                    "description": "Memory tier for all chunks (default: semantic).",
                    "default": "semantic",
                },
                "chunk_size": {
                    "type": "integer",
                    "description": "Characters per chunk (default: 400).",
                    "default": 400,
                },
                "max_file_bytes": {
                    "type": "integer",
                    "description": "Skip files larger than this many bytes (default: 1000000 = 1 MB).",
                    "default": 1000000,
                },
            },
        },
    ),
    # ── Entity graph tools ──────────────────────────────────────────────────
    types.Tool(
        name="get_entity_graph",
        description=(
            "Return the entity knowledge graph extracted from stored memories.\n\n"
            "Entities are named concepts, people, orgs, technologies, code symbols,\n"
            "and versions found in memory text.  The graph shows what is related to\n"
            "what, with relationship types like USES, DEPENDS_ON, CREATED, IS_A.\n\n"
            "Returns: {entities: [{id, name, type, mentions}], "
            "relations: [{from, relation, to, confidence}], total_entities: int}"
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "entity_name": {
                    "type": "string",
                    "description": "Focus on this entity and its neighbours (default: return top entities).",
                    "default": "",
                },
                "depth": {
                    "type": "integer",
                    "description": "Traversal depth (1 = direct neighbours, 2 = two hops, default 1).",
                    "default": 1,
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum entities to return (default 100).",
                    "default": 100,
                },
            },
        },
    ),
    types.Tool(
        name="find_memories_by_entity",
        description=(
            "Find all memories that mention a specific named entity.\n\n"
            "Useful for answering questions like 'what do I know about Python' or\n"
            "'what memories mention Alice'.\n\n"
            "Returns: list of {id, text, tier, score, created_at}"
        ),
        inputSchema={
            "type": "object",
            "required": ["entity_name"],
            "properties": {
                "entity_name": {
                    "type": "string",
                    "description": "Name or canonical form of the entity to look up.",
                },
                "k": {
                    "type": "integer",
                    "description": "Maximum memories to return (default 20).",
                    "default": 20,
                },
            },
        },
    ),
    types.Tool(
        name="list_entities",
        description=(
            "List named entities extracted from stored memories, ordered by\n"
            "mention frequency.\n\n"
            "Use this to explore what concepts, people, technologies, and code\n"
            "symbols appear most frequently across your memory store.\n\n"
            "Returns: list of {id, name, type, mention_count, canonical}"
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "entity_type": {
                    "type": "string",
                    "enum": ["PERSON", "ORG", "LOCATION", "CODE", "TECH", "VERSION", "TEMPORAL", "CONCEPT", "UNKNOWN"],
                    "description": "Filter to one entity type (default: all types).",
                },
                "min_mentions": {
                    "type": "integer",
                    "description": "Only return entities mentioned at least this many times (default 1).",
                    "default": 1,
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum entities to return (default 100).",
                    "default": 100,
                },
            },
        },
    ),
    types.Tool(
        name="merge_entities",
        description=(
            "Merge two entity nodes in the knowledge graph.\n\n"
            "Use when the same real-world entity has been extracted under two names\n"
            "(e.g. 'Python' and 'python').  The entity with more mentions is kept;\n"
            "all links and relations from the other are re-pointed to the winner.\n\n"
            "Returns: {winner_id, merged_id, winner_name, mention_count}"
        ),
        inputSchema={
            "type": "object",
            "required": ["entity_id_a", "entity_id_b"],
            "properties": {
                "entity_id_a": {
                    "type": "string",
                    "description": "ID of the first entity.",
                },
                "entity_id_b": {
                    "type": "string",
                    "description": "ID of the second entity.",
                },
            },
        },
    ),
]  # end _TOOLS


app = Server("total-recall")


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return _TOOLS


@app.call_tool()
async def call_tool(
    name: str, arguments: dict[str, Any] | None
) -> list[types.TextContent]:
    args = arguments or {}
    with _trace(name, args) as _span:
        result = _dispatch(name, args)
    return [types.TextContent(type="text", text=json.dumps(result, indent=2))]


# ── Dispatch ──────────────────────────────────────────────────────────────────

def _dispatch(name: str, args: dict) -> dict:
    try:
        if name == "remember":
            return _remember(args)
        elif name == "ask":
            return _ask(args)
        elif name == "get_context":
            return _get_context_tool(args)
        elif name == "store_memory":
            return _store_memory(args)
        elif name == "store_memories_batch":
            return _store_memories_batch(args)
        elif name == "search_memories":
            return _search_memories(args)
        elif name == "recall_memory":
            return _recall_memory(args)
        elif name == "compress_context":
            return _compress_context(args)
        elif name == "consolidate_memories":
            return _consolidate_memories(args)
        elif name == "get_memory_stats":
            return _get_stats()
        elif name == "find_conflicts":
            return _find_conflicts(args)
        elif name == "update_memory":
            return _update_memory(args)
        elif name == "delete_memory":
            return _delete_memory(args)
        elif name == "ingest_conversation":
            return _ingest_conversation(args)
        elif name == "get_session_context":
            return _get_session_context(args)
        elif name == "begin_session":
            return _begin_session(args)
        elif name == "end_session":
            return _end_session_tool(args)
        elif name == "sleep_consolidate":
            return _sleep_consolidate(args)
        elif name == "forget_stale":
            return _forget_stale(args)
        elif name == "add_task":
            return _add_task(args)
        elif name == "list_tasks":
            return _list_tasks(args)
        elif name == "update_task":
            return _update_task(args)
        elif name == "log_file_access":
            return _log_file_access(args)
        elif name == "get_prefetch_candidates":
            return _get_prefetch_candidates(args)
        elif name == "get_repo_map":
            return _get_repo_map(args)
        elif name == "store_file":
            return _store_file_tool(args)
        elif name == "store_directory":
            return _store_directory_tool(args)
        elif name == "get_entity_graph":
            return _get_entity_graph(args)
        elif name == "find_memories_by_entity":
            return _find_memories_by_entity_tool(args)
        elif name == "list_entities":
            return _list_entities_tool(args)
        elif name == "merge_entities":
            return _merge_entities_tool(args)
        else:
            return {"error": f"Unknown tool: {name}"}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc), "tool": name}


def _remember(args: dict) -> dict:
    text       = str(args.get("text", "")).strip()
    importance = float(args.get("importance", 0.5))
    if not text:
        return {"error": "text must not be empty"}
    store  = _get_store()
    mem_id = store.remember(text, importance=importance)
    entry  = store.recall(mem_id)
    return {
        "memory_id":         mem_id,
        "tier":              entry["tier"]              if entry else "?",
        "compression_ratio": entry["compression_ratio"] if entry else 1.0,
        "snr_db":            entry["snr_db"]            if entry else 0.0,
        "dominant_period":   entry["dominant_period"]   if entry else 0,
        "status":            "stored",
    }


def _ask(args: dict) -> dict:
    question = str(args.get("question", "")).strip()
    n        = int(args.get("n", 5))
    if not question:
        return {"error": "question must not be empty"}
    results = _get_store().search(question, k=n)
    texts = []
    for r in results:
        annotation = (r.get("metadata") or {}).get("annotation", "")
        text = r.get("text", "")
        if annotation:
            text = f"[HUMAN NOTE: {annotation}]\n{text}"
        texts.append(text)
    return {"question": question, "memories": texts, "count": len(texts)}


def _get_context_tool(args: dict) -> dict:
    task      = str(args.get("task", "")).strip()
    max_chars = int(args.get("max_chars", 2000))
    if not task:
        return {"error": "task must not be empty"}
    context = _get_store().get_context(task, max_chars=max_chars)
    return {"context": context, "chars": len(context)}


def _store_memory(args: dict) -> dict:
    text     = str(args.get("text", "")).strip()
    metadata = dict(args.get("metadata") or {})
    tier     = str(args.get("tier", "episodic"))

    if not text:
        return {"error": "text must not be empty"}

    store  = _get_store()
    mem_id = store.store(text, metadata=metadata, tier=tier)
    entry  = store.recall(mem_id)

    return {
        "memory_id":          mem_id,
        "tier":               tier,
        "text_preview":       text[:100] + ("…" if len(text) > 100 else ""),
        "k_rft":              entry["k_rft"]             if entry else 0,
        "k_dct":              entry["k_dct"]             if entry else 0,
        "snr_db":             entry["snr_db"]            if entry else 0,
        "compression_ratio":  entry["compression_ratio"] if entry else 1.0,
        "dominant_period":    entry["dominant_period"]   if entry else 0,
        "status":             "stored",
    }


def _store_memories_batch(args: dict) -> dict:
    items = args.get("items", [])
    tier  = str(args.get("tier", "episodic"))

    if not items:
        return {"error": "items must not be empty"}

    store = _get_store()
    ids   = store.store_batch(items, tier=tier)
    stored_count = sum(1 for i in ids if i)
    failed_count = len(ids) - stored_count

    return {
        "memory_ids":    ids,
        "stored_count":  stored_count,
        "failed_count":  failed_count,
        "status":        "batch_stored",
    }


def _search_memories(args: dict) -> dict:
    query  = str(args.get("query", "")).strip()
    k      = int(args.get("k", 5))
    tier   = args.get("tier")
    expand = bool(args.get("expand", False))
    rrf    = bool(args.get("rrf", False))
    hyde   = bool(args.get("hyde", False))

    if not query:
        return {"error": "query must not be empty"}

    store   = _get_store()
    results = store.search(
        query, k=k,
        tier=tier if isinstance(tier, str) else None,
        expand=expand,
        rrf=rrf,
        hyde=hyde,
    )
    for r in results:
        annotation = (r.get("metadata") or {}).get("annotation", "")
        if annotation:
            r["annotation"] = annotation
            r["text"] = f"[HUMAN NOTE: {annotation}]\n{r['text']}"
    return {
        "query":    query,
        "k":        k,
        "expand":   expand,
        "rrf":      rrf,
        "hyde":     hyde,
        "results":  results,
        "count":    len(results),
    }


def _recall_memory(args: dict) -> dict:
    mem_id = str(args.get("memory_id", "")).strip()
    if not mem_id:
        return {"error": "memory_id is required"}

    store  = _get_store()
    result = store.recall(mem_id)
    if result is None:
        return {"error": f"Memory not found: {mem_id}"}

    # Omit full embedding from MCP response (too verbose)
    emb  = result.pop("embedding", [])
    result["embedding_preview"] = emb[:8]
    result["embedding_dim"]     = len(emb)
    return result


def _compress_context(args: dict) -> dict:
    text       = str(args.get("text", "")).strip()
    max_tokens = int(args.get("max_tokens", 1000))

    if not text:
        return {"error": "text must not be empty"}

    return _get_compressor().compress(text, max_tokens=max_tokens)


def _consolidate_memories(args: dict) -> dict:
    threshold = float(args.get("similarity_threshold", 0.90))
    deleted   = _get_store().consolidate(similarity_threshold=threshold)
    return {"deleted": deleted, "threshold": threshold, "status": "done"}


def _get_stats() -> dict:
    return _get_store().stats()


def _find_conflicts(args: dict) -> dict:
    text      = str(args.get("text", "")).strip()
    threshold = float(args.get("threshold", 0.65))
    tier      = args.get("tier")

    if not text:
        return {"error": "text must not be empty"}

    conflicts = _get_store().find_conflicts(
        text,
        threshold=threshold,
        tier=tier if isinstance(tier, str) else None,
    )
    return {
        "text":              text,
        "threshold":         threshold,
        "conflicts":         conflicts,
        "count":             len(conflicts),
        "update_memory_id":  conflicts[0]["id"] if conflicts else None,
        "advice":    (
            "Conflicts found — call update_memory(update_memory_id, corrected_text) "
            "to overwrite the stale entry, or delete_memory(update_memory_id) to remove it."
            if conflicts else
            "No conflicts found — safe to store."
        ),
    }


def _update_memory(args: dict) -> dict:
    memory_id = str(args.get("memory_id", "")).strip()
    new_text  = str(args.get("new_text", "")).strip()
    if not memory_id:
        return {"error": "memory_id is required"}
    if not new_text:
        return {"error": "new_text must not be empty"}
    store = _get_store()
    try:
        store.update_memory(memory_id, new_text)
    except KeyError as exc:
        return {"error": str(exc)}
    entry = store.recall(memory_id)
    return {
        "memory_id":         memory_id,
        "tier":              entry["tier"]              if entry else "?",
        "compression_ratio": entry["compression_ratio"] if entry else 1.0,
        "snr_db":            entry["snr_db"]            if entry else 0.0,
        "status":            "updated",
    }


def _delete_memory(args: dict) -> dict:
    memory_id = str(args.get("memory_id", "")).strip()
    if not memory_id:
        return {"error": "memory_id is required"}
    deleted = _get_store().delete(memory_id)
    return {
        "memory_id": memory_id,
        "deleted":   deleted,
        "status":    "deleted" if deleted else "not_found",
    }


def _ingest_conversation(args: dict) -> dict:
    messages  = list(args.get("messages") or [])
    tier      = str(args.get("tier", "episodic"))
    source    = args.get("source") or "mcp_ingest"

    if not messages:
        return {"error": "messages must not be empty"}

    # The MCP server cannot call an external LLM directly.
    # Instead, we do rule-based extraction from the conversation:
    # extract lines that look like factual statements from assistant turns.
    # For LLM-powered extraction, call ingest_conversation() from Python code
    # directly with your own llm_fn.
    store = _get_store()

    facts: list[str] = []
    import re as _re
    for m in messages:
        role    = str(m.get("role", "")).lower()
        content = str(m.get("content", "")).strip()
        if not content or role == "system":
            continue
        # Heuristic: sentences > 20 chars that contain a verb and no question mark
        for sent in _re.split(r"(?<=[.!])\s+", content):
            sent = sent.strip()
            if len(sent) > 20 and "?" not in sent and any(
                w in sent.lower() for w in [
                    " is ", " are ", " was ", " has ", " have ", " will ",
                    " should ", " prefer", " need", " want", " like", " use",
                    " called", " named", " located", " works", " said",
                ]
            ):
                facts.append(sent)

    if not facts:
        return {
            "stored": [],
            "count":  0,
            "note":   "No extractable facts found. For LLM-powered extraction, "
                      "call store.ingest_conversation(messages, llm_fn=...) from Python.",
        }

    meta = {"source": source, "extracted_by": "heuristic"}
    ids  = [store.store(f, metadata=meta, tier=tier) for f in facts]
    return {
        "stored":  ids,
        "count":   len(ids),
        "facts":   facts,
        "tier":    tier,
        "note":    "Heuristic extraction. For higher quality, call store.ingest_conversation(messages, llm_fn=...) from Python.",
    }


# ── Entry point ───────────────────────────────────────────────────────────────

# ── Entry point ───────────────────────────────────────────────────────────────

def _get_session_context(args: dict) -> dict:
    k            = int(args.get("k", 20))
    tier         = args.get("tier")
    min_accessed = int(args.get("min_accessed", 1))

    store    = _get_store()
    memories = store.prefetch(
        k=k,
        tier=tier if isinstance(tier, str) else None,
        min_accessed=min_accessed,
    )
    stats = store.stats()

    # Build a ready-to-paste context block for prompt injection
    lines = [
        f"[SESSION CONTEXT — {len(memories)} most-accessed memories]",
        f"DB: {stats.get('total', 0):,} total memories "
        f"({stats.get('semantic_count', 0):,} semantic, "
        f"{stats.get('episodic_count', 0):,} episodic, "
        f"{stats.get('working_count', 0):,} working)",
        "",
    ]
    for i, m in enumerate(memories, 1):
        meta = m.get("metadata") or {}
        src  = meta.get("source", "")
        tag  = meta.get("auto_context", meta.get("label", ""))
        snippet = m["text"][:300].replace("\n", " ")
        label_parts = [f"[{i}]"]
        if src:
            label_parts.append(f" {src}")
        if tag:
            label_parts.append(f"  ⬡ {tag}")
        label_parts.append(f"  (×{m['access_count']} {m['tier']})")
        lines.append("".join(label_parts))
        lines.append(f"  {snippet}")
        lines.append("")

    return {
        "memories":      memories,
        "count":         len(memories),
        "context_block": "\n".join(lines),
        "db_stats":      stats,
    }


async def run_server() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


def _begin_session(args: dict) -> dict:
    task      = str(args.get("task", "")).strip()
    user_id   = str(args.get("user_id", "")).strip()
    max_chars = int(args.get("max_chars", 1500))
    store     = _get_store()
    context   = store.begin_session(task=task, user_id=user_id, max_chars=max_chars)
    return {
        "context":    context,
        "char_count": len(context),
        "task":       task or None,
        "note": (
            "Prepend 'context' to your system prompt for cross-session continuity."
        ),
    }


def _end_session_tool(args: dict) -> dict:
    messages = args.get("messages", [])
    source   = str(args.get("source", "mcp_end_session")).strip()
    if not messages:
        return {"error": "messages must not be empty", "stored": [], "count": 0}
    store = _get_store()
    # Inject source tag before calling end_session
    ids = store.ingest_conversation(
        messages,
        llm_fn=None,        # heuristic extraction in MCP context
        tier="episodic",
        source=source,
    )
    store.clear(tier="working")
    return {
        "stored":  ids,
        "count":   len(ids),
        "source":  source,
        "note": (
            "Heuristic extraction only.  For LLM-quality extraction, call "
            "store.end_session(messages, llm_fn=...) from Python."
        ),
    }


def _sleep_consolidate(args: dict) -> dict:
    threshold    = float(args.get("similarity_threshold", 0.88))
    min_accessed = int(args.get("min_accessed", 3))
    store        = _get_store()
    result       = store.sleep(
        similarity_threshold=threshold,
        min_accessed=min_accessed,
    )
    result["note"] = (
        f"Promoted {result['promoted']} episodic → semantic. "
        f"Compacted {result['compacted']} near-duplicates across {result['clusters']} clusters."
    )
    return result


def _forget_stale(args: dict) -> dict:
    half_life = float(args.get("half_life_days", 30.0))
    threshold = float(args.get("threshold", 0.05))
    tiers     = args.get("tiers") or None
    dry_run   = bool(args.get("dry_run", False))
    store     = _get_store()
    result    = store.forget_stale(
        half_life_days=half_life,
        threshold=threshold,
        tiers=tiers,
        dry_run=dry_run,
    )
    n = len(result["candidates"])
    result["note"] = (
        f"Would evict {n} memories." if dry_run
        else f"Evicted {result['evicted']} stale memories."
    )
    return result


def _add_task(args: dict) -> dict:
    title       = str(args.get("title", "")).strip()
    description = str(args.get("description", ""))
    priority    = int(args.get("priority", 10))
    if not title:
        return {"error": "title must not be empty"}
    store   = _get_store()
    task_id = store.add_task(title, description, priority)
    return {"task_id": task_id, "title": title, "status": "todo"}


def _list_tasks(args: dict) -> dict:
    status = args.get("status") or None
    limit  = int(args.get("limit", 50))
    store  = _get_store()
    tasks  = store.list_tasks(status=status, limit=limit)
    return {"tasks": tasks, "count": len(tasks)}


def _update_task(args: dict) -> dict:
    task_id     = str(args.get("task_id", "")).strip()
    status      = args.get("status") or None
    branch      = args.get("branch") or None
    priority    = args.get("priority")
    description = args.get("description") or None
    if not task_id:
        return {"error": "task_id must not be empty"}
    store   = _get_store()
    updated = store.update_task(task_id, status=status, branch=branch,
                                priority=priority, description=description)
    return {"updated": updated, "task_id": task_id}


# ── Sprint 1f: telemetry tools ────────────────────────────────────────────────

def _log_file_access(args: dict) -> dict:
    import time as _time
    path       = str(args.get("path", "")).strip()
    session_id = str(args.get("session_id", ""))
    if not path:
        return {"error": "path must not be empty"}
    store = _get_store()
    ts = _time.time()
    store._conn.execute(
        "INSERT INTO file_access_log(path, ts, session_id) VALUES (?, ?, ?)",
        (path, ts, session_id),
    )
    store._conn.commit()
    return {"logged": True, "path": path, "ts": ts}


def _get_prefetch_candidates(args: dict) -> dict:
    import time as _time
    session_id    = str(args.get("session_id", ""))
    k             = int(args.get("k", 10))
    lookback_days = float(args.get("lookback_days", 30.0))

    store = _get_store()
    conn  = store._conn
    cutoff = _time.time() - lookback_days * 86400.0

    # Files already seen this session
    if session_id:
        seen_rows = conn.execute(
            "SELECT DISTINCT path FROM file_access_log WHERE session_id = ?",
            (session_id,),
        ).fetchall()
    else:
        seen_rows = []
    seen_paths = {r[0] for r in seen_rows}

    if seen_paths:
        # Co-occurrence: other files from sessions that contained any seen path
        placeholders = ",".join("?" * len(seen_paths))
        sibling_sessions = conn.execute(
            f"SELECT DISTINCT session_id FROM file_access_log "
            f"WHERE path IN ({placeholders}) AND ts >= ? AND session_id != ''",
            (*seen_paths, cutoff),
        ).fetchall()
        sib_sess = [r[0] for r in sibling_sessions]

        if sib_sess:
            sp2 = ",".join("?" * len(sib_sess))
            rows = conn.execute(
                f"SELECT path, COUNT(*) AS co_occ, MAX(ts) AS last_seen "
                f"FROM file_access_log "
                f"WHERE session_id IN ({sp2}) AND ts >= ? "
                f"GROUP BY path ORDER BY co_occ DESC, last_seen DESC LIMIT ?",
                (*sib_sess, cutoff, k * 3),
            ).fetchall()
            candidates = [
                {"path": r[0], "co_occurrences": r[1], "last_seen_ts": r[2]}
                for r in rows
                if r[0] not in seen_paths
            ][:k]
            if candidates:
                return {"candidates": candidates, "source": "co_occurrence"}

    # Fallback: globally most-recent files
    rows = conn.execute(
        "SELECT path, COUNT(*) AS hits, MAX(ts) AS last_seen "
        "FROM file_access_log WHERE ts >= ? "
        "GROUP BY path ORDER BY last_seen DESC LIMIT ?",
        (cutoff, k),
    ).fetchall()
    candidates = [
        {"path": r[0], "co_occurrences": r[1], "last_seen_ts": r[2]}
        for r in rows
        if r[0] not in seen_paths
    ][:k]
    return {"candidates": candidates, "source": "recency_fallback"}


def _get_repo_map(args: dict) -> dict:
    """
    Return a compact repo map for root, using cached working-tier entries when fresh.

    Cache validity: entries have metadata tag='repo_map' and 'built_at' timestamp.
    If all entries are older than max_age_minutes, rebuild from disk.
    """
    import json as _json
    import os as _os
    import time as _time
    from pathlib import Path as _Path

    root_arg    = str(args.get("root", "") or "").strip()
    max_age_min = float(args.get("max_age_minutes", 60.0))
    k           = int(args.get("k", 100))

    root  = str(_Path(root_arg or _os.getcwd()).resolve())
    store = _get_store()
    conn  = store._conn

    # Check cache: look for any repo_map entry younger than max_age_minutes
    cutoff_ts = _time.time() - max_age_min * 60.0
    cache_check = conn.execute(
        "SELECT COUNT(*) FROM memories "
        "WHERE metadata_json LIKE '%\"tag\": \"repo_map\"%' "
        "AND metadata_json LIKE ? "
        "AND created_at >= ?",
        (f'%"root": "{root}"%', cutoff_ts),
    ).fetchone()
    cache_hit = (cache_check[0] > 0) if cache_check else False

    if not cache_hit:
        # Build fresh and store
        try:
            from total_recall.repo_map import build_repo_map as _build
            db_path = getattr(store, "_db_path", None) or getattr(store, "db_path", None)
            _build(root, db_path=db_path)
        except Exception as exc:  # noqa: BLE001
            return {"error": f"Failed to build repo map: {exc}"}

    # Retrieve file entries directly from DB (exact metadata match, no cosine needed)
    rows = conn.execute(
        "SELECT text, metadata_json FROM memories "
        "WHERE metadata_json LIKE '%\"tag\": \"repo_map\"%' "
        "AND metadata_json LIKE ? "
        "ORDER BY created_at DESC LIMIT ?",
        (f'%"root": "{root}"%', k),
    ).fetchall()

    results = []
    for text, meta_json in rows:
        meta = _json.loads(meta_json) if meta_json else {}
        results.append({
            "path": meta.get("file_path", ""),
            "entry": text,
        })

    return {
        "files": results,
        "source": "cache" if cache_hit else "fresh",
        "root": root,
        "count": len(results),
    }


def _store_file_tool(args: dict) -> dict:
    """MCP tool: ingest a file as searchable memory chunks."""
    path = str(args.get("path", "")).strip()
    if not path:
        return {"error": "path must not be empty"}
    tier       = str(args.get("tier", "semantic"))
    chunk_size = int(args.get("chunk_size", 400))
    overlap    = int(args.get("overlap", 80))
    store = _get_store()
    try:
        ids = store.store_file(
            path,
            chunk_size=chunk_size,
            overlap=overlap,
            tier=tier,
        )
    except FileNotFoundError as exc:
        return {"error": str(exc)}
    except OSError as exc:
        return {"error": str(exc)}
    return {
        "chunks_stored": len(ids),
        "memory_ids": ids,
        "path": path,
        "tier": tier,
    }


def _store_directory_tool(args: dict) -> dict:
    """MCP tool: ingest a directory tree as searchable memory chunks."""
    root = str(args.get("root", "")).strip()
    if not root:
        return {"error": "root must not be empty"}
    extensions    = args.get("extensions") or None
    tier          = str(args.get("tier", "semantic"))
    chunk_size    = int(args.get("chunk_size", 400))
    max_file_bytes = int(args.get("max_file_bytes", 1_000_000))
    store = _get_store()
    try:
        result = store.store_directory(
            root,
            extensions=extensions,
            chunk_size=chunk_size,
            tier=tier,
            max_file_bytes=max_file_bytes,
        )
    except NotADirectoryError as exc:
        return {"error": str(exc)}
    stored  = result.get("stored", result)   # backward-compat: old code returns plain dict
    skipped = result.get("skipped", [])
    total_chunks = sum(len(v) for v in stored.values())
    return {
        "files_ingested": len(stored),
        "chunks_stored":  total_chunks,
        "tier":           tier,
        "files":          {k: len(v) for k, v in stored.items()},
        "skipped":        skipped,
        "skipped_count":  len(skipped),
    }


# ── Entity graph handlers ─────────────────────────────────────────────────────

def _get_entity_graph(args: dict) -> dict:
    entity_name = str(args.get("entity_name", "")).strip() or None
    depth       = int(args.get("depth", 1))
    limit       = int(args.get("limit", 100))
    store = _get_store()
    graph = store.entity_graph(entity_name=entity_name, depth=depth, limit=limit)
    return graph


def _find_memories_by_entity_tool(args: dict) -> dict:
    entity_name = str(args.get("entity_name", "")).strip()
    if not entity_name:
        return {"error": "entity_name must not be empty"}
    k = int(args.get("k", 20))
    memories = _get_store().find_memories_by_entity(entity_name, k=k)
    return {"entity": entity_name, "memories": memories, "count": len(memories)}


def _list_entities_tool(args: dict) -> dict:
    entity_type  = str(args.get("entity_type", "")).strip() or None
    min_mentions = int(args.get("min_mentions", 1))
    limit        = int(args.get("limit", 100))
    entities = _get_store().list_entities(
        entity_type=entity_type, min_mentions=min_mentions, limit=limit
    )
    return {"entities": entities, "count": len(entities)}


def _merge_entities_tool(args: dict) -> dict:
    id_a = str(args.get("entity_id_a", "")).strip()
    id_b = str(args.get("entity_id_b", "")).strip()
    if not id_a or not id_b:
        return {"error": "entity_id_a and entity_id_b are required"}
    winner_id = _get_store().merge_entities(id_a, id_b)
    return {"winner_id": winner_id, "merged_id": id_b if winner_id == id_a else id_a}

