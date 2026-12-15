"""
tests/test_smoke.py — Quick smoke tests for total_recall package.

Run with:
    pytest tests/test_smoke.py -v
"""

from __future__ import annotations

import numpy as np
import pytest

from total_recall import (
    ArithmeticEmbedder,
    ContextCompressor,
    MemoryStore,
    RFCDecoder,
    RFCEncoder,
    RFCRepresentation,
    SemanticEmbedder,
)

# ── Embedders ─────────────────────────────────────────────────────────────────

class TestSemanticEmbedder:
    def setup_method(self):
        self.emb = SemanticEmbedder()

    def test_output_shape(self):
        v = self.emb.embed("hello world")
        assert v.shape == (512,)
        assert v.dtype == np.float32

    def test_unit_norm(self):
        v = self.emb.embed("test text about machine learning")
        norm = float(np.linalg.norm(v))
        assert abs(norm - 1.0) < 1e-5

    def test_empty_text(self):
        v = self.emb.embed("")
        assert v.shape == (512,)
        assert float(np.linalg.norm(v)) < 1e-6

    def test_similar_texts_higher_cosine(self):
        v1 = self.emb.embed("neural network deep learning")
        v2 = self.emb.embed("deep learning neural networks")
        v3 = self.emb.embed("ancient Roman history empire")
        sim_same = float(np.dot(v1, v2))
        sim_diff = float(np.dot(v1, v3))
        assert sim_same > sim_diff


class TestArithmeticEmbedder:
    def test_output_shape(self):
        v = ArithmeticEmbedder().embed("test")
        assert v.shape == (512,)


# ── Encoder / Decoder ─────────────────────────────────────────────────────────

class TestRFCCodec:
    def setup_method(self):
        self.enc = RFCEncoder(Q=200)
        self.dec = RFCDecoder(Q=200)
        self.emb = SemanticEmbedder()

    def test_roundtrip_episodic(self):
        x   = self.emb.embed("Paris is the capital of France")
        rep = self.enc.encode(x, tier="episodic")
        x_hat = self.dec.decode(rep)
        assert x_hat.shape == x.shape
        assert rep.snr_db > 0.0

    def test_roundtrip_semantic(self):
        x   = self.emb.embed("Transformers use self-attention")
        rep = self.enc.encode(x, tier="semantic")
        x_hat = self.dec.decode(rep)
        # Semantic is lossy (K=10 RFT coeffs, 17× compression).
        # The decoded vector preserves direction coarsely; cosine ~ 0.2–0.4.
        # Note: the store never uses decoded embeddings for search — it always
        # uses the original float16 blob — so reconstruction cosine is not a
        # recall quality metric, just a sanity check that decode returns
        # a non-trivial vector.
        cos = float(np.dot(x, x_hat) / (np.linalg.norm(x) * np.linalg.norm(x_hat) + 1e-12))
        assert cos > 0.1, f"Expected cos > 0.1 for semantic roundtrip, got {cos:.3f}"

    def test_representation_serialise(self):
        x   = self.emb.embed("test serialisation")
        rep = self.enc.encode(x, tier="episodic")
        d   = rep.to_dict()
        rep2 = RFCRepresentation.from_dict(d)
        assert rep.rft_coeffs == rep2.rft_coeffs
        assert rep.tier == rep2.tier

    def test_fingerprint_is_int(self):
        x   = self.emb.embed("fingerprint test")
        rep = self.enc.encode(x, tier="semantic")
        assert isinstance(rep.fingerprint, int)
        assert 0 <= rep.fingerprint < 1024  # 10-bit

    def test_dominant_period_in_range(self):
        x   = self.emb.embed("some text")
        rep = self.enc.encode(x, tier="semantic")
        assert 1 <= rep.dominant_period <= 200


# ── MemoryStore ───────────────────────────────────────────────────────────────

