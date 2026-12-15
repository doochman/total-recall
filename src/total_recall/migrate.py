"""
total_recall/migrate.py — Versioned schema migration runner
===========================================================
Applies database migrations in sequential order, tracking which have been
applied in a ``schema_migrations`` table.

The SQL files in ``migrations/`` are the canonical human-readable record of
every schema change.  This module is the runtime that applies them.

Adding a new migration
----------------------
  1. Create ``migrations/NNN_description.sql`` with your SQL.
  2. Add a ``Migration`` entry to the ``MIGRATIONS`` list below.
     - Pure SQL: set ``sql`` to the SQL string.
     - Logic that needs Python (e.g. iterating rows): set ``fn`` to a callable.
  3. Bump the version number.
  4. That's it.  ``migrate(conn)`` will apply it on the next ``MemoryStore`` open.

Migration history
-----------------
  001  initial_schema   — memories table, indexes, FTS5 virtual table
  002  add_emb_f16      — ALTER TABLE memories ADD COLUMN emb_f16 BLOB
  003  backfill_fts5    — INSERT rows into memories_fts for pre-FTS5 databases

How it works
------------
  - ``schema_migrations(id, name, applied_at)`` tracks applied migrations.
  - On each ``MemoryStore`` open, ``migrate(conn)`` runs in <1 ms for an
    up-to-date database (just a SELECT on the migrations table).
  - Migrations are idempotent: the runner skips any already applied.
  - Failures in a migration raise an exception and do NOT record the
    migration as applied, so the next open will retry.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass
from typing import Callable, List, Optional

log = logging.getLogger("total_recall.migrate")

# ── Migration table ───────────────────────────────────────────────────────────

_CREATE_MIGRATIONS_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    id         INTEGER PRIMARY KEY,
    name       TEXT    NOT NULL,
    applied_at REAL    NOT NULL
);
"""


# ── Migration definitions ─────────────────────────────────────────────────────

@dataclass
class Migration:
    id:   int
    name: str
    sql:  str | None                       = None
    fn:   Callable[[sqlite3.Connection], None] | None = None


# ── Individual migrations ─────────────────────────────────────────────────────

def _m001_initial_schema(conn: sqlite3.Connection) -> None:
    """
    Create the memories table, all indexes, and the FTS5 virtual table.
    Uses CREATE IF NOT EXISTS throughout — safe to run on existing databases.
    """
    conn.executescript("""
CREATE TABLE IF NOT EXISTS memories (
    id            TEXT    PRIMARY KEY,
    tier          TEXT    NOT NULL,
    text          TEXT    NOT NULL,
    rep_json      TEXT    NOT NULL,
    metadata_json TEXT    NOT NULL DEFAULT '{}',
    emb_f16       BLOB,
    created_at    REAL    NOT NULL,
    access_count  INTEGER NOT NULL DEFAULT 0,
    fingerprint   INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_tier        ON memories(tier);
CREATE INDEX IF NOT EXISTS idx_fingerprint ON memories(fingerprint);
CREATE INDEX IF NOT EXISTS idx_created     ON memories(created_at);
CREATE INDEX IF NOT EXISTS idx_access      ON memories(access_count);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    id UNINDEXED, text, tokenize='porter ascii'
);
""")


def _m002_add_emb_f16(conn: sqlite3.Connection) -> None:
    """
    Add the emb_f16 BLOB column to memories if it is not already present.

    SQLite does not support ALTER TABLE ADD COLUMN IF NOT EXISTS, so we check
    PRAGMA table_info() first.  This migration is a no-op for databases created
    after migration 001 (which already includes emb_f16).
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
    if "emb_f16" not in cols:
        conn.execute("ALTER TABLE memories ADD COLUMN emb_f16 BLOB")
        log.info("Added emb_f16 column to memories table")


def _m003_backfill_fts5(conn: sqlite3.Connection) -> None:
    """
    Ensure the FTS5 table exists and back-fill any memories rows not yet indexed.

    This is a no-op for new databases (every INSERT into memories simultaneously
    inserts into memories_fts).  For databases created before FTS5 was added,
    this catches up all existing rows.
    """
    # Ensure the FTS5 table exists (idempotent)
    conn.executescript(
        "CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5("
        "id UNINDEXED, text, tokenize='porter ascii');"
    )
    indexed = {r[0] for r in conn.execute("SELECT id FROM memories_fts").fetchall()}
    rows    = conn.execute("SELECT id, text FROM memories").fetchall()
    backfilled = 0
    for id_, text in rows:
        if id_ not in indexed:
            conn.execute(
                "INSERT INTO memories_fts(id, text) VALUES (?, ?)", (id_, text)
            )
            backfilled += 1
    if backfilled:
        log.info("Backfilled %d rows into memories_fts", backfilled)


# ── Migration registry ────────────────────────────────────────────────────────

def _m004_add_last_accessed(conn: sqlite3.Connection) -> None:
    """
    Add last_accessed_at REAL column to memories.

    Initialized to created_at so that existing rows decay from their creation
    date rather than from epoch-zero.  An index on this column enables efficient
    forget_stale() queries ordered by last access time.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
    if "last_accessed_at" not in cols:
        conn.execute("ALTER TABLE memories ADD COLUMN last_accessed_at REAL NOT NULL DEFAULT 0")
        # Back-fill: treat creation time as last-access for all existing rows.
        conn.execute("UPDATE memories SET last_accessed_at = created_at WHERE last_accessed_at = 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_last_accessed ON memories(last_accessed_at)")
        log.info("Added last_accessed_at column and backfilled from created_at")


