-- Migration 001: Initial schema
-- Creates the memories table, all indexes, and the FTS5 virtual table.
-- All statements use IF NOT EXISTS, so re-running is safe.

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