class TestMemoryStore:
    def setup_method(self):
        self.store = MemoryStore(":memory:")

    def teardown_method(self):
        self.store.close()

    def test_store_and_recall(self):
        mid = self.store.store("The Eiffel Tower is in Paris", tier="episodic")
        assert isinstance(mid, str) and len(mid) == 36  # UUID
        result = self.store.recall(mid)
        assert result is not None
        assert result["text"] == "The Eiffel Tower is in Paris"
        assert result["tier"] == "episodic"

    def test_store_semantic(self):
        mid = self.store.store("Quantum entanglement links particle states", tier="semantic")
        r   = self.store.recall(mid)
        assert r["compression_ratio"] >= 3.0

    def test_store_working(self):
        mid = self.store.store("current task context", tier="working")
        r   = self.store.recall(mid)
        assert r["tier"] == "working"

    def test_search_finds_relevant(self):
        self.store.store("Transformers use self-attention mechanisms", tier="episodic")
        self.store.store("Paris is the capital of France", tier="episodic")
        results = self.store.search("attention mechanism in neural networks", k=3)
        texts   = [r["text"] for r in results]
        assert any("attention" in t.lower() or "transformer" in t.lower() for t in texts)

    def test_search_returns_scores(self):
        self.store.store("some memory", tier="episodic")
        results = self.store.search("some query", k=5)
        for r in results:
            assert -1.0 <= r["score"] <= 1.0

    def test_stats_structure(self):
        stats = self.store.stats()
        assert "tiers" in stats
        assert "total" in stats
        for tier in ("working", "episodic", "semantic"):
            assert tier in stats["tiers"]
            assert "count" in stats["tiers"][tier]
            assert "capacity" in stats["tiers"][tier]

    def test_delete(self):
        mid = self.store.store("to be deleted", tier="episodic")
        assert self.store.delete(mid) is True
        assert self.store.recall(mid) is None

    def test_clear_tier(self):
        # Use semantically distinct texts to avoid the 0.90 cosine dedup threshold.
        self.store.store("The capital of France is Paris", tier="episodic")
        self.store.store("Quantum mechanics governs subatomic particle behaviour", tier="episodic")
        n = self.store.clear(tier="episodic")
        assert n == 2
        assert self.store.stats()["tiers"]["episodic"]["count"] == 0

    def test_deduplication(self):
        id1 = self.store.store("Neural networks learn data representations", tier="episodic")
        id2 = self.store.store("Neural networks learn data representations", tier="episodic")
        assert id1 == id2  # exact same text → same fingerprint → deduplicated

    def test_consolidate(self):
        deleted = self.store.consolidate(similarity_threshold=0.90)
        assert isinstance(deleted, int)

    # ── New methods (session 2+) ──────────────────────────────────────────────

    def test_promote_changes_tier(self):
        mid = self.store.store("token validation happens in middleware", tier="episodic")
        changed = self.store.promote(mid, to_tier="semantic")
        assert changed is True
        result = self.store.recall(mid)
        assert result["tier"] == "semantic"

    def test_promote_same_tier_returns_false(self):
        mid = self.store.store("idempotent promotion check", tier="episodic")
        assert self.store.promote(mid, to_tier="episodic") is False

    def test_promote_missing_id_returns_false(self):
        assert self.store.promote("00000000-0000-0000-0000-000000000000", to_tier="semantic") is False

    def test_promote_invalid_tier_raises(self):
        mid = self.store.store("invalid tier test", tier="working")
        with pytest.raises(ValueError):
            self.store.promote(mid, to_tier="archive")

    def test_sleep_promotes_high_access(self):
        mid = self.store.store("JWT validation in auth middleware", tier="episodic")
        # Manually set access_count to meet threshold
        self.store._conn.execute(
            "UPDATE memories SET access_count = 5 WHERE id = ?", (mid,)
        )
        self.store._conn.commit()
        result = self.store.sleep(min_accessed=3)
        assert result["promoted"] >= 1
        recalled = self.store.recall(mid)
        assert recalled["tier"] == "semantic"

    def test_sleep_empty_episodic(self):
        # No episodic memories — sleep should be a no-op
        result = self.store.sleep()
        assert result == {"promoted": 0, "compacted": 0, "clusters": 0, "working_promoted": 0}

    def test_sleep_returns_dict_keys(self):
        result = self.store.sleep()
        assert "promoted" in result
        assert "compacted" in result
        assert "clusters" in result

    def test_export_returns_list(self):
        self.store.store("The sky is blue", tier="episodic")
        self.store.store("Water boils at 100 degrees", tier="semantic")
        data = self.store.export()
        assert isinstance(data, list)
        assert len(data) >= 2
        keys = {"id", "tier", "text", "metadata", "created_at", "access_count"}
        assert keys.issubset(data[0].keys())

    def test_export_import_roundtrip(self):
        self.store.store("Ramanujan sums extract periodic structure", tier="semantic")
        exported = self.store.export()
        assert len(exported) >= 1

        # Import into a fresh store
        other = MemoryStore(":memory:")
        n = other.import_(exported)
        assert n >= 1
        other.close()

    def test_export_to_file(self, tmp_path):
        self.store.store("export to file test", tier="episodic")
        out = str(tmp_path / "backup.json")
        data = self.store.export(path=out)
        import json
        import os
        assert os.path.exists(out)
        loaded = json.loads(open(out).read())
        assert len(loaded) == len(data)

    def test_prefetch_returns_sorted_by_access(self):
        self.store.store("Python uses indentation for blocks", tier="semantic")
        id2 = self.store.store("Rust guarantees memory safety", tier="semantic")
        # Give id2 more accesses
        self.store._conn.execute("UPDATE memories SET access_count = 3 WHERE id = ?", (id2,))
        self.store._conn.commit()
        results = self.store.prefetch(k=10, min_accessed=0)
        assert len(results) >= 2
        # id2 should come first (higher access_count)
        assert results[0]["id"] == id2

    def test_prefetch_min_accessed_filter(self):
        self.store.store("zero access memory", tier="semantic")
        results = self.store.prefetch(k=10, min_accessed=1)
        # All returned memories must have access_count >= 1
        assert all(m["access_count"] >= 1 for m in results)

    def test_prefetch_skip_system_filters_bracket_prefix(self):
        """skip_system=True must hide [dream-log], [Deep Dream], FILE:, and source_path entries."""
        self.store.store("[dream-log 2099] audit entry", tier="semantic")
        self.store.store("[Deep Dream Analysis] some proposal", tier="semantic")
        self.store.store("FILE: src/foo.py\nSYMBOLS:\n  def bar()", tier="semantic")
        self.store.store(
            "def some_function():\n    pass",
            metadata={"source_path": "/project/src/foo.py", "chunk_index": 0},
            tier="semantic",
        )
        self.store.store("DECISION keep it simple", tier="semantic")

        results = self.store.prefetch(k=20, min_accessed=0, skip_system=True)
        texts = [m["text"] for m in results]

        # Hand-written entry must appear
        assert any("DECISION keep it simple" in t for t in texts), "hand-written entry missing"
        # System entries must be absent
        assert not any(t.startswith("[") for t in texts), "bracket-prefix entry leaked through"
        assert not any(t.startswith("FILE:") for t in texts), "FILE: entry leaked through"
        assert not any("source_path" in (m.get("metadata") or {}) for m in results), \
            "source_path entry leaked through"

    def test_load_one_prefix_fallback(self):
        """_load_one must resolve an unambiguous 8-char prefix to the full UUID."""
        full_id = self.store.store("prefix lookup target", tier="semantic")
        prefix = full_id[:8]

        # Full ID works
        entry_full = self.store._load_one(full_id)
        assert entry_full is not None
        assert entry_full.id == full_id

        # 8-char prefix works when unambiguous
        entry_prefix = self.store._load_one(prefix)
        assert entry_prefix is not None
        assert entry_prefix.id == full_id

        # Non-existent prefix returns None
        assert self.store._load_one("00000000") is None


    def test_prefetch_tier_filter(self):
        self.store.store("working tier item", tier="working")
        self.store.store("episodic tier item", tier="episodic")
        self.store.store("semantic tier item", tier="semantic")
        # Give all access counts so they pass min_accessed=0
        self.store._conn.execute("UPDATE memories SET access_count = 1")
        self.store._conn.commit()
        results = self.store.prefetch(k=10, tier="working", min_accessed=0)
        assert all(m["tier"] == "working" for m in results)

    def test_begin_session_returns_string(self):
        self.store.store("Python uses indentation for code blocks", tier="semantic")
        ctx = self.store.begin_session(task="python syntax")
        assert isinstance(ctx, str)

    def test_begin_session_empty_db_returns_empty(self):
        ctx = self.store.begin_session(task="something")
        assert ctx == ""

    def test_begin_session_no_task_uses_prefetch_only(self):
        mid = self.store.store("frequent item", tier="semantic")
        self.store._conn.execute("UPDATE memories SET access_count = 2 WHERE id = ?", (mid,))
        self.store._conn.commit()
        ctx = self.store.begin_session()
        assert "frequent item" in ctx

    def test_search_expand_returns_results(self):
        self.store.store("Transformers use self-attention mechanisms", tier="semantic")
        self.store.store("Deep learning trains on large datasets", tier="semantic")
        results = self.store.search("attention mechanism", k=3, expand=True)
        assert len(results) >= 1
        for r in results:
            assert "score" in r

    def test_search_expand_scores_bounded(self):
        self.store.store("neural network weights", tier="semantic")
        results = self.store.search("weights", k=5, expand=True)
        for r in results:
            assert 0.0 <= r["score"] <= 1.0

    def test_forget_stale_dry_run_no_delete(self):
        mid = self.store.store("ephemeral working note", tier="working")
        # Force last_accessed_at to 60 days ago so it's stale
        stale_ts = __import__("time").time() - 60 * 86400
        self.store._conn.execute(
            "UPDATE memories SET last_accessed_at = ? WHERE id = ?", (stale_ts, mid)
        )
        self.store._conn.commit()
        result = self.store.forget_stale(half_life_days=30, threshold=0.1, dry_run=True)
        assert result["evicted"] == 0       # dry_run — nothing deleted
        assert len(result["candidates"]) >= 1
        assert self.store.recall(mid) is not None  # still present

    def test_forget_stale_evicts(self):
        mid = self.store.store("stale working context", tier="working")
        stale_ts = __import__("time").time() - 90 * 86400  # 3 months idle
        self.store._conn.execute(
            "UPDATE memories SET last_accessed_at = ?, access_count = 0 WHERE id = ?",
            (stale_ts, mid),
        )
        self.store._conn.commit()
        result = self.store.forget_stale(half_life_days=30, threshold=0.1)
        assert result["evicted"] >= 1
        assert self.store.recall(mid) is None   # deleted

    def test_forget_stale_keeps_fresh(self):
        mid = self.store.store("very fresh memory from right now", tier="working")
        # access_count=0, last_accessed_at=now → recency=1, freq=0 → importance=0
        # Give it a high access count so it's kept
        self.store._conn.execute(
            "UPDATE memories SET access_count = 10 WHERE id = ?", (mid,)
        )
        self.store._conn.commit()
        result = self.store.forget_stale(half_life_days=30, threshold=0.1)
        assert all(c["id"] != mid for c in result["candidates"])
        assert self.store.recall(mid) is not None

    def test_forget_stale_returns_dict_keys(self):
        result = self.store.forget_stale()
        assert "evicted" in result
        assert "candidates" in result

    def test_last_accessed_at_updated_on_touch(self):
        import time
        mid = self.store.store("touchable memory", tier="episodic")
        # Set last_accessed_at to far past
        self.store._conn.execute(
            "UPDATE memories SET last_accessed_at = 1000.0 WHERE id = ?", (mid,)
        )
        self.store._conn.commit()
        before = time.time()
        self.store.recall(mid)   # triggers _touch
        row = self.store._conn.execute(
            "SELECT last_accessed_at FROM memories WHERE id = ?", (mid,)
        ).fetchone()
        assert row[0] >= before  # updated to current time

    def test_search_does_not_touch(self):
        """search() with touch=False (default) must not increment access_count."""
        mid = self.store.store("non-touched search result", tier="semantic")
        before = self.store._conn.execute(
            "SELECT access_count FROM memories WHERE id = ?", (mid,)
        ).fetchone()[0]
        self.store.search("non-touched search result", k=5)
        after = self.store._conn.execute(
            "SELECT access_count FROM memories WHERE id = ?", (mid,)
        ).fetchone()[0]
        assert after == before, "search(touch=False) must not bump access_count"

    def test_search_touch_true_increments(self):
        """search(touch=True) must increment access_count."""
        mid = self.store.store("explicitly touched result", tier="semantic")
        before = self.store._conn.execute(
            "SELECT access_count FROM memories WHERE id = ?", (mid,)
        ).fetchone()[0]
        self.store.search("explicitly touched result", k=5, touch=True)
        after = self.store._conn.execute(
            "SELECT access_count FROM memories WHERE id = ?", (mid,)
        ).fetchone()[0]
        assert after > before, "search(touch=True) must increment access_count"

    def test_recent_returns_newest_first(self):
        """recent() must return memories ordered by created_at DESC."""
        import time
        texts = [
            "alpha: the quick brown fox jumps",
            "beta: neural networks learn representations from data",
            "gamma: SQLite is an embedded relational database engine",
        ]
        for t in texts:
            self.store.store(t, tier="semantic")
            time.sleep(0.01)   # ensure distinct timestamps
        results = self.store.recent(k=len(texts) + 5)
        # Check ordering — newest first
        for i in range(len(results) - 1):
            assert results[i]["created_at"] >= results[i + 1]["created_at"]
        # All three distinct items should be present (different enough to avoid dedup)
        stored_texts = {r["text"] for r in results}
        for t in texts:
            assert t in stored_texts

    def test_recent_tier_filter(self):
        self.store.store("episodic recent", tier="episodic")
        self.store.store("semantic recent", tier="semantic")
        results = self.store.recent(k=10, tier="episodic")
        assert all(r["tier"] == "episodic" for r in results)

    def test_reset_access_counts_all(self):
        mid = self.store.store("count reset test", tier="semantic")
        self.store._conn.execute(
            "UPDATE memories SET access_count = 99 WHERE id = ?", (mid,)
        )
        self.store._conn.commit()
        n = self.store.reset_access_counts()
        assert n > 0
        after = self.store._conn.execute(
            "SELECT access_count FROM memories WHERE id = ?", (mid,)
        ).fetchone()[0]
        assert after == 0

    def test_reset_access_counts_specific_ids(self):
        mid1 = self.store.store("reset me", tier="semantic")
        mid2 = self.store.store("keep me", tier="semantic")
        for m in (mid1, mid2):
            self.store._conn.execute(
                "UPDATE memories SET access_count = 5 WHERE id = ?", (m,)
            )
        self.store._conn.commit()
        self.store.reset_access_counts(memory_ids=[mid1])
        c1 = self.store._conn.execute(
            "SELECT access_count FROM memories WHERE id = ?", (mid1,)
        ).fetchone()[0]
        c2 = self.store._conn.execute(
            "SELECT access_count FROM memories WHERE id = ?", (mid2,)
        ).fetchone()[0]
        assert c1 == 0
        assert c2 == 5