def _m005_add_tasks(conn: sqlite3.Connection) -> None:
    """
    Create the tasks table for the autonomous backlog / dream command centre.

    Status lifecycle:
      todo → in-progress → needs-review → done
                        ↘ rejected

    The ``branch`` column holds the git branch name created by DreamSandbox
    (e.g. ``dream/20260529-0314``) so the morning-report can show a direct
    ``git diff`` link.
    """
    conn.executescript("""
CREATE TABLE IF NOT EXISTS tasks (
    id           TEXT    PRIMARY KEY,
    title        TEXT    NOT NULL,
    description  TEXT    NOT NULL DEFAULT '',
    status       TEXT    NOT NULL DEFAULT 'todo',
    priority     INTEGER NOT NULL DEFAULT 10,
    branch       TEXT    NOT NULL DEFAULT '',
    created_at   REAL    NOT NULL,
    updated_at   REAL    NOT NULL,
    metadata_json TEXT   NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_task_status   ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_task_priority ON tasks(priority);
CREATE INDEX IF NOT EXISTS idx_task_created  ON tasks(created_at);
""")
    log.info("Created tasks table")


def _m006_add_access_log(conn: sqlite3.Connection) -> None:
    """
    Create the access_log table for Sprint 1e temporal scoring.

    Records every time a memory is recalled (read) or stored (write) so
    the FrecencyScorer and RamanujanTemporalPrior can compute per-memory
    access patterns.

    Schema
    ------
    memory_id  TEXT — FK to memories(id); no strict FK to allow orphan cleanup
    ts         REAL — Unix timestamp of the event
    kind       TEXT — one of 'read', 'write', 'context' (surfaced by get_context)

    Indexes support two query patterns:
      1. "recent accesses for memory X"  → (memory_id, ts DESC)
      2. "most-accessed memories recently" → (ts DESC)
    """
    conn.executescript("""
CREATE TABLE IF NOT EXISTS access_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id  TEXT    NOT NULL,
    ts         REAL    NOT NULL,
    kind       TEXT    NOT NULL DEFAULT 'read'
);

CREATE INDEX IF NOT EXISTS idx_access_log_memory ON access_log(memory_id, ts DESC);
CREATE INDEX IF NOT EXISTS idx_access_log_ts     ON access_log(ts DESC);
""")
    log.info("Created access_log table with indexes")


def _m007_add_file_access_log(conn: sqlite3.Connection) -> None:
    """
    Create the file_access_log table for Sprint 1f MCP telemetry.

    Records every call to log_file_access(path) from the MCP layer.
    After 14+ days this data feeds:
      - get_prefetch_candidates(): co-occurrence heuristic
      - Sprint 3 temporal analysis: RamanujanTemporalPrior training
      - Repo-map heat weighting: hot files get higher PageRank

    Schema
    ------
    path        TEXT — absolute or repo-relative file path
    ts          REAL — Unix timestamp
    session_id  TEXT — optional per-session grouping tag

    Index on (path, ts DESC) supports both "how hot is this file?" and
    "what files has this session touched?" queries.
    """
    conn.executescript("""
CREATE TABLE IF NOT EXISTS file_access_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    path       TEXT    NOT NULL,
    ts         REAL    NOT NULL,
    session_id TEXT    NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_file_access_path ON file_access_log(path, ts DESC);
CREATE INDEX IF NOT EXISTS idx_file_access_ts   ON file_access_log(ts DESC);
CREATE INDEX IF NOT EXISTS idx_file_access_sess ON file_access_log(session_id, ts DESC);
""")
    log.info("Created file_access_log table with indexes")


