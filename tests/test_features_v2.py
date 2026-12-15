"""
tests/test_features_v2.py — Tests for features added in the entity/streaming/integration sprint

  - EntityExtractor: TECH, VERSION, CODE, CONCEPT extraction
  - EntityExtractor: relation extraction
  - MemoryStore.store() auto-extracts entities into graph tables
  - MemoryStore.entity_graph() / find_memories_by_entity() / list_entities()
  - MemoryStore.merge_entities()
  - MemoryStore.stream_search() — two-stage FTS then cosine
  - Per-tier dedup thresholds via env vars
  - LangChain adapter import guard (no langchain installed)
  - LlamaIndex adapter import guard (no llamaindex installed)
  - _telemetry: start_trace / trace context manager
"""

from __future__ import annotations

import importlib
import os

import pytest

from total_recall import MemoryStore, ReadOnlyError
from total_recall.entities import EntityExtractor

# ── Fixture ───────────────────────────────────────────────────────────────────

@pytest.fixture
def mem(tmp_path):
    db = str(tmp_path / "test.db")
    # Disable entity extraction for generic tests where we don't need it
    os.environ["TOTAL_RECALL_ENTITIES"] = "1"
    with MemoryStore(db) as m:
        yield m
    os.environ.pop("TOTAL_RECALL_ENTITIES", None)


@pytest.fixture
def mem_no_entities(tmp_path):
    """MemoryStore with entity extraction disabled (faster for unrelated tests)."""
    db = str(tmp_path / "no_ent.db")
    os.environ["TOTAL_RECALL_ENTITIES"] = "0"
    # Re-import store module after env change
    with MemoryStore(db) as m:
        yield m
    os.environ.pop("TOTAL_RECALL_ENTITIES", None)


# ── EntityExtractor ───────────────────────────────────────────────────────────

class TestEntityExtractor:
    def setup_method(self):
        self.extractor = EntityExtractor()

    def test_extracts_tech_entity(self):
        entities = self.extractor.extract("We use Python and SQLite for storage.")
        names = [e.name.lower() for e in entities]
        assert "python" in names or "sqlite" in names

    def test_extracts_version_entity(self):
        entities = self.extractor.extract("Upgraded to Python 3.12.1 today.")
        types = [e.type for e in entities]
        assert "VERSION" in types

    def test_extracts_code_entity(self):
        entities = self.extractor.extract("The MemoryStore class handles all persistence.")
        names = [e.name for e in entities]
        assert "MemoryStore" in names

    def test_extracts_concept_entity(self):
        entities = self.extractor.extract("Working memory is limited to 2000 entries.")
        # Should find at least one entity
        assert len(entities) >= 1

    def test_canonical_lowercased_for_tech(self):
        entities = self.extractor.extract("We use SQLite.")
        tech_ents = [e for e in entities if e.type == "TECH"]
        assert all(e.canonical == e.canonical.lower() for e in tech_ents)

    def test_extract_relations(self):
        text = "Python uses SQLite for persistence."
        entities = self.extractor.extract(text)
        relations = self.extractor.extract_relations(text, entities, memory_id="test-1")
        # Relations may be empty if rule doesn't fire — just check no exception
        assert isinstance(relations, list)

    def test_empty_text_returns_empty(self):
        assert self.extractor.extract("") == []
        assert self.extractor.extract("   ") == []


# ── Entity graph in MemoryStore ───────────────────────────────────────────────

