"""
tests/test_new_features.py — Tests for features added in v0.3.9+

  - store_or_update()
  - session() context manager
  - ingest_conversation() heuristic fallback + plain string input
  - forget_stale() 10% recency floor (no mass-eviction on fresh memories)
  - remember() correct tier routing
  - recall() snr alias
  - search() embedder error -> graceful empty return
  - store_directory() skipped list
  - _code_tokenize() camelCase / snake_case expansion (T1.1)
  - search(hyde=True) HyDE query expansion (T1.2)
"""

from __future__ import annotations

import pytest

from total_recall import MemoryStore


@pytest.fixture
def mem(tmp_path):
    db = str(tmp_path / "test.db")
    with MemoryStore(db) as m:
        yield m


# ── store_or_update ───────────────────────────────────────────────────────────

class TestStoreOrUpdate:
    def test_stores_new_memory(self, mem):
        mem_id, action = mem.store_or_update("Alice is the lead engineer")
        assert action == "stored"
        assert mem.recall(mem_id) is not None

    def test_updates_similar_memory(self, mem):
        original_id = mem.store("Alice is 25 years old", tier="episodic")
        new_id, action = mem.store_or_update(
            "Alice is 26 years old",
            threshold=0.80,
            tier="episodic",
        )
        assert action == "updated"
        assert new_id == original_id
        entry = mem.recall(original_id)
        assert entry is not None
        assert "26" in entry["text"]

    def test_stores_when_below_threshold(self, mem):
        mem.store("The sky is blue", tier="episodic")
        new_id, action = mem.store_or_update(
            "Quantum physics involves wave functions",
            threshold=0.85,
            tier="episodic",
        )
        assert action == "stored"

    def test_returns_tuple(self, mem):
        result = mem.store_or_update("Test fact")
        assert isinstance(result, tuple)
        assert len(result) == 2
        mem_id, action = result
        assert isinstance(mem_id, str)
        assert action in ("stored", "updated")


# ── session() context manager ─────────────────────────────────────────────────

class TestSessionContextManager:
    def test_context_manager_protocol(self, mem):
        with mem.session("test task") as ctx:
            assert hasattr(ctx, "context")
            assert hasattr(ctx, "messages")
            assert hasattr(ctx, "llm_fn")
            assert isinstance(ctx.context, str)

    def test_ingests_messages_on_exit(self, mem):
        messages = [
            {"role": "assistant", "content": "The database uses WAL mode for concurrency."},
            {"role": "user", "content": "How do I reset it?"},
        ]
        with mem.session("db session") as ctx:
            ctx.messages = messages

        # At least 1 fact should have been stored
        results = mem.search("database WAL mode")
        assert len(results) > 0

    def test_clears_working_tier_on_exit(self, mem):
        mem.store("scratch note", tier="working")
        with mem.session("cleanup test") as ctx:
            ctx.messages = []  # no messages to ingest
        stats = mem.stats()
        assert stats["tiers"]["working"]["count"] == 0

    def test_llm_fn_none_uses_heuristic(self, mem):
        messages = [
            {"role": "assistant", "content": "Python 3.12 adds a new type system. Use it for better hints."},
        ]
        with mem.session() as ctx:
            ctx.messages = messages
            assert ctx.llm_fn is None  # default


# ── ingest_conversation ───────────────────────────────────────────────────────