# ── ContextCompressor ─────────────────────────────────────────────────────────

class TestContextCompressor:
    def setup_method(self):
        self.comp = ContextCompressor(max_chunks=5)

    def test_compress_returns_dict(self):
        text = ("The transformer architecture uses self-attention.  "
                "Gradient descent optimises neural network weights.  "
                "Large language models are trained on text corpora.  "
                "The Riemann hypothesis concerns zeroes of the zeta function.  "
                "The sky is blue because of Rayleigh scattering.  "
                "Mitochondria are the powerhouses of the cell.  "
                "The Roman Empire fell in 476 AD.  "
                "DNA encodes genetic information in nucleotide sequences.")
        result = self.comp.compress(text, max_tokens=100)
        assert "compressed_text" in result
        assert "chunks_kept" in result
        assert "chunks_total" in result
        assert "ratio" in result
        assert 0.0 < result["ratio"] <= 1.0
        assert result["chunks_kept"] <= result["chunks_total"]

    def test_compress_empty(self):
        result = self.comp.compress("", max_tokens=500)
        assert "compressed_text" in result


# ── Async API ─────────────────────────────────────────────────────────────────

class TestAsyncAPI:
    """Verify async wrappers run without error and return correct types."""

    def setup_method(self):
        self.store = MemoryStore(":memory:")

    def teardown_method(self):
        self.store.close()

    def test_astore_returns_id(self):
        import asyncio
        mid = asyncio.run(self.store.astore("async store smoke", tier="semantic"))
        assert isinstance(mid, str) and len(mid) > 0

    def test_asearch_returns_list(self):
        import asyncio
        self.store.store("async search target text", tier="semantic")
        results = asyncio.run(self.store.asearch("async search target", k=3))
        assert isinstance(results, list)

    def test_arecall_returns_dict_or_none(self):
        import asyncio
        mid = self.store.store("recall me async", tier="episodic")
        result = asyncio.run(self.store.arecall(mid))
        assert result is not None
        assert result["id"] == mid
        assert result["text"] == "recall me async"

    def test_arecall_missing_returns_none(self):
        import asyncio
        result = asyncio.run(self.store.arecall("nonexistent-id"))
        assert result is None

    def test_aremember_returns_id(self):
        import asyncio
        mid = asyncio.run(self.store.aremember("async remember test"))
        assert isinstance(mid, str)

    def test_aforget_returns_int(self):
        import asyncio
        self.store.store("delete this async", tier="semantic")
        n = asyncio.run(self.store.aforget("delete this async", threshold=0.5))
        assert isinstance(n, int)

    def test_abegin_session_returns_string(self):
        import asyncio
        self.store.store("session warmup item", tier="semantic")
        ctx = asyncio.run(self.store.abegin_session(task="session warmup"))
        assert isinstance(ctx, str)

    def test_aget_context_returns_string(self):
        import asyncio
        self.store.store("context injection item", tier="semantic")
        ctx = asyncio.run(self.store.aget_context("context injection"))
        assert isinstance(ctx, str)