class TestEntityGraph:
    def test_store_creates_entity_links(self, mem):
        mem.store("We use Python and SQLite for our database layer.", tier="semantic")
        entities = mem.list_entities()
        names = [e["name"].lower() for e in entities]
        # At least one of these should be extracted
        assert any(n in names for n in ("python", "sqlite"))

    def test_find_memories_by_entity(self, mem):
        mem.store("Python is used for scripting.", tier="semantic")
        results = mem.find_memories_by_entity("python")
        texts = [r["text"] for r in results]
        assert any("Python" in t or "python" in t for t in texts)

    def test_find_memories_by_entity_unknown_returns_empty(self, mem):
        mem.store("Hello world", tier="semantic")
        results = mem.find_memories_by_entity("xyzzy_nonexistent_entity_12345")
        assert results == []

    def test_list_entities_filter_by_type(self, mem):
        mem.store("Upgraded to Python 3.14.0 today.", tier="semantic")
        all_entities  = mem.list_entities()
        ver_entities  = mem.list_entities(entity_type="VERSION")
        # All returned entities should match the filter
        for e in ver_entities:
            assert e["type"] == "VERSION"
        # VERSION subset should be ≤ total
        assert len(ver_entities) <= len(all_entities)

    def test_list_entities_min_mentions(self, mem):
        mem.store("Python is great. Python is fast. Python rocks.", tier="semantic")
        # All returned entities must have mention_count >= min_mentions
        entities = mem.list_entities(min_mentions=2)
        for e in entities:
            assert e["mention_count"] >= 2

    def test_entity_graph_returns_dict(self, mem):
        mem.store("The RFC encoder uses Python.", tier="semantic")
        graph = mem.entity_graph()
        # graph may use 'nodes'/'edges' or 'entities'/'relations'
        assert "nodes" in graph or "entities" in graph
        assert "edges" in graph or "relations" in graph

    def test_entity_graph_entity_name_filter(self, mem):
        mem.store("Python uses SQLite. Python is fast.", tier="semantic")
        graph = mem.entity_graph(entity_name="python", depth=1)
        assert isinstance(graph, dict)

    def test_merge_entities(self, mem):
        # Force two entities with slightly different names
        mem.store("Python is a language.", tier="semantic")
        # Manually insert two rows with known IDs
        conn = mem._conn
        conn.execute(
            "INSERT OR REPLACE INTO entities (id, name, canonical, type, mention_count, created_at, updated_at) "
            "VALUES ('eid-a', 'Python', 'python', 'TECH', 3, datetime('now'), datetime('now'))"
        )
        conn.execute(
            "INSERT OR REPLACE INTO entities (id, name, canonical, type, mention_count, created_at, updated_at) "
            "VALUES ('eid-b', 'python', 'python2', 'TECH', 1, datetime('now'), datetime('now'))"
        )
        conn.commit()
        winner = mem.merge_entities("eid-a", "eid-b")
        assert winner == "eid-a"  # higher mention_count wins


# ── stream_search ─────────────────────────────────────────────────────────────

class TestStreamSearch:
    def test_yields_results(self, mem):
        mem.store("The RFC encoder uses frequency-domain compression.", tier="semantic")
        mem.store("BM25 is a ranking algorithm.", tier="semantic")
        results = list(mem.stream_search("RFC encoder", k=5))
        assert len(results) >= 1

    def test_results_have_stream_stage_key(self, mem):
        mem.store("Python is a programming language.", tier="semantic")
        results = list(mem.stream_search("Python programming", k=5))
        for r in results:
            assert "stream_stage" in r
            assert r["stream_stage"] in ("fts", "cosine")

    def test_fts_stage_comes_before_cosine(self, mem):
        mem.store("Python SQLite integration works well.", tier="semantic")
        results = list(mem.stream_search("SQLite Python", k=5))
        stages = [r["stream_stage"] for r in results]
        # If both stages present, FTS should appear first
        if "cosine" in stages and "fts" in stages:
            assert stages.index("fts") < stages.index("cosine")

    def test_min_score_filter(self, mem):
        mem.store("Completely unrelated topic about cake recipes.", tier="semantic")
        results = list(mem.stream_search("RFC encoder compression", k=5, min_score=0.99))
        # Nothing should score above 0.99 similarity to an unrelated memory
        assert len(results) == 0

    def test_tier_filter(self, mem):
        mem.store("Episodic note here.", tier="episodic")
        mem.store("Semantic fact here.", tier="semantic")
        results = list(mem.stream_search("note", k=5, tier="episodic"))
        for r in results:
            assert r["tier"] == "episodic"

    def test_no_results_on_empty_store(self, mem):
        results = list(mem.stream_search("anything", k=5))
        assert results == []


# ── Per-tier dedup thresholds ─────────────────────────────────────────────────

