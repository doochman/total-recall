-- Migration 002: Add emb_f16 BLOB column
-- Stores each embedding as float16 bytes (384-dim padded to 512 → 1024 bytes).
-- Applied via Python to guard against "duplicate column" error on already-migrated DBs.
-- See migrate.py: _m002_add_emb_f16

-- NOTE: SQLite does not support "ALTER TABLE ADD COLUMN IF NOT EXISTS".
-- The Python migration runner checks PRAGMA table_info(memories) first.
ALTER TABLE memories ADD COLUMN emb_f16 BLOB;