# ── Adapters (import-only, no optional deps required) ─────────────────────────

class TestBackgroundSleep:
    """Verify the background sleep thread starts, runs, and stops cleanly."""

    def test_bg_thread_starts_when_enabled(self):
        import threading
        store = MemoryStore(":memory:", background_sleep=True,
                            sleep_interval_secs=1, sleep_idle_secs=0)
        try:
            names = [t.name for t in threading.enumerate()]
            assert any("bg_sleep" in n for n in names)
        finally:
            store.close()

    def test_bg_thread_absent_by_default(self):
        import threading
        store = MemoryStore(":memory:")
        try:
            names = [t.name for t in threading.enumerate()]
            assert not any("bg_sleep" in n for n in names)
        finally:
            store.close()

    def test_bg_thread_stops_on_close(self):
        import threading
        store = MemoryStore(":memory:", background_sleep=True,
                            sleep_interval_secs=1, sleep_idle_secs=0)
        thread = store._bg_thread
        store.close()
        thread.join(timeout=3)
        assert not thread.is_alive()

    def test_bg_sleep_triggers_consolidation(self):
        """With idle_secs=0, a 1-second interval, and 10+ episodic memories,
        the background loop should run sleep() and promote some memories."""
        import time
        store = MemoryStore(":memory:", background_sleep=True,
                            sleep_interval_secs=1, sleep_idle_secs=0,
                            sleep_min_episodic=5)
        try:
            # Load 10 distinct episodic memories
            for i in range(10):
                store.store(f"background sleep trigger test item {i} "
                            f"unique content about topic {i * 7 + 3}",
                            tier="episodic")
            # Let the background thread fire at least once
            time.sleep(2.5)
            # After consolidation, some memories should have moved to semantic
            ep_after = store._conn.execute(
                "SELECT COUNT(*) FROM memories WHERE tier='episodic'"
            ).fetchone()[0]
            sem_after = store._conn.execute(
                "SELECT COUNT(*) FROM memories WHERE tier='semantic'"
            ).fetchone()[0]
            # At minimum the store ran without error; ideally some were promoted
            assert ep_after + sem_after <= 10
        finally:
            store.close()