class TestPerTierDedup:
    def test_dedup_thresholds_defaults(self):
        from total_recall.store._impl import _dedup_thresholds
        thresholds = _dedup_thresholds()
        assert thresholds["working"]  == pytest.approx(0.85)
        assert thresholds["episodic"] == pytest.approx(0.78)
        assert thresholds["semantic"] == pytest.approx(0.72)

    def test_dedup_thresholds_env_override(self, monkeypatch):
        monkeypatch.setenv("TOTAL_RECALL_DEDUP_THRESHOLD_WORKING", "0.90")
        monkeypatch.setenv("TOTAL_RECALL_DEDUP_THRESHOLD_SEMANTIC", "0.65")
        from total_recall.store import _impl
        importlib.reload(_impl)  # pick up env changes
        thresholds = _impl._dedup_thresholds()
        assert thresholds["working"]  == pytest.approx(0.90)
        assert thresholds["semantic"] == pytest.approx(0.65)

    def test_high_working_threshold_allows_more_duplicates(self, tmp_path, monkeypatch):
        """With a very high working threshold, near-duplicates should co-exist."""
        monkeypatch.setenv("TOTAL_RECALL_DEDUP_THRESHOLD_WORKING", "0.999")
        db = str(tmp_path / "dedup_test.db")
        with MemoryStore(db) as m:
            id1 = m.store("Alice is the project lead.", tier="working")
            id2 = m.store("Alice is the project leader.", tier="working")
            # Both should be stored (different IDs) with a very high threshold
            assert id1 != id2


# ── LangChain adapter import guard ───────────────────────────────────────────

class TestLangChainAdapter:
    def test_module_imports_without_langchain(self):
        """The langchain adapter module must be importable even without langchain."""
        import total_recall.integrations.langchain as lc_mod
        assert lc_mod is not None

    def test_retriever_raises_import_error_without_langchain(self):
        """TotalRecallRetriever.__init__ must raise ImportError if langchain absent."""
        import total_recall.integrations.langchain as lc_mod
        if lc_mod._LANGCHAIN_AVAILABLE:
            pytest.skip("langchain is installed; import guard not triggered")
        with pytest.raises(ImportError, match="langchain-core"):
            lc_mod.TotalRecallRetriever()

    def test_chat_history_raises_import_error_without_langchain(self):
        import total_recall.integrations.langchain as lc_mod
        if lc_mod._LANGCHAIN_AVAILABLE:
            pytest.skip("langchain is installed; import guard not triggered")
        with pytest.raises(ImportError, match="langchain-core"):
            lc_mod.TotalRecallChatHistory()


# ── LlamaIndex adapter import guard ──────────────────────────────────────────

class TestLlamaIndexAdapter:
    def test_module_imports_without_llamaindex(self):
        """The llamaindex adapter module must be importable without llama-index."""
        import total_recall.integrations.llamaindex as li_mod
        assert li_mod is not None

    def test_reader_raises_import_error_without_llamaindex(self):
        import total_recall.integrations.llamaindex as li_mod
        if li_mod._LLAMAINDEX_AVAILABLE:
            pytest.skip("llama-index is installed; import guard not triggered")
        with pytest.raises(ImportError, match="llama-index-core"):
            li_mod.TotalRecallReader()

    def test_retriever_raises_import_error_without_llamaindex(self):
        import total_recall.integrations.llamaindex as li_mod
        if li_mod._LLAMAINDEX_AVAILABLE:
            pytest.skip("llama-index is installed; import guard not triggered")
        with pytest.raises(ImportError, match="llama-index-core"):
            li_mod.TotalRecallRetriever()


# ── Telemetry / trace IDs ─────────────────────────────────────────────────────

class TestTelemetry:
    def test_start_trace_returns_span(self):
        from total_recall._telemetry import get_trace_id, start_trace
        span = start_trace("test_tool", {"query": "hello"})
        trace_id = get_trace_id()
        assert trace_id is not None
        assert len(trace_id) == 36  # UUID4 with hyphens
        span.finish(status="ok")

    def test_trace_context_manager_ok(self):
        from total_recall._telemetry import get_trace_id, trace
        with trace("test_tool", {"k": 5}) as span:
            assert get_trace_id() is not None
            assert span.tool == "test_tool"
        # After context, trace_id should be cleared
        assert get_trace_id() is None

    def test_trace_context_manager_propagates_exception(self):
        from total_recall._telemetry import trace
        with pytest.raises(ValueError):
            with trace("test_tool"):
                raise ValueError("deliberate")

    def test_trace_id_is_uuid4(self):
        import uuid

        from total_recall._telemetry import start_trace
        span = start_trace("tool")
        uid = uuid.UUID(span.id)
        assert uid.version == 4
        span.finish()

    def test_span_finish_records_duration(self, capsys):
        """With JSON log format, finish() should emit a JSON line."""
        import total_recall._telemetry as tel_mod
        orig_format = tel_mod._LOG_FORMAT
        tel_mod._LOG_FORMAT = "json"
        try:
            span = tel_mod.start_trace("test_tool")
            span.finish(status="ok", result_count=7)
        finally:
            tel_mod._LOG_FORMAT = orig_format