def _m008_add_dream_results(conn: sqlite3.Connection) -> None:
    """
    Migration 008 — dream_results table.

    Each row records one autonomous task execution by the Dream REM Engine:
    whether it aligned with the vision, which branch it ran on, how many
    self-correction iterations were needed, whether tests passed, and the
    brief that drove the implementation.
    """
    conn.executescript("""
CREATE TABLE IF NOT EXISTS dream_results (
    id              TEXT PRIMARY KEY,
    task_id         TEXT,
    task_title      TEXT NOT NULL,
    branch          TEXT DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'pending',
    aligned         INTEGER NOT NULL DEFAULT 1,
    iterations      INTEGER NOT NULL DEFAULT 0,
    brief           TEXT DEFAULT '',
    test_output     TEXT DEFAULT '',
    rejection_reason TEXT DEFAULT '',
    started_at      REAL NOT NULL DEFAULT (strftime('%s','now')),
    finished_at     REAL DEFAULT NULL
);

CREATE INDEX IF NOT EXISTS idx_dream_results_status  ON dream_results(status);
CREATE INDEX IF NOT EXISTS idx_dream_results_started ON dream_results(started_at DESC);
CREATE INDEX IF NOT EXISTS idx_dream_results_task    ON dream_results(task_id);
""")
    log.info("Created dream_results table with indexes")


def _m009_add_agent_id(conn: sqlite3.Connection) -> None:
    """
    Add agent_id TEXT column to memories.

    Defaults to 'default' so existing rows are visible to the default agent.
    Agents with a different TOTAL_RECALL_AGENT_ID only see their own episodic
    and working memories; semantic tier is always shared across agents.

    An index on agent_id makes per-agent queries fast.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
    if "agent_id" not in cols:
        conn.execute("ALTER TABLE memories ADD COLUMN agent_id TEXT NOT NULL DEFAULT 'default'")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_id ON memories(agent_id)")
        log.info("Added agent_id column and backfilled existing rows to 'default'")


def _m010_add_entity_graph(conn: sqlite3.Connection) -> None:
    """
    Migration 010 — entity graph tables.

    Adds three tables that power the named-entity relationship graph:

    entities
        Canonical entity registry.  Each row is one unique named entity
        (person, org, tech, code symbol, …) identified by its lowercase
        canonical form.  ``mention_count`` is incremented on every store()
        call that contains the entity.

    entity_links
        Many-to-many between entities and memories.  One row per
        (entity, memory) pair so a memory can link to many entities and an
        entity can appear in many memories.  UNIQUE constraint prevents
        double-counting on re-index.

    entity_relations
        Directed typed edges in the entity graph.  Each row is one
        (from_entity, relation_type, to_entity) triple extracted from a
        specific memory.  UNIQUE constraint on (from_id, relation, to_id,
        memory_id) prevents duplicate extraction.
    """
    conn.executescript("""