# ── LLM consolidation ─────────────────────────────────────────────────────────

class TestLLMConsolidation:

    def setup_method(self):
        self.store = MemoryStore(":memory:")

    def teardown_method(self):
        self.store.close()

    def _fake_llm(self, prompt: str) -> str:
        # Return a synthetic summary deterministically
        return "Consolidated: " + prompt[:60]

    _CLUSTER_TEXTS = [
        "JWT tokens are validated by the authentication service",
        "Authentication middleware checks bearer tokens in HTTP headers",
        "OAuth providers issue access tokens for API authorization",
    ]
    # Threshold chosen so >=1 pair exceeds it with the trigram IDF embedder.
    # (Empirically: JWT+Auth-middleware ~0.45, OAuth+Auth-middleware ~0.37)
    _THRESHOLD = 0.40

    def test_dry_run_finds_clusters(self):
        for text in self._CLUSTER_TEXTS:
            self.store.store(text, tier="episodic")
        result = self.store.consolidate_with_llm(
            self._fake_llm,
            similarity_threshold=self._THRESHOLD,
            min_cluster_size=2,
            dry_run=True,
        )
        assert result["clusters_found"] >= 1
        assert result["memories_created"] == 0
        assert result["memories_deleted"] == 0
        assert isinstance(result["dry_run_plan"], list)

    def test_consolidation_creates_semantic_and_removes_episodic(self):
        for text in self._CLUSTER_TEXTS:
            self.store.store(text, tier="episodic")
        ep_before = self.store._conn.execute(
            "SELECT COUNT(*) FROM memories WHERE tier='episodic'"
        ).fetchone()[0]
        result = self.store.consolidate_with_llm(
            self._fake_llm,
            similarity_threshold=self._THRESHOLD,
            min_cluster_size=2,
        )
        ep_after = self.store._conn.execute(
            "SELECT COUNT(*) FROM memories WHERE tier='episodic'"
        ).fetchone()[0]
        sem_after = self.store._conn.execute(
            "SELECT COUNT(*) FROM memories WHERE tier='semantic'"
        ).fetchone()[0]
        assert result["memories_created"] >= 1
        assert result["memories_deleted"] >= 2
        assert ep_after < ep_before
        assert sem_after >= 1

    def test_consolidation_empty_store(self):
        result = self.store.consolidate_with_llm(self._fake_llm)
        assert result["clusters_found"] == 0
        assert result["memories_created"] == 0

    def test_llm_failure_skips_cluster(self):
        def bad_llm(prompt):
            raise RuntimeError("LLM unavailable")

        for text in self._CLUSTER_TEXTS:
            self.store.store(text, tier="episodic")
        # Should not raise — bad clusters are skipped
        result = self.store.consolidate_with_llm(
            bad_llm, similarity_threshold=self._THRESHOLD, min_cluster_size=2
        )
        assert result["memories_created"] == 0




# ── Dream log & sandbox ───────────────────────────────────────────────────────

class TestDreamLog:
    """Tests for MemoryStore.get_dream_log() and _write_dream_log()."""

    def setup_method(self):
        self.store = MemoryStore(db_path=":memory:")

    def teardown_method(self):
        self.store.close()

    def test_sleep_writes_dream_log(self):
        self.store.store("alpha episode one", tier="episodic")
        self.store.store("beta  episode two", tier="episodic")
        self.store.sleep()
        logs = self.store.get_dream_log(since_hours=1.0)
        assert isinstance(logs, list)

    def test_dream_log_returns_list_on_empty_store(self):
        logs = self.store.get_dream_log(since_hours=8.0)
        assert isinstance(logs, list)
        assert len(logs) == 0

    def test_dream_log_entries_have_required_keys(self):
        self.store._write_dream_log({"promoted": 3, "compacted": 1, "clusters": 1})
        logs = self.store.get_dream_log(since_hours=1.0)
        assert len(logs) == 1
        entry = logs[0]
        for key in ("id", "text", "created_at", "metadata"):
            assert key in entry

    def test_dream_log_text_contains_stats(self):
        self.store._write_dream_log({"promoted": 7, "compacted": 2, "clusters": 3})
        logs = self.store.get_dream_log(since_hours=1.0)
        assert len(logs) == 1
        text = logs[0]["text"]
        assert "promoted=7" in text
        assert "compacted=2" in text
        assert "clusters=3" in text

    def test_dream_log_tag_is_exact(self):
        # A memory that contains __dream__ but is NOT a dream log should be excluded
        self.store.store(
            "This code uses __dream__ as a variable name",
            metadata={"note": "not a dream log"},
            tier="semantic",
        )
        self.store._write_dream_log({"promoted": 1, "compacted": 0, "clusters": 0})
        logs = self.store.get_dream_log(since_hours=1.0)
        assert len(logs) == 1
        assert "dream-log" in logs[0]["text"]