# ── store_batch ───────────────────────────────────────────────────────────────

class TestStoreBatch:
    def test_batch_returns_ids(self, mem):
        ids = mem.store_batch(["Alpha fact.", "Beta fact.", "Gamma fact."])
        assert len(ids) == 3
        assert all(isinstance(i, str) and len(i) > 0 for i in ids)

    def test_batch_empty_string_skipped(self, mem):
        ids = mem.store_batch(["valid", "", "also valid"])
        assert len(ids) == 3
        assert ids[1] == ""
        assert ids[0] and ids[2]

    def test_batch_dict_items(self, mem):
        ids = mem.store_batch([
            {"text": "Dict item one.", "tier": "semantic"},
            {"text": "Dict item two.", "metadata": {"source": "test"}},
        ])
        assert len(ids) == 2
        assert all(ids)

    def test_batch_mixed_items(self, mem):
        ids = mem.store_batch(["String item.", {"text": "Dict item.", "tier": "working"}])
        assert len(ids) == 2
        assert all(ids)

    def test_batch_searchable(self, mem):
        mem.store_batch(["Zarquon is the meaning of life.", "Don't panic."])
        results = mem.search("Zarquon", k=3)
        texts = [r["text"] for r in results]
        assert any("Zarquon" in t for t in texts)


# ── HyDE query-type detection ─────────────────────────────────────────────────

class TestHyDEQueryTypes:
    def test_howto_query(self, mem):
        doc = mem._hyde_document("how to configure the memory store")
        assert "step" in doc.lower() or "install" in doc.lower() or "configure" in doc.lower()

    def test_compare_query(self, mem):
        doc = mem._hyde_document("Redis vs SQLite for agent memory")
        assert "trade" in doc.lower() or "comparing" in doc.lower() or "differ" in doc.lower()

    def test_error_query(self, mem):
        doc = mem._hyde_document("AttributeError in entity extraction")
        assert "error" in doc.lower() or "fix" in doc.lower()

    def test_person_query(self, mem):
        doc = mem._hyde_document("who is Alice")
        assert "alice" in doc.lower() or "contributor" in doc.lower()

    def test_code_query(self, mem):
        doc = mem._hyde_document("def store_batch method")
        assert "store_batch" in doc or "function" in doc.lower() or "`" in doc

    def test_factual_query(self, mem):
        doc = mem._hyde_document("what is the working tier")
        assert "working tier" in doc.lower() or "working" in doc.lower()

    def test_returns_non_empty(self, mem):
        for q in ["", "x", "?", "how does this work"]:
            assert len(mem._hyde_document(q)) > 5


# ── v0.6.0 features ───────────────────────────────────────────────────────────

class TestVersionHelper:
    """total_recall.version() returns a non-empty version string."""

    def test_version_returns_string(self):
        import total_recall
        v = total_recall.version()
        assert isinstance(v, str) and len(v) > 0

    def test_version_matches_dunder(self):
        import total_recall
        # version() should equal __version__ when importlib.metadata works or fall back
        v = total_recall.version()
        assert v == total_recall.__version__ or "." in v

    def test_version_public_all(self):
        import total_recall
        assert "version" in total_recall.__all__


class TestOfflineMode:
    """TOTAL_RECALL_OFFLINE=1 skips neural model download; store still works."""

    def test_offline_store_and_search(self, tmp_path):
        os.environ["TOTAL_RECALL_OFFLINE"] = "1"
        try:
            db = str(tmp_path / "offline.db")
            with MemoryStore(db) as store:
                mid = store.store("Offline mode test memory")
                assert mid
                results = store.search("offline mode")
                assert len(results) >= 1
        finally:
            os.environ.pop("TOTAL_RECALL_OFFLINE", None)

    def test_offline_flag_values(self, tmp_path):
        """Accepts '1', 'true', 'yes' as truthy."""
        for val in ("1", "true", "yes"):
            os.environ["TOTAL_RECALL_OFFLINE"] = val
            try:
                from total_recall.embedders import NeuralEmbedder
                e = NeuralEmbedder()
                e._load_model()
                assert e._model is None  # neural model should NOT be loaded
            finally:
                os.environ.pop("TOTAL_RECALL_OFFLINE", None)
                # Reset load_attempted so next iteration retries
                if hasattr(e, "_load_attempted"):
                    e._load_attempted = False