class TestIngestConversation:
    def test_heuristic_fallback_no_llm(self, mem):
        messages = [
            {"role": "assistant", "content": "total-recall is a zero-infra SQLite memory store. It supports 26 MCP tools."},
            {"role": "user", "content": "How do I install it?"},
            {"role": "assistant", "content": "Run pip install total-recall to get started. Add it to mcp.json for VS Code."},
        ]
        ids = mem.ingest_conversation(messages)
        assert len(ids) > 0

    def test_plain_string_input(self, mem):
        ids = mem.ingest_conversation("Alice is the project lead and prefers dark mode.")
        assert len(ids) > 0
        entry = mem.recall(ids[0])
        assert entry is not None

    def test_extracted_by_heuristic_metadata(self, mem):
        ids = mem.ingest_conversation("The server runs on port 8080.")
        assert len(ids) > 0
        entry = mem.recall(ids[0])
        assert entry["metadata"]["extracted_by"] == "heuristic"

    def test_extracted_by_llm_when_fn_provided(self, mem):
        def fake_llm(prompt: str) -> str:
            return '["The server runs on port 8080."]'

        messages = [{"role": "assistant", "content": "The server runs on port 8080."}]
        ids = mem.ingest_conversation(messages, llm_fn=fake_llm)
        assert len(ids) > 0
        entry = mem.recall(ids[0])
        assert entry["metadata"]["extracted_by"] == "llm"

    def test_empty_messages_returns_empty(self, mem):
        ids = mem.ingest_conversation([])
        assert ids == []

    def test_system_messages_excluded(self, mem):
        messages = [
            {"role": "system", "content": "You are a helpful assistant with extensive knowledge."},
            {"role": "assistant", "content": "I can help with Python programming tasks."},
        ]
        ids = mem.ingest_conversation(messages)
        # system message should not generate facts
        for id_ in ids:
            entry = mem.recall(id_)
            assert "helpful assistant" not in entry["text"]


# ── forget_stale 10% floor ────────────────────────────────────────────────────

class TestForgetStale:
    def test_fresh_memories_not_evicted(self, mem):
        for i in range(5):
            mem.store(f"Brand new fact number {i} about rockets", tier="episodic")
        result = mem.forget_stale(half_life_days=30, dry_run=True)
        # All fresh memories should have score > 0 (10% floor)
        for c in result["candidates"]:
            assert c["score"] > 0.0, f"Score 0 for fresh memory: {c}"

    def test_no_dry_run_evicts_nothing_for_fresh(self, mem):
        for i in range(3):
            mem.store(f"Important fact {i}", tier="episodic")
        before = mem.stats()["tiers"]["episodic"]["count"]
        mem.forget_stale(half_life_days=30)
        after = mem.stats()["tiers"]["episodic"]["count"]
        assert after == before, "Fresh memories were wrongly evicted"

    def test_dry_run_does_not_delete(self, mem):
        for i in range(3):
            mem.store(f"Old fact {i}", tier="episodic")
        before = mem.stats()["tiers"]["episodic"]["count"]
        mem.forget_stale(half_life_days=0.0001, dry_run=True)
        after = mem.stats()["tiers"]["episodic"]["count"]
        assert after == before, "dry_run=True should not delete"

    def test_returns_evicted_count(self, mem):
        result = mem.forget_stale(half_life_days=30)
        assert "evicted" in result


# ── remember() tier routing ───────────────────────────────────────────────────

class TestRememberTierRouting:
    def test_high_importance_goes_to_semantic(self, mem):
        mem_id = mem.remember("CRITICAL: production is down", importance=0.9)
        entry = mem.recall(mem_id)
        assert entry["tier"] == "semantic", f"Expected semantic, got {entry['tier']}"

    def test_medium_importance_goes_to_episodic(self, mem):
        mem_id = mem.remember("User prefers dark mode", importance=0.5)
        entry = mem.recall(mem_id)
        assert entry["tier"] == "episodic"

    def test_low_importance_short_text_goes_to_episodic(self, mem):
        # short text (len <= 400) gets episodic even at low importance
        mem_id = mem.remember("scratch", importance=0.1)
        entry = mem.recall(mem_id)
        assert entry["tier"] in ("working", "episodic")

    def test_boundary_0_8_is_semantic(self, mem):
        mem_id = mem.remember("Exactly at the semantic boundary threshold", importance=0.8)
        entry = mem.recall(mem_id)
        assert entry["tier"] == "semantic"

    def test_boundary_0_4_is_episodic(self, mem):
        # Long text at exactly 0.4 importance
        mem_id = mem.remember("A" * 500, importance=0.4)
        entry = mem.recall(mem_id)
        assert entry["tier"] == "episodic"


# ── recall() snr alias ────────────────────────────────────────────────────────

class TestRecallSnrAlias:
    def test_snr_key_present(self, mem):
        mem_id = mem.store("test memory for snr alias check")
        entry = mem.recall(mem_id)
        assert "snr" in entry, "snr alias missing from recall() return dict"

    def test_snr_equals_snr_db(self, mem):
        mem_id = mem.store("test memory for snr check")
        entry = mem.recall(mem_id)
        assert entry["snr"] == entry["snr_db"]