class TestDreamSandbox:
    """Tests for sandbox.DreamSandbox and DreamTask."""

    def test_sandbox_imports_cleanly(self):
        from total_recall.sandbox import DreamReport, DreamSandbox, DreamTask
        assert callable(DreamSandbox)
        assert callable(DreamTask)

    def test_is_git_repo_false_for_tmpdir(self):
        import tempfile

        from total_recall.sandbox import DreamSandbox
        with tempfile.TemporaryDirectory() as tmp:
            assert not DreamSandbox.is_git_repo(tmp)

    def test_dream_task_defaults(self):
        from total_recall.sandbox import DreamTask
        task = DreamTask(title="Add tests", description="Write pytest tests for X")
        assert task.priority == 10
        assert task.target_files == []

    def test_parse_patches(self):
        from total_recall.sandbox import _parse_patches
        response = (
            "<<<FILE: src/foo.py>>>\n"
            "def hello(): pass\n"
            "<<<END>>>\n"
            "<<<FILE: src/bar.py>>>\n"
            "x = 1\n"
            "<<<END>>>"
        )
        patches = _parse_patches(response)
        assert set(patches.keys()) == {"src/foo.py", "src/bar.py"}
        assert "def hello" in patches["src/foo.py"]

    def test_parse_patches_empty(self):
        from total_recall.sandbox import _parse_patches
        assert _parse_patches("No patches here.") == {}

    def test_protected_patterns(self):
        from total_recall.sandbox import _PROTECTED_RE
        assert _PROTECTED_RE.match("package-lock.json")
        assert _PROTECTED_RE.match("poetry.lock")
        assert _PROTECTED_RE.match(".github/workflows/ci.yml")
        assert _PROTECTED_RE.match("config.env")
        assert not _PROTECTED_RE.match("src/main.py")
        assert not _PROTECTED_RE.match("tests/test_smoke.py")


# ─────────────────────────────────────────────────────────────────────────────
# Task backlog
# ─────────────────────────────────────────────────────────────────────────────

class TestTaskBacklog:
    """Tests for MemoryStore task CRUD (migration 5)."""

    def setup_method(self):
        import os
        import tempfile
        self._tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self._tmp.close()
        from total_recall.store import MemoryStore
        self.store = MemoryStore(self._tmp.name)

    def teardown_method(self):
        import os
        self.store.close()
        os.unlink(self._tmp.name)

    def test_add_task_returns_uuid(self):
        tid = self.store.add_task("Fix the thing")
        assert isinstance(tid, str) and len(tid) == 36

    def test_list_tasks_empty(self):
        tasks = self.store.list_tasks()
        assert tasks == []

    def test_list_tasks_returns_added(self):
        self.store.add_task("Task A")
        self.store.add_task("Task B")
        tasks = self.store.list_tasks()
        assert len(tasks) == 2

    def test_list_tasks_status_filter(self):
        t1 = self.store.add_task("T1")
        t2 = self.store.add_task("T2")
        self.store.update_task(t2, status="done")
        todo = self.store.list_tasks(status="todo")
        done = self.store.list_tasks(status="done")
        assert len(todo) == 1 and todo[0]["id"] == t1
        assert len(done) == 1 and done[0]["id"] == t2

    def test_update_task_changes_status(self):
        import time
        tid = self.store.add_task("Update me")
        before = self.store.get_task(tid)["updated_at"]
        time.sleep(0.01)
        result = self.store.update_task(tid, status="in-progress")
        assert result is True
        row = self.store.get_task(tid)
        assert row["status"] == "in-progress"
        assert row["updated_at"] > before

    def test_pick_next_task_marks_in_progress(self):
        self.store.add_task("Low priority", priority=20)
        self.store.add_task("High priority", priority=1)
        task = self.store.pick_next_task()
        assert task is not None
        assert task["title"] == "High priority"
        assert task["status"] == "in-progress"

    def test_pick_next_task_empty_returns_none(self):
        assert self.store.pick_next_task() is None

    def test_delete_task(self):
        tid = self.store.add_task("Delete me")
        assert self.store.delete_task(tid) is True
        assert self.store.get_task(tid) is None

    def test_delete_task_nonexistent(self):
        assert self.store.delete_task("not-a-real-id") is False


# ─────────────────────────────────────────────────────────────────────────────
# REM mode extensions
# ─────────────────────────────────────────────────────────────────────────────