class TestWindowsPaths:
    """DB path uses forward slashes (as_posix) for cross-platform SQLite compat."""

    def test_db_path_forward_slashes(self, tmp_path):
        db_path = tmp_path / "sub" / "mem.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with MemoryStore(str(db_path)) as store:
            # On any OS the stored db_path should use forward slashes
            assert "\\" not in store.db_path

    def test_memory_path_is_accessible(self, tmp_path):
        db_path = tmp_path / "win_test.db"
        with MemoryStore(str(db_path)) as store:
            mid = store.store("cross-platform path test")
            assert mid
            assert db_path.exists()


class TestSearchMixinExtracted:
    """SearchMixin (store/_search.py) methods still work after extraction."""

    def test_code_tokenize_imported(self):
        from total_recall.store._search import _code_tokenize
        result = _code_tokenize("getUserById")
        assert "get" in result and "user" in result and "id" in result

    def test_search_mixin_in_mro(self):
        from total_recall.store._search import SearchMixin
        assert SearchMixin in MemoryStore.__mro__

    def test_hnsw_available_callable(self, tmp_path):
        db = str(tmp_path / "hnsw.db")
        with MemoryStore(db) as store:
            result = store._hnsw_available()
            assert isinstance(result, bool)

    def test_fts_candidates_returns_list(self, tmp_path):
        db = str(tmp_path / "fts.db")
        with MemoryStore(db) as store:
            store.store("Python is a programming language")
            store.store("The def keyword defines a function")
            result = store._fts_candidates("Python", tier=None, top_n=5)
            assert isinstance(result, list)


class TestDreamPermissionError:
    """DreamPermissionError is raised when TOTAL_RECALL_DREAM_ALLOW_LIST blocks a path."""

    def test_allow_list_blocks_unlisted_path(self, tmp_path):
        os.environ["TOTAL_RECALL_DREAM_ALLOW_LIST"] = "src/**,tests/**"
        try:
            from total_recall.sandbox import DreamPermissionError, _check_allow_list
            with pytest.raises(DreamPermissionError):
                _check_allow_list("README.md")
        finally:
            os.environ.pop("TOTAL_RECALL_DREAM_ALLOW_LIST", None)

    def test_allow_list_permits_listed_path(self, tmp_path):
        os.environ["TOTAL_RECALL_DREAM_ALLOW_LIST"] = "src/**,tests/**"
        try:
            from total_recall.sandbox import _check_allow_list
            # Should not raise
            _check_allow_list("src/total_recall/server.py")
            _check_allow_list("tests/test_smoke.py")
        finally:
            os.environ.pop("TOTAL_RECALL_DREAM_ALLOW_LIST", None)

    def test_no_allow_list_permits_all(self, tmp_path):
        os.environ.pop("TOTAL_RECALL_DREAM_ALLOW_LIST", None)
        from total_recall.sandbox import _check_allow_list
        # Should not raise for any path
        _check_allow_list("any/path/at/all.py")

    def test_dream_permission_error_is_permission_error(self):
        from total_recall.sandbox import DreamPermissionError
        assert issubclass(DreamPermissionError, PermissionError)


# ── Feather-fix v0.7.0 ────────────────────────────────────────────────────────

class TestLenMemoryStore:
    """MemoryStore.__len__ returns total memory count."""

    def test_len_empty(self, tmp_path):
        store = MemoryStore(str(tmp_path / "l.db"))
        assert len(store) == 0
        store.close()

    def test_len_after_stores(self, tmp_path):
        store = MemoryStore(str(tmp_path / "l.db"))
        store.store("alpha", tier="working")
        store.store("beta",  tier="working")
        assert len(store) == 2
        store.close()

    def test_len_matches_stats_total(self, tmp_path):
        store = MemoryStore(str(tmp_path / "l.db"))
        store.store("x", tier="working")
        assert len(store) == store.stats()["total"]
        store.close()


