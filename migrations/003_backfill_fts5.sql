-- Migration 003: Back-fill FTS5 index
-- Inserts any memories rows not yet present in memories_fts.
-- Applied in Python (requires iterating rows; pure SQL can't do the set-diff).
-- See migrate.py: _m003_backfill_fts5

-- This is a no-op for new databases (inserted at store time).
-- For databases created before FTS5 was added, this indexes all existing rows.