CREATE TABLE IF NOT EXISTS entities (
    id            TEXT    PRIMARY KEY,
    name          TEXT    NOT NULL,
    type          TEXT    NOT NULL DEFAULT 'UNKNOWN',
    canonical     TEXT    NOT NULL,
    mention_count INTEGER NOT NULL DEFAULT 1,
    created_at    REAL    NOT NULL,
    updated_at    REAL    NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_entities_canonical ON entities(canonical);
CREATE INDEX        IF NOT EXISTS idx_entities_type      ON entities(type);
CREATE INDEX        IF NOT EXISTS idx_entities_mentions  ON entities(mention_count DESC);

CREATE TABLE IF NOT EXISTS entity_links (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_id  TEXT    NOT NULL,
    memory_id  TEXT    NOT NULL,
    created_at REAL    NOT NULL,
    UNIQUE(entity_id, memory_id)
);

CREATE INDEX IF NOT EXISTS idx_entity_links_entity ON entity_links(entity_id);
CREATE INDEX IF NOT EXISTS idx_entity_links_memory ON entity_links(memory_id);

CREATE TABLE IF NOT EXISTS entity_relations (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    from_id    TEXT    NOT NULL,
    relation   TEXT    NOT NULL,
    to_id      TEXT    NOT NULL,
    confidence REAL    NOT NULL DEFAULT 1.0,
    memory_id  TEXT    NOT NULL DEFAULT '',
    created_at REAL    NOT NULL,
    UNIQUE(from_id, relation, to_id, memory_id)
);

CREATE INDEX IF NOT EXISTS idx_entity_rel_from ON entity_relations(from_id);
CREATE INDEX IF NOT EXISTS idx_entity_rel_to   ON entity_relations(to_id);
CREATE INDEX IF NOT EXISTS idx_entity_rel_type ON entity_relations(relation);
""")
    log.info("Created entity graph tables (entities, entity_links, entity_relations)")


def _m011_add_dream_events(conn: sqlite3.Connection) -> None:
    conn.executescript("""
CREATE TABLE IF NOT EXISTS dream_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type   TEXT    NOT NULL,
    session_id   TEXT    NOT NULL DEFAULT '',
    ts           REAL    NOT NULL,
    ts_iso       TEXT    NOT NULL,
    promoted     INTEGER NOT NULL DEFAULT 0,
    compacted    INTEGER NOT NULL DEFAULT 0,
    analyzed     INTEGER NOT NULL DEFAULT 0,
    enriched     INTEGER NOT NULL DEFAULT 0,
    tasks_done   INTEGER NOT NULL DEFAULT 0,
    tasks_failed INTEGER NOT NULL DEFAULT 0,
    branch       TEXT    NOT NULL DEFAULT '',
    detail_json  TEXT    NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_dream_events_ts      ON dream_events(ts DESC);
CREATE INDEX IF NOT EXISTS idx_dream_events_type    ON dream_events(event_type);
CREATE INDEX IF NOT EXISTS idx_dream_events_session ON dream_events(session_id);
""")
    log.info("Created dream_events table")


# A board's cards by status, then priority: what every claim and the inbox ask for. Without it each claim and each inbox read
# parsed every card's JSON (tools/loadtest.py on 50,000 cards: claims p50 820 ms, the inbox 2 s). The expression must stay
# exactly the one task_ops.list_ filters on, or SQLite does not use the index.
_M012_BOARD_INDEX = """
CREATE INDEX IF NOT EXISTS idx_task_board_status ON tasks(json_extract(metadata_json, '$.project'), status, priority, created_at);
"""


MIGRATIONS: list[Migration] = [
    Migration(id=1,  name="initial_schema",      fn=_m001_initial_schema),
    Migration(id=2,  name="add_emb_f16",         fn=_m002_add_emb_f16),
    Migration(id=3,  name="backfill_fts5",       fn=_m003_backfill_fts5),
    Migration(id=4,  name="add_last_accessed",   fn=_m004_add_last_accessed),
    Migration(id=5,  name="add_tasks",           fn=_m005_add_tasks),
    Migration(id=6,  name="add_access_log",      fn=_m006_add_access_log),
    Migration(id=7,  name="add_file_access_log", fn=_m007_add_file_access_log),
    Migration(id=8,  name="add_dream_results",   fn=_m008_add_dream_results),
    Migration(id=9,  name="add_agent_id",        fn=_m009_add_agent_id),
    Migration(id=10, name="add_entity_graph",    fn=_m010_add_entity_graph),
    Migration(id=11, name="add_dream_events",    fn=_m011_add_dream_events),
    Migration(id=12, name="add_board_index",     sql=_M012_BOARD_INDEX),
]


# ── Runner ────────────────────────────────────────────────────────────────────

def migrate(conn: sqlite3.Connection) -> list[str]:
    """
    Apply all pending migrations to *conn* in order.

    Returns a list of migration names that were applied this call.
    Returns an empty list when the database is already up to date
    (the common case on every open after first migration).

    Safe to call on every ``MemoryStore`` open — already-applied migrations
    are skipped with a single ``SELECT`` check.

    Raises on migration failure without recording the migration as applied,
    so the next open will retry.
    """
    # Ensure the tracking table exists
    conn.executescript(_CREATE_MIGRATIONS_TABLE)
    conn.commit()

    applied = {
        r[0]
        for r in conn.execute("SELECT id FROM schema_migrations").fetchall()
    }

    ran: list[str] = []
    for m in MIGRATIONS:
        if m.id in applied:
            continue
        log.info("Applying migration %03d: %s", m.id, m.name)
        if m.fn is not None:
            m.fn(conn)
        elif m.sql is not None:
            conn.executescript(m.sql)
        conn.execute(
            "INSERT INTO schema_migrations(id, name, applied_at) VALUES (?, ?, ?)",
            (m.id, m.name, time.time()),
        )
        conn.commit()
        ran.append(m.name)
        log.info("Migration %03d applied: %s", m.id, m.name)

    return ran


def current_version(conn: sqlite3.Connection) -> int:
    """
    Return the highest migration ID that has been applied, or 0 for a
    brand-new database that has never been migrated.
    """
    try:
        row = conn.execute(
            "SELECT MAX(id) FROM schema_migrations"
        ).fetchone()
        return int(row[0]) if row and row[0] is not None else 0
    except sqlite3.OperationalError:
        return 0


def status(conn: sqlite3.Connection) -> list[dict]:
    """
    Return the full migration history for *conn* as a list of dicts.
    Useful for diagnostics:

      from total_recall.migrate import status
      for row in status(store._conn):
          print(row)
    """
    try:
        rows = conn.execute(
            "SELECT id, name, applied_at FROM schema_migrations ORDER BY id"
        ).fetchall()
        return [{"id": r[0], "name": r[1], "applied_at": r[2]} for r in rows]
    except sqlite3.OperationalError:
        return []