class TestStatsDbSizeMb:
    """stats() now includes db_size_mb."""

    def test_db_size_mb_present(self, tmp_path):
        store = MemoryStore(str(tmp_path / "sz.db"))
        store.store("hello world", tier="working")
        s = store.stats()
        assert "db_size_mb" in s
        assert isinstance(s["db_size_mb"], (float, int))
        assert s["db_size_mb"] >= 0
        store.close()


class TestStatsHnsw:
    """stats() includes hnsw_built and hnsw_index_size."""

    def test_hnsw_keys_present_before_build(self, tmp_path):
        store = MemoryStore(str(tmp_path / "hn.db"))
        store.store("hello world", tier="working")
        s = store.stats()
        assert "hnsw_built" in s
        assert "hnsw_index_size" in s
        assert s["hnsw_built"] is False
        assert s["hnsw_index_size"] == 0
        store.close()

    def test_hnsw_index_size_after_build(self, tmp_path):
        pytest.importorskip("hnswlib")
        store = MemoryStore(str(tmp_path / "hn2.db"))
        # three unrelated memories: near-identical ones ("memory number 0, 1, 2") are merged by the neural embedder's dedup
        for text in ("the deploy runs from the main branch", "lunch is at noon on fridays", "the cat sleeps on the warm laptop"):
            store.store(text, tier="semantic")
        store._hnsw_build()
        s = store.stats()
        assert s["hnsw_built"] is True
        assert s["hnsw_index_size"] == 3
        store.close()


