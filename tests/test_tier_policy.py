"""Sprint A acceptance tests: auto-tier classification + created_at integrity."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from total_recall.store import MemoryStore, classify_source

# ── classify_source unit tests ────────────────────────────────────────────────

@pytest.mark.parametrize("path", [
    "foo.py", "x/y/bar.ts", "lib.rs", "core.go", "module.cpp",
])
def test_classify_code_paths_route_to_working(path):
    tier, kind = classify_source("some text", path)
    assert tier == "working"
    assert kind == "code_chunk"


@pytest.mark.parametrize("path", [
    "README.md", "notes.txt", "doc.rst", "paper.tex",
])
def test_classify_prose_paths_route_to_episodic(path):
    tier, kind = classify_source("some text", path)
    assert tier == "episodic"
    assert kind == "note"


def test_classify_no_source_defaults_episodic():
    tier, kind = classify_source("free-floating thought", None)
    assert tier == "episodic"
    assert kind == "note"


def test_classify_never_returns_semantic():
    """Semantic must be EARNED via sleep() — never auto-assigned."""
    for path in ["x.py", "x.md", "x.rs", None, "x.unknown"]:
        tier, _ = classify_source("text", path)
        assert tier != "semantic"


# ── store() integration with tier="auto" ──────────────────────────────────────

def test_store_auto_tier_with_code_source(tmp_path: Path):
    db = tmp_path / "test.db"
    with MemoryStore(str(db)) as store:
        mid = store.store(
            "def foo(): pass",
            metadata={"source_path": "thing.py"},
            tier="auto",
        )
        e = store._load_one(mid)
        assert e is not None
        assert e.tier == "working"
        assert e.metadata.get("kind") == "code_chunk"


def test_store_auto_tier_with_prose_source(tmp_path: Path):
    db = tmp_path / "test.db"
    with MemoryStore(str(db)) as store:
        mid = store.store(
            "Some markdown documentation.",
            metadata={"source_path": "README.md"},
            tier="auto",
        )
        e = store._load_one(mid)
        assert e is not None
        assert e.tier == "episodic"
        assert e.metadata.get("kind") == "note"


def test_store_explicit_tier_wins_over_auto(tmp_path: Path):
    """When user passes an explicit tier (not 'auto'), classifier MUST not run."""
    db = tmp_path / "test.db"
    with MemoryStore(str(db)) as store:
        mid = store.store(
            "code here",
            metadata={"source_path": "thing.py"},
            tier="semantic",
        )
        e = store._load_one(mid)
        assert e is not None
        assert e.tier == "semantic"
        # No kind seeded when caller specified the tier.
        assert "kind" not in e.metadata


# ── created_at regression (no more 1970-01-01 in find_duplicates) ─────────────

def test_find_duplicates_includes_created_at(tmp_path: Path):
    db = tmp_path / "test.db"
    with MemoryStore(str(db)) as store:
        t0 = time.time()
        # Two highly-similar memories so dedup at top of store() doesn't fire
        # (top-3 cosine dedup threshold is 0.90 — we want LARGE distinct ids
        #  that share enough signal that find_duplicates groups them).
        store.store("The quick brown fox jumps over the lazy dog 1", tier="episodic")
        store.store("The quick brown fox jumps over the lazy dog 2", tier="episodic")
        groups = store.find_duplicates(threshold=0.80, tier="episodic", limit=10)
        # We do not assert grouping (depends on embedder); we assert that IF a
        # group exists, every entry carries a real created_at.
        for g in groups:
            for m in g:
                assert "created_at" in m, m
                assert m["created_at"] > t0 - 60, (
                    f"created_at={m['created_at']} is not in the expected range; "
                    f"this indicates the 1970-epoch regression has returned."
                )


def test_store_always_writes_real_created_at(tmp_path: Path):
    """Smoke test: no memory may have a created_at near the unix epoch."""
    db = tmp_path / "test.db"
    with MemoryStore(str(db)) as store:
        mid = store.store("hello world", tier="episodic")
        e = store._load_one(mid)
        assert e is not None
        assert e.created_at > 1_700_000_000, (
            f"created_at={e.created_at} should be a recent unix timestamp"
        )


# ── stats() exposes kind breakdown ────────────────────────────────────────────

def test_stats_includes_kind_breakdown(tmp_path: Path):
    db = tmp_path / "test.db"
    with MemoryStore(str(db)) as store:
        store.store("code chunk", metadata={"source_path": "a.py"}, tier="auto")
        store.store("a note", metadata={"source_path": "b.md"}, tier="auto")
        s = store.stats()
        assert "kinds" in s
        assert s["kinds"].get("code_chunk", 0) >= 1
        assert s["kinds"].get("note", 0) >= 1