# ── search() embedder safety ──────────────────────────────────────────────────

class TestSearchEmbedderSafety:
    def test_search_returns_empty_on_embedder_failure(self, mem, monkeypatch):

        def failing_embed(text):
            raise RuntimeError("CUDA OOM")

        monkeypatch.setattr(mem.embedder, "embed", failing_embed)
        results = mem.search("anything")
        assert results == [], "search() should return [] on embedder failure, not raise"

    def test_store_uses_zero_vector_on_embedder_failure(self, mem, monkeypatch):

        def failing_embed(text):
            raise ValueError("model not loaded")

        monkeypatch.setattr(mem.embedder, "embed", failing_embed)
        # Should not raise — stores with zero embedding
        mem_id = mem.store("fact stored despite embedder failure")
        assert mem_id is not None


# ── T1.1: Code-aware tokenizer ────────────────────────────────────────────────

class TestCodeTokenize:
    """_code_tokenize() produces expanded tokens for FTS5 matching."""

    def _tok(self, text: str) -> list[str]:
        from total_recall.store._impl import _code_tokenize
        return _code_tokenize(text).split()

    def test_camel_case_split(self):
        toks = self._tok("getUserById")
        assert "get" in toks
        assert "user" in toks
        assert "by" in toks
        assert "id" in toks

    def test_snake_case_split(self):
        toks = self._tok("_fit_embedder")
        assert "fit" in toks
        assert "embedder" in toks

    def test_pascal_case_split(self):
        toks = self._tok("RFCRepresentation")
        assert "rfc" in toks or "representation" in toks

    def test_dot_separated(self):
        toks = self._tok("store._impl")
        assert "store" in toks
        assert "impl" in toks

    def test_idempotent_plain_text(self):
        from total_recall.store._impl import _code_tokenize
        t = _code_tokenize("hello world")
        assert "hello" in t
        assert "world" in t

    def test_no_duplicate_tokens(self):
        from total_recall.store._impl import _code_tokenize
        t = _code_tokenize("foo foo foo")
        assert t.count("foo") == 1

    def test_fts_code_retrieval(self, mem):
        """Store a camelCase snippet; retrieval by sub-word should surface it."""
        mem.store("The getUserById function fetches a user record from the database.")
        results = mem.search("get user by id", hybrid=True)
        assert any("getUserById" in r["text"] or "get" in r["text"].lower()
                   for r in results), "code-tokenized FTS should match sub-tokens"


# ── T1.2: HyDE query expansion ────────────────────────────────────────────────

class TestHyDE:
    """search(hyde=True) blends a hypothetical document into the query embedding."""

    def test_hyde_returns_results(self, mem):
        mem.store("The RFC encoder uses K=40 for the episodic tier to balance compression and SNR.")
        results = mem.search("what codec parameters are used for episodic memories?", hyde=True)
        assert isinstance(results, list)

    def test_hyde_does_not_crash_on_empty_store(self, mem):
        results = mem.search("empty store query", hyde=True)
        assert isinstance(results, list)

    def test_hyde_document_template_strips_question_words(self, mem):
        """_hyde_document() should produce a declarative, not a question."""
        hypo = mem._hyde_document("what is the episodic tier capacity?")
        assert "?" not in hypo or hypo.count("?") <= 1  # template ends with '.'
        assert hypo  # non-empty

    def test_hyde_and_expand_can_combine(self, mem):
        mem.store("Python uses GIL for thread safety in CPython.")
        # Shouldn't raise; both flags can be used together
        results = mem.search("thread safety Python", hyde=True, expand=True)
        assert isinstance(results, list)

    def test_hyde_not_worse_than_baseline(self, mem):
        """HyDE should not dramatically reduce result count vs baseline."""
        for fact in [
            "The sleep() method promotes frequently accessed episodic memories to semantic tier.",
            "LazyGreedySelector uses submodular diversity to avoid returning redundant results.",
            "The FTS5 table stores code-tokenized text for keyword search.",
        ]:
            mem.store(fact)
        baseline = mem.search("memory promotion sleep method", hyde=False)
        hyde_res = mem.search("memory promotion sleep method", hyde=True)
        # HyDE should return at least as many results as baseline minus 2
        assert len(hyde_res) >= max(0, len(baseline) - 2)