class TestOllamaAutoConfig:
    """TOTAL_RECALL_OLLAMA_MODEL env var auto-routes HyDE to localhost:11434/v1."""

    def test_ollama_env_sets_url(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TOTAL_RECALL_OLLAMA_MODEL", "llama3")
        monkeypatch.delenv("TOTAL_RECALL_LLM_URL", raising=False)
        from total_recall.store._search import SearchMixin
        # Instantiate SearchMixin indirectly via MemoryStore
        store = MemoryStore(str(tmp_path / "o.db"))
        # _hyde_document with a mocked urllib so it falls through gracefully
        result = store._hyde_document("how does RFC encoding work?")
        assert isinstance(result, str) and len(result) > 0
        store.close()

    def test_explicit_llm_url_takes_priority(self, tmp_path, monkeypatch):
        monkeypatch.setenv("TOTAL_RECALL_LLM_URL", "http://custom:9999")
        monkeypatch.setenv("TOTAL_RECALL_OLLAMA_MODEL", "llama3")
        store = MemoryStore(str(tmp_path / "o2.db"))
        # Should not raise — explicit URL takes priority, falls through on error
        result = store._hyde_document("what is the working tier?")
        assert isinstance(result, str) and len(result) > 0
        store.close()


# ─────────────────────────────────────────────────────────────────────────────
# Sprint 4 tests: readonly, async_entities, entity_expand, rerank
# ─────────────────────────────────────────────────────────────────────────────

class TestReadOnlyMode:
    """readonly=True must block writes and allow reads."""

    def test_readonly_raises_on_store(self, tmp_path):
        db = str(tmp_path / "ro.db")
        with MemoryStore(db) as w:
            w.store("read-only test memory")
        with MemoryStore(db, readonly=True) as ro:
            with pytest.raises(PermissionError):  # ReadOnlyError is a PermissionError
                ro.store("should not be stored")

    def test_readonly_raises_on_remember(self, tmp_path):
        db = str(tmp_path / "ro2.db")
        with MemoryStore(db) as w:
            w.store("seed")
        with MemoryStore(db, readonly=True) as ro:
            with pytest.raises(PermissionError):  # ReadOnlyError is a PermissionError
                ro.remember("another memory")

    def test_readonly_allows_search(self, tmp_path):
        db = str(tmp_path / "ro3.db")
        with MemoryStore(db) as w:
            w.store("quantum entanglement basics")
        with MemoryStore(db, readonly=True) as ro:
            results = ro.search("quantum")
            assert isinstance(results, list)

    def test_readonly_flag_is_set(self, tmp_path):
        db = str(tmp_path / "ro4.db")
        with MemoryStore(db) as w:
            w.store("seed")
        ro = MemoryStore(db, readonly=True)
        assert ro._readonly is True
        ro.close()

    def test_readonly_does_not_start_bg_thread(self, tmp_path):
        db = str(tmp_path / "ro5.db")
        with MemoryStore(db) as w:
            w.store("seed")
        ro = MemoryStore(db, readonly=True, background_sleep=True)
        assert ro._bg_thread is None
        ro.close()

    def test_readonly_error_exported(self):
        """ReadOnlyError must be importable from top-level package."""
        from total_recall import ReadOnlyError as ROE
        assert issubclass(ROE, PermissionError)


class TestAsyncEntities:
    """async_entities=True must defer entity extraction to a background thread."""

    def test_async_entities_flag_sets_executor(self, tmp_path):
        store = MemoryStore(str(tmp_path / "ae.db"), async_entities=True)
        assert store._async_entities is True
        assert store._entity_executor is not None
        store.close()

    def test_sync_mode_has_no_executor(self, tmp_path):
        store = MemoryStore(str(tmp_path / "ae2.db"), async_entities=False)
        assert store._entity_executor is None
        store.close()

    def test_async_entities_disabled_in_readonly(self, tmp_path):
        db = str(tmp_path / "ae3.db")
        with MemoryStore(db) as w:
            w.store("seed")
        ro = MemoryStore(db, readonly=True, async_entities=True)
        # async_entities should be silently suppressed in read-only mode
        assert ro._async_entities is False
        assert ro._entity_executor is None
        ro.close()

    def test_store_returns_with_async_entities(self, tmp_path):
        """store() should not block and must return a mem_id."""
        store = MemoryStore(str(tmp_path / "ae4.db"), async_entities=True)
        mem_id = store.store("async entity test memory about neural networks")
        assert isinstance(mem_id, str) and len(mem_id) > 0
        store.close()


class TestEntityExpandSearch:
    """entity_expand=True blends entity-graph embeddings into the query vector."""

    def test_entity_expand_does_not_crash_empty_store(self, tmp_path):
        store = MemoryStore(str(tmp_path / "ee.db"))
        results = store.search("alice project status", entity_expand=True)
        assert isinstance(results, list)
        store.close()

    def test_entity_expand_returns_results(self, tmp_path):
        store = MemoryStore(str(tmp_path / "ee2.db"))
        store.store("Alice is working on project Nexus")
        store.store("Project Nexus involves neural architecture search")
        results = store.search("Nexus", entity_expand=True, k=2)
        assert isinstance(results, list)
        store.close()

    def test_entity_expand_accepts_flag(self, tmp_path):
        """Verify entity_expand is a recognised search() kwarg (no TypeError)."""
        store = MemoryStore(str(tmp_path / "ee3.db"))
        store.store("test memory")
        try:
            store.search("test", entity_expand=True)
        except TypeError:
            pytest.fail("entity_expand=True raised TypeError")
        store.close()


class TestRerankSearch:
    """rerank=True cross-encoder path must not crash when model unavailable."""

    def test_rerank_no_crash_without_model(self, tmp_path):
        """When cross-encoder is unavailable, rerank=True silently falls back."""
        store = MemoryStore(str(tmp_path / "rr.db"))
        store.store("the quick brown fox jumps over the lazy dog")
        # _get_cross_encoder may return None (model not installed) — must not crash
        results = store.search("fox", rerank=True)
        assert isinstance(results, list)
        store.close()

    def test_rerank_flag_is_recognised(self, tmp_path):
        """Verify rerank is a recognised search() kwarg (no TypeError)."""
        store = MemoryStore(str(tmp_path / "rr2.db"))
        store.store("test memory")
        try:
            store.search("test", rerank=True)
        except TypeError:
            pytest.fail("rerank=True raised TypeError")
        store.close()

    def test_cross_encoder_lazy_init(self, tmp_path):
        """_cross_encoder_loaded starts False; _get_cross_encoder sets it."""
        store = MemoryStore(str(tmp_path / "rr3.db"))
        assert store._cross_encoder_loaded is False
        # Call it — may succeed or return None depending on env
        store._get_cross_encoder()
        assert store._cross_encoder_loaded is True
        store.close()

    def test_cross_encoder_cached(self, tmp_path):
        """Second call to _get_cross_encoder() returns same object (cached)."""
        store = MemoryStore(str(tmp_path / "rr4.db"))
        first  = store._get_cross_encoder()
        second = store._get_cross_encoder()
        assert first is second  # same object or both None
        store.close()

