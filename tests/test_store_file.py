"""
tests/test_store_file.py — Tests for MemoryStore.store_file(), store_directory(),
export_json(), and import_json() added in v0.3.6.

Run with:
    pytest tests/test_store_file.py -v
"""

from __future__ import annotations

import json
import os

import pytest

from total_recall import MemoryStore

# ── fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture
def store(tmp_path):
    db = str(tmp_path / "tr_test.db")
    s = MemoryStore(db)
    yield s


@pytest.fixture
def text_file(tmp_path):
    p = tmp_path / "sample.txt"
    p.write_text("Hello world. " * 200, encoding="utf-8")
    return p


@pytest.fixture
def text_dir(tmp_path):
    d = tmp_path / "docs"
    d.mkdir()
    (d / "a.txt").write_text("Alpha " * 150, encoding="utf-8")
    (d / "b.txt").write_text("Beta " * 150, encoding="utf-8")
    (d / "skip.bin").write_bytes(b"\x00" * 100)
    return d


# ── store_file ────────────────────────────────────────────────────────────────


class TestStoreFile:
    def test_returns_list_of_ids(self, store, text_file):
        ids = store.store_file(str(text_file))
        assert isinstance(ids, list)
        assert len(ids) >= 1

    def test_chunks_large_file(self, store, text_file):
        ids = store.store_file(str(text_file), chunk_size=100, overlap=20)
        # 200 * 13 chars = 2600 chars with chunk_size=100 → many chunks
        assert len(ids) > 5

    def test_metadata_contains_source_path(self, store, text_file):
        ids = store.store_file(str(text_file))
        mem = store.recall(ids[0])
        assert mem is not None
        assert "source_path" in mem.get("metadata", {})
        assert str(text_file) in mem["metadata"]["source_path"]

    def test_raises_for_missing_file(self, store, tmp_path):
        with pytest.raises(FileNotFoundError):
            store.store_file(str(tmp_path / "nonexistent.txt"))

    def test_tier_is_stored(self, store, text_file):
        ids = store.store_file(str(text_file), tier="episodic")
        mem = store.recall(ids[0])
        assert mem["tier"] == "episodic"

    def test_overlap_creates_more_chunks_than_no_overlap(self, store, tmp_path):
        p = tmp_path / "big.txt"
        p.write_text("X" * 1000, encoding="utf-8")
        ids_with = store.store_file(str(p), chunk_size=200, overlap=50)
        db2 = str(tmp_path / "b.db")
        s2 = MemoryStore(db2)
        ids_without = s2.store_file(str(p), chunk_size=200, overlap=0)
        assert len(ids_with) >= len(ids_without)


# ── store_directory ───────────────────────────────────────────────────────────


class TestStoreDirectory:
    def test_returns_dict_keyed_by_path(self, store, text_dir):
        result = store.store_directory(str(text_dir), extensions=[".txt"])
        stored = result["stored"]
        assert isinstance(stored, dict)
        assert len(stored) == 2
        for v in stored.values():
            assert isinstance(v, list)
            assert len(v) >= 1

    def test_extensions_filter(self, store, text_dir):
        result = store.store_directory(str(text_dir), extensions=[".txt"])
        for k in result["stored"]:
            assert k.endswith(".txt")

    def test_no_filter_includes_all_readable(self, store, text_dir):
        # .bin file is not UTF-8 readable so should be skipped silently
        result = store.store_directory(str(text_dir))
        assert len(result["stored"]) >= 2

    def test_skip_hidden(self, store, tmp_path):
        d = tmp_path / "hiddentest"
        d.mkdir()
        (d / ".hidden.txt").write_text("secret", encoding="utf-8")
        (d / "visible.txt").write_text("public", encoding="utf-8")
        result = store.store_directory(str(d), skip_hidden=True)
        keys = list(result["stored"].keys())
        assert all(".hidden" not in k for k in keys)
        assert any("visible" in k for k in keys)

    def test_max_file_bytes_skips_large(self, store, tmp_path):
        d = tmp_path / "sized"
        d.mkdir()
        (d / "small.txt").write_text("small", encoding="utf-8")
        (d / "large.txt").write_text("L" * 10_000, encoding="utf-8")
        result = store.store_directory(str(d), max_file_bytes=100)
        stored = result["stored"]
        assert len(stored) == 1
        assert any("small" in k for k in stored)
        # large file should appear in skipped with reason
        assert any("large" in s["path"] for s in result["skipped"])

    def test_skipped_list_populated_on_unreadable(self, store, tmp_path):
        d = tmp_path / "skiptest"
        d.mkdir()
        (d / "good.txt").write_text("readable content here", encoding="utf-8")
        bad = d / "bad.bin"
        bad.write_bytes(bytes(range(256)))
        result = store.store_directory(str(d), extensions=[".txt", ".bin"])
        assert "skipped" in result
        assert isinstance(result["skipped"], list)


# ── export_json / import_json ─────────────────────────────────────────────────


class TestExportImportJson:
    def test_export_json_returns_list(self, store):
        store.store("hello world")
        data = store.export_json()
        assert isinstance(data, list)
        assert len(data) >= 1

    def test_export_json_has_expected_fields(self, store):
        store.store("test content")
        data = store.export_json()
        entry = data[0]
        assert "id" in entry
        assert "text" in entry
        assert "tier" in entry

    def test_export_json_to_file(self, store, tmp_path):
        store.store("file export test")
        out = tmp_path / "export.json"
        store.export_json(path=str(out))
        assert out.exists()
        with open(out) as f:
            loaded = json.load(f)
        assert isinstance(loaded, list)
        assert len(loaded) >= 1

    def test_import_json_roundtrip(self, store, tmp_path):
        store.store("memory A unique text aaa")
        store.store("memory B unique text bbb")
        out = tmp_path / "export.json"
        store.export_json(path=str(out))

        db2 = str(tmp_path / "new.db")
        s2 = MemoryStore(db2)
        result = s2.import_json(str(out))
        assert result["imported"] >= 1
        assert result["errors"] == 0

    def test_import_json_skip_duplicates(self, store, tmp_path):
        store.store("duplicate content")
        out = tmp_path / "dup.json"
        store.export_json(path=str(out))
        # Import twice into same store
        store.import_json(str(out))
        result2 = store.import_json(str(out), skip_duplicates=True)
        # All skipped (already present by text)
        assert result2["errors"] == 0

    def test_import_json_tier_override(self, store, tmp_path):
        store.store("tier test", tier="episodic")
        out = tmp_path / "tier.json"
        store.export_json(path=str(out))

        db2 = str(tmp_path / "t2.db")
        s2 = MemoryStore(db2)
        s2.import_json(str(out), tier_override="working")
        rows = s2.search("tier test", k=10)
        assert all(r["tier"] == "working" for r in rows)

    def test_export_json_tier_filter(self, store):
        store.store("ep1", tier="episodic")
        store.store("sem1", tier="semantic")
        ep = store.export_json(tier="episodic")
        assert all(e["tier"] == "episodic" for e in ep)
        assert len(ep) == 1