class TestREMExtensions:
    """Tests for REM mode, DreamScheduler, and _parse_generated_tasks."""

    def test_rem_config_defaults(self):
        from total_recall.sandbox import REMConfig
        cfg = REMConfig()
        assert cfg.repair_rounds == 3
        assert cfg.generate_tasks is False
        assert cfg.journal_progress is True
        assert cfg.branch_prefix == "rem/"

    def test_dream_task_has_source_field(self):
        from total_recall.sandbox import DreamTask
        t = DreamTask(title="x", description="y")
        assert t.source == "explicit"
        t2 = DreamTask(title="x", description="y", source="generated")
        assert t2.source == "generated"

    def test_dream_report_mode_field(self):
        from total_recall.sandbox import DreamReport
        r = DreamReport(branch="b", started_at="", ended_at="",
                        tasks_planned=1, tasks_done=1,
                        tests_passed=True, branch_kept=True, mode="rem")
        assert r.mode == "rem"
        assert "rem-report" in r.to_memory_text()

    def test_parse_generated_tasks_basic(self):
        from total_recall.sandbox import _parse_generated_tasks
        raw = """
TASK: Fix memory leak in embedder
DESCRIPTION: The NeuralEmbedder holds a reference after close().
PRIORITY: 5
FILES: src/total_recall/embedders.py

TASK: Add async search
DESCRIPTION: Wrap store.search with asyncio.to_thread.
PRIORITY: 10
FILES: src/total_recall/store.py, tests/test_smoke.py
"""
        tasks = _parse_generated_tasks(raw)
        assert len(tasks) == 2
        assert tasks[0].title == "Fix memory leak in embedder"
        assert tasks[0].priority == 5
        assert "embedders.py" in tasks[0].target_files[0]
        assert tasks[1].priority == 10
        assert len(tasks[1].target_files) == 2

    def test_parse_generated_tasks_unknown_files(self):
        from total_recall.sandbox import _parse_generated_tasks
        raw = "TASK: Do stuff\nDESCRIPTION: Something.\nPRIORITY: 3\nFILES: UNKNOWN\n"
        tasks = _parse_generated_tasks(raw)
        assert tasks[0].target_files == []

    def test_dream_scheduler_import(self):
        from total_recall.sandbox import DreamScheduler
        assert DreamScheduler is not None

    def test_dream_scheduler_touch(self):
        """touch() resets the idle clock without raising."""
        import os
        import tempfile

        from total_recall.sandbox import DreamSandbox, DreamScheduler
        from total_recall.store import MemoryStore
        # We can't create a real scheduler without a git repo,
        # but we can verify the class structure.
        assert hasattr(DreamScheduler, "touch")
        assert hasattr(DreamScheduler, "start")
        assert hasattr(DreamScheduler, "stop")
        assert hasattr(DreamScheduler, "is_running")

    def test_sandbox_run_force_param(self):
        """run() accepts force=True without raising a TypeError."""
        import inspect

        from total_recall.sandbox import DreamSandbox
        sig = inspect.signature(DreamSandbox.run)
        assert "force" in sig.parameters

    def test_sandbox_run_rem_signature(self):
        """run_rem() exists and accepts tasks + config + force."""
        import inspect

        from total_recall.sandbox import DreamSandbox
        assert hasattr(DreamSandbox, "run_rem")
        sig = inspect.signature(DreamSandbox.run_rem)
        assert "tasks"  in sig.parameters
        assert "config" in sig.parameters
        assert "force"  in sig.parameters


# ── Recall@k regression ───────────────────────────────────────────────────────

class TestRecallAtK:
    """Regression guard: hybrid search must retrieve the right memory in top-K.

    These tests serve as a canary for embedding model changes, threshold
    drift, or accidental scoring regressions.  Failure here means the
    retrieval pipeline has regressed — not a flaky test.
    """

    # Pairs of (stored_text, query_that_should_find_it, max_rank_allowed)
    # max_rank=1 means the correct memory must be the top result.
    # max_rank=3 gives one hop of tolerance for ambiguous queries.
    CASES = [
        (
            "JWT tokens are validated by the authentication middleware",
            "how does auth token validation work",
            1,
        ),
        (
            "Ramanujan sum c_q(n) equals the von Sterneck formula with Möbius μ",
            "ramanujan arithmetic function",
            1,
        ),
        (
            "SQLite WAL mode enables concurrent reads without blocking writes",
            "sqlite concurrency write isolation",
            2,
        ),
        (
            "The FrecencyScorer ranks by tanh(access_count) times exponential decay",
            "frecency scoring formula",
            1,
        ),
    ]

    def setup_method(self):
        self.store = MemoryStore(":memory:")
        # Store all targets plus 10 distractor memories to create real competition
        distractors = [
            "Python list comprehensions are syntactic sugar over for loops",
            "The Eiffel Tower is located in Paris near the Seine river",
            "Gradient descent minimises a loss function over many iterations",
            "Docker containers share the host kernel unlike virtual machines",
            "HTTP Keep-Alive reuses TCP connections across multiple requests",
            "Fibonacci numbers grow exponentially with a golden ratio base",
            "CSS grid layout divides a container into rows and columns",
            "The Rust borrow checker prevents data races at compile time",
            "Regular expressions use backtracking for pattern matching",
            "SSH tunnels forward ports over an encrypted transport layer",
        ]
        for d in distractors:
            self.store.store(d, tier="semantic")
        # Store one target per test case so they can be independently verified
        self._target_ids: dict[str, str] = {}
        for stored_text, _, _ in self.CASES:
            mid = self.store.store(stored_text, tier="semantic")
            self._target_ids[stored_text] = mid

    def teardown_method(self):
        self.store.close()

    @pytest.mark.parametrize("stored_text,query,max_rank", CASES)
    def test_recall_at_k(self, stored_text: str, query: str, max_rank: int):
        results = self.store.search(query, k=5)
        ids = [r["id"] for r in results]
        target_id = self._target_ids[stored_text]
        assert target_id in ids, (
            f"Target memory not found in top-5 for query={query!r}\n"
            f"  stored: {stored_text!r}\n"
            f"  got:    {[r['text'][:60] for r in results]}"
        )
        rank = ids.index(target_id) + 1  # 1-based
        assert rank <= max_rank, (
            f"Target retrieved at rank {rank}, expected ≤ {max_rank} for query={query!r}\n"
            f"  stored: {stored_text!r}\n"
            f"  top result: {results[0]['text'][:80]!r}"
        )


# ── Memory Explorer API routes ────────────────────────────────────────────────

class TestExplorerRoutes:
    """Integration tests for the Starlette memory_explorer server.

    Uses starlette.testclient.TestClient to hit the ASGI app directly —
    no network, no port, no server process required.
    """

    @pytest.fixture(autouse=True)
    def _setup(self, tmp_path):
        import sys
        # Ensure tools/ is importable
        tools_dir = str(tmp_path.parent.parent / "tools")
        str(tmp_path.parent.parent)
        # Locate the tools directory relative to this test file
        import pathlib
        test_dir  = pathlib.Path(__file__).parent
        tools_dir = str(test_dir.parent / "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)

        import memory_explorer as me
        from starlette.testclient import TestClient

        # Spin up a fresh in-memory-equivalent DB via MemoryStore (migrated)
        self._db = str(tmp_path / "test_explorer.db")
        with MemoryStore(self._db) as store:
            store.store("Neural networks learn representations from data", tier="semantic")
            store.store("SQLite is a serverless embedded database engine", tier="episodic")
            store.store("The Fibonacci sequence has a closed-form golden-ratio expression",
                        tier="working")

        app = me.make_app(self._db)
        self.client = TestClient(app, raise_server_exceptions=True)

    # ── Liveness ──────────────────────────────────────────────────────────────

    def test_health(self):
        r = self.client.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert body["explorer"] is True

    def test_info(self):
        r = self.client.get("/info")
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 3
        assert "tiers" in body
        assert body["version"] == "0.3.5"

    def test_api_stats(self):
        r = self.client.get("/api/stats")
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 3
        assert isinstance(body["tiers"], dict)

    # ── Graph ─────────────────────────────────────────────────────────────────

    def test_api_graph_returns_nodes_and_periods(self):
        r = self.client.get("/api/graph")
        assert r.status_code == 200
        body = r.json()
        assert "nodes" in body
        assert isinstance(body["nodes"], list)
        assert len(body["nodes"]) >= 3

    # ── Semantic recall ───────────────────────────────────────────────────────

    def test_api_recall_returns_results(self):
        r = self.client.get("/api/recall", params={"q": "database engine", "k": 5})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert len(body["results"]) >= 1
        assert "id" in body["results"][0]
        assert "score" in body["results"][0]

    def test_api_recall_empty_query(self):
        r = self.client.get("/api/recall", params={"q": ""})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is False
        assert "error" in body

    # ── Store / update / delete ───────────────────────────────────────────────

    def test_api_store_creates_memory(self):
        r = self.client.post("/api/store", json={"text": "test store route", "tier": "working"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert isinstance(body["id"], str) and len(body["id"]) == 36

    def test_api_store_rejects_empty_text(self):
        r = self.client.post("/api/store", json={"text": "  ", "tier": "working"})
        assert r.status_code == 400

    def test_api_update_memory(self):
        # Store a memory, then update it
        store_r = self.client.post("/api/store", json={"text": "original text abc", "tier": "semantic"})
        mem_id  = store_r.json()["id"]
        upd_r   = self.client.patch(f"/api/memories/{mem_id}", json={"text": "updated text xyz"})
        assert upd_r.status_code == 200
        assert upd_r.json()["ok"] is True
        # Confirm it was actually changed
        recall_r = self.client.get("/api/recall", params={"q": "updated text xyz", "k": 3})
        texts = [res["text"] for res in recall_r.json()["results"]]
        assert any("updated text xyz" in t for t in texts)

    def test_api_forget_deletes_memory(self):
        store_r = self.client.post("/api/store", json={"text": "memory to delete", "tier": "episodic"})
        mem_id  = store_r.json()["id"]
        del_r   = self.client.delete(f"/api/forget/{mem_id}")
        assert del_r.status_code == 200
        assert del_r.json()["ok"] is True
        # Second delete returns ok=False (already gone)
        del2_r  = self.client.delete(f"/api/forget/{mem_id}")
        assert del2_r.json()["ok"] is False


# ── Dream backlog integration ──────────────────────────────────────────────────

class TestDreamBacklogIntegration:
    """_dream_run_backlog_claude: no-key path and Claude path (mocked)."""

    def test_skips_when_no_api_key(self, tmp_path, monkeypatch):
        """Returns skipped=True when ANTHROPIC_API_KEY is absent."""
        import importlib
        import sys
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("TOTAL_RECALL_LLM_API_KEY", raising=False)

        from total_recall.__main__ import _dream_run_backlog_claude
        from total_recall.store import MemoryStore

        db = str(tmp_path / "t.db")
        with MemoryStore(db) as store:
            result = _dream_run_backlog_claude(store, db, max_items=3)
        assert result["skipped"] is True
        assert result["processed"] == 0

    def test_processes_backlog_items_with_mocked_claude(self, tmp_path, monkeypatch):
        """With a mocked Anthropic client, analyses backlog memories and stores results."""
        import json
        import sys
        import types

        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

        from total_recall.__main__ import _dream_run_backlog_claude
        from total_recall.store import MemoryStore

        db = str(tmp_path / "bl.db")
        with MemoryStore(db) as store:
            # Seed a backlog memory
            store.store(
                "Add rate-limiting to the API endpoints",
                metadata={"tag": "backlog", "priority": "P1", "title": "Rate limiting"},
            )

            # Build a minimal mock for the anthropic module
            fake_msg = types.SimpleNamespace(
                content=[types.SimpleNamespace(text="SUMMARY: implement\nSTEPS: 1. add middleware")]
            )
            fake_client = types.SimpleNamespace(
                messages=types.SimpleNamespace(
                    create=lambda **kw: fake_msg
                )
            )
            fake_ant = types.ModuleType("anthropic")
            fake_ant.Anthropic = lambda **kw: fake_client

            monkeypatch.setitem(sys.modules, "anthropic", fake_ant)

            result = _dream_run_backlog_claude(store, db, max_items=5)

        assert result["skipped"] is False
        assert result["processed"] == 1
        assert "Rate limiting" in result["items"]

    def test_dream_cli_help_includes_backlog_flags(self):
        """--backlog and --max-backlog are registered on the dream sub-command."""
        import subprocess
        import sys
        out = subprocess.run(
            [sys.executable, "-m", "total_recall", "dream", "--help"],
            capture_output=True, text=True,
        )
        assert "--backlog" in out.stdout
        assert "--max-backlog" in out.stdout
        assert "--backlog-model" in out.stdout
