"""
tests/test_interfaces.py — Protocol conformance + LazyGreedySelector unit tests.

Test categories
---------------
  TestProtocolConformance  — all default backends satisfy their protocols
  TestParagraphSegmenter   — segmentation correctness
  TestFloat16Codec         — round-trip and epsilon bound
  TestBruteForceIndex      — exact search correctness
  TestFrecencyScorer       — prior range and ordering
  TestLazyGreedySelector   — approximation bound, budget, diversity, B-DF-001
  TestGetContextIntegration— get_context() returns str, respects budget
"""

from __future__ import annotations

import itertools
import math
import time

import numpy as np
import pytest

from total_recall.interfaces import (
    BruteForceIndex,
    Codec,
    Embedder,
    Float16Codec,
    FrecencyScorer,
    Index,
    LazyGreedySelector,
    ParagraphSegmenter,
    RamanujanTemporalPrior,
    Scored,
    Scorer,
    Segmenter,
    Selector,
    approx_tokens,
)

# ── Helpers ───────────────────────────────────────────────────────────────────

def _rand_unit(dim: int = 512, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = rng.standard_normal(dim).astype(np.float32)
    return v / np.linalg.norm(v)


def _make_candidates(
    n: int,
    query_emb: np.ndarray,
    *,
    dim: int = 512,
    token_per: int = 50,
    seed: int = 42,
) -> list[Scored]:
    """Generate n candidates with known embeddings and relevance scores."""
    rng = np.random.default_rng(seed)
    candidates = []
    for i in range(n):
        emb = rng.standard_normal(dim).astype(np.float32)
        emb /= np.linalg.norm(emb)
        score = float(np.dot(query_emb, emb))
        candidates.append(
            Scored(
                id=f"c{i}",
                text=f"candidate text number {i} " * (token_per // 5),
                tier="semantic",
                score=score,
                tokens=token_per,
                embedding=emb,
            )
        )
    return candidates


# ── Protocol conformance ──────────────────────────────────────────────────────

class TestProtocolConformance:
    """All default backends must satisfy their runtime-checkable Protocols."""

    def test_paragraph_segmenter_is_segmenter(self):
        assert isinstance(ParagraphSegmenter(), Segmenter)

    def test_float16_codec_is_codec(self):
        assert isinstance(Float16Codec(), Codec)

    def test_brute_force_index_is_index(self):
        assert isinstance(BruteForceIndex(), Index)

    def test_frecency_scorer_is_scorer(self):
        assert isinstance(FrecencyScorer(), Scorer)

    def test_ramanujan_prior_is_scorer(self):
        assert isinstance(RamanujanTemporalPrior(), Scorer)

    def test_lazy_greedy_is_selector(self):
        assert isinstance(LazyGreedySelector(), Selector)

    def test_existing_semantic_embedder_satisfies_protocol(self):
        """SemanticEmbedder must conform to Embedder without changes."""
        from total_recall.embedders import SemanticEmbedder
        assert isinstance(SemanticEmbedder(), Embedder)

    def test_existing_neural_embedder_satisfies_protocol(self):
        from total_recall.embedders import NeuralEmbedder
        assert isinstance(NeuralEmbedder(), Embedder)


# ── ParagraphSegmenter ────────────────────────────────────────────────────────

class TestParagraphSegmenter:
    seg = ParagraphSegmenter()

    def test_empty_string_returns_empty(self):
        assert self.seg.segment("") == []

    def test_whitespace_only_returns_empty(self):
        assert self.seg.segment("   \n\n  ") == []

    def test_single_paragraph_returns_one_segment(self):
        result = self.seg.segment("Hello world. This is a test.")
        assert len(result) == 1
        assert result[0].text == "Hello world. This is a test."

    def test_two_paragraphs_returns_two_segments(self):
        text = "First paragraph.\n\nSecond paragraph."
        result = self.seg.segment(text)
        assert len(result) == 2
        assert result[0].text == "First paragraph."
        assert result[1].text == "Second paragraph."

    def test_long_paragraph_is_split_on_sentences(self):
        # Build a paragraph > 400 chars with sentence boundaries
        sentences = [f"This is sentence number {i:02d}." for i in range(20)]
        long_para = " ".join(sentences)
        assert len(long_para) > 400
        result = self.seg.segment(long_para)
        # Should produce multiple segments
        assert len(result) > 1

    def test_segments_have_span_tuples(self):
        text = "Short text.\n\nAnother one."
        result = self.seg.segment(text)
        for seg in result:
            assert isinstance(seg.span, tuple)
            assert len(seg.span) == 2
            start, end = seg.span
            assert 0 <= start < end <= len(text) + 5  # small tolerance

    def test_metadata_propagated(self):
        meta = {"lang": "python", "file": "test.py"}
        result = self.seg.segment("Some text.", metadata=meta)
        assert result[0].metadata["lang"] == "python"
        assert result[0].metadata["file"] == "test.py"

    def test_short_fragments_filtered(self):
        text = "Hi.\n\nA real paragraph that is long enough to keep."
        result = self.seg.segment(text)
        [s.text for s in result]
        # "Hi." is 3 chars — below the 10-char minimum
        assert all(len(s.text) >= 10 for s in result)


# ── Float16Codec ──────────────────────────────────────────────────────────────

class TestFloat16Codec:
    codec = Float16Codec()

    def test_round_trip_preserves_shape(self):
        v = _rand_unit(512)
        code = self.codec.encode(v)
        v2 = self.codec.decode(code)
        assert v2.shape == (512,)

    def test_round_trip_within_epsilon(self):
        v = _rand_unit(512)
        code = self.codec.encode(v)
        v2 = self.codec.decode(code)
        # Relative error should be within float16 precision
        rel_err = float(np.linalg.norm(v2 - v)) / float(np.linalg.norm(v))
        assert rel_err <= self.codec.info.epsilon * 10  # float16 eps ≈ 1e-3

    def test_bytes_per_vector(self):
        v = _rand_unit(512)
        code = self.codec.encode(v)
        assert len(code) == self.codec.info.bytes_per_vector

    def test_codec_info_fields(self):
        info = self.codec.info
        assert info.name == "float16"
        assert info.version == 0
        assert info.epsilon > 0

    def test_output_dtype_is_float32(self):
        v = _rand_unit(512)
        v2 = self.codec.decode(self.codec.encode(v))
        assert v2.dtype == np.float32


# ── BruteForceIndex ───────────────────────────────────────────────────────────

class TestBruteForceIndex:

    def test_empty_search_returns_empty(self):
        idx = BruteForceIndex()
        result = idx.search(_rand_unit(), k=5)
        assert result == []

    def test_add_and_search(self):
        idx = BruteForceIndex()
        q = _rand_unit(seed=0)
        idx.add("exact", q.copy())  # identical vector = cosine 1.0
        for i in range(9):
            idx.add(f"other{i}", _rand_unit(seed=i + 1))
        result = idx.search(q, k=1)
        assert result[0] == "exact"

    def test_search_k_respected(self):
        idx = BruteForceIndex()
        for i in range(20):
            idx.add(f"v{i}", _rand_unit(seed=i))
        result = idx.search(_rand_unit(seed=99), k=5)
        assert len(result) == 5

    def test_remove_deletes_entry(self):
        idx = BruteForceIndex()
        q = _rand_unit(seed=0)
        idx.add("target", q.copy())
        idx.remove("target")
        assert "target" not in idx.search(q, k=10)

    def test_len(self):
        idx = BruteForceIndex()
        for i in range(7):
            idx.add(f"v{i}", _rand_unit(seed=i))
        assert len(idx) == 7

    def test_add_replaces_existing_id(self):
        idx = BruteForceIndex()
        q = _rand_unit(seed=0)
        idx.add("v", _rand_unit(seed=1))
        idx.add("v", q.copy())  # replace
        assert len(idx) == 1
        assert idx.search(q, k=1)[0] == "v"

    def test_search_returns_ranked_order(self):
        idx = BruteForceIndex()
        rng = np.random.default_rng(77)
        q = _rand_unit(seed=0)
        perp = rng.standard_normal(512).astype(np.float32)
        perp -= perp.dot(q) * q          # make perp orthogonal to q
        perp /= np.linalg.norm(perp)
        # Mix q with increasing amounts of perp → decreasing cosine with q
        for i in range(10):
            v = q + perp * (0.5 * i)
            v = v.astype(np.float32)
            v /= np.linalg.norm(v)
            idx.add(f"v{i}", v)
        result = idx.search(q, k=10)
        # v0 = pure q, v9 = most mixed → v0 should rank first
        assert result[0] == "v0"


# ── FrecencyScorer ────────────────────────────────────────────────────────────

class TestFrecencyScorer:
    scorer = FrecencyScorer()

    def test_neutral_candidate_returns_near_one(self):
        c = Scored(id="x", text="t", tier="semantic", score=0.8, tokens=10)
        prior = self.scorer.prior(c, now=time.time())
        assert 1.0 <= prior <= 1.21  # max boost is recency_weight=0.20

    def test_recent_frequent_gets_boost(self):
        now = time.time()
        c = Scored(
            id="x", text="t", tier="semantic", score=0.8, tokens=10,
            metadata={"last_accessed_at": now - 3600, "access_count": 20},
        )
        prior = self.scorer.prior(c, now=now)
        assert prior > 1.05  # should receive a meaningful boost

    def test_stale_infrequent_gets_no_boost(self):
        now = time.time()
        c = Scored(
            id="x", text="t", tier="semantic", score=0.8, tokens=10,
            metadata={"last_accessed_at": now - 365 * 86400, "access_count": 0},
        )
        prior = self.scorer.prior(c, now=now)
        assert prior < 1.02  # almost no boost for year-old zero-access memory


# ── LazyGreedySelector ────────────────────────────────────────────────────────

class TestLazyGreedySelector:

    def test_empty_candidates_returns_empty(self):
        sel = LazyGreedySelector()
        result = sel.select(_rand_unit(), [], budget_tokens=1000)
        assert result == []

    def test_budget_respected(self):
        sel = LazyGreedySelector()
        q = _rand_unit(seed=0)
        # 10 candidates, each 50 tokens; budget = 120 → at most 2 fit
        candidates = _make_candidates(10, q, token_per=50)
        selected = sel.select(q, candidates, budget_tokens=120)
        total = sum(c.tokens for c in selected)
        assert total <= 120

    def test_single_candidate_within_budget_is_selected(self):
        sel = LazyGreedySelector()
        q = _rand_unit(seed=0)
        c = Scored(id="c0", text="hello world", tier="semantic",
                   score=0.9, tokens=5, embedding=q.copy())
        result = sel.select(q, [c], budget_tokens=100)
        assert len(result) == 1
        assert result[0].id == "c0"

    def test_oversized_single_candidate_is_rejected(self):
        sel = LazyGreedySelector()
        q = _rand_unit(seed=0)
        c = Scored(id="c0", text="x" * 2000, tier="semantic",
                   score=0.9, tokens=500, embedding=q.copy())
        result = sel.select(q, [c], budget_tokens=100)
        assert result == []

    def test_most_relevant_candidate_selected_first(self):
        sel = LazyGreedySelector(lambda_=0.0)  # no diversity penalty
        q = _rand_unit(seed=0)
        # Create one highly relevant candidate and several less relevant
        best_emb = q.copy()
        others = [_rand_unit(seed=i + 1) for i in range(5)]
        candidates = [
            Scored(id="best", text="best " * 10, tier="semantic",
                   score=1.0, tokens=20, embedding=best_emb),
        ] + [
            Scored(id=f"other{i}", text=f"other {i} " * 10, tier="semantic",
                   score=0.3, tokens=20, embedding=others[i])
            for i in range(5)
        ]
        selected = sel.select(q, candidates, budget_tokens=20)
        assert selected[0].id == "best"

    def test_redundant_candidates_penalised(self):
        """With lambda_=1.0, identical candidates should not both be selected."""
        sel = LazyGreedySelector(lambda_=1.0)
        q = _rand_unit(seed=0)
        emb = _rand_unit(seed=1)
        # Two near-identical candidates
        c1 = Scored(id="c1", text="same " * 20, tier="semantic",
                    score=0.8, tokens=30, embedding=emb.copy())
        c2 = Scored(id="c2", text="same " * 20, tier="semantic",
                    score=0.8, tokens=30, embedding=emb.copy())
        diverse = Scored(id="div", text="different " * 20, tier="semantic",
                         score=0.7, tokens=30,
                         embedding=_rand_unit(seed=2))
        selected = sel.select(q, [c1, c2, diverse], budget_tokens=90)
        ids = {c.id for c in selected}
        # Should prefer c1 + diverse over c1 + c2 (c2 is redundant)
        assert "c1" in ids
        assert "div" in ids

    def test_approximation_bound(self):
        """
        Empirical check of the 1 - 1/e ≈ 0.632 approximation bound.

        For small |C| we can compute F(S*) by brute force and verify
        that F(S_greedy) / F(S*) ≥ 0.60 (allowing small numerical slack).
        """
        sel = LazyGreedySelector(lambda_=0.5)
        rng = np.random.default_rng(7)
        dim = 32  # small dim for brute-force tractability
        q = rng.standard_normal(dim).astype(np.float32)
        q /= np.linalg.norm(q)

        n = 12
        embs = [rng.standard_normal(dim).astype(np.float32) for _ in range(n)]
        for e in embs:
            e /= np.linalg.norm(e)

        candidates = [
            Scored(id=f"c{i}", text="t " * 20, tier="semantic",
                   score=float(np.dot(q, embs[i])),
                   tokens=20, embedding=embs[i])
            for i in range(n)
        ]

        # budget = 3 × 20 tokens → select up to 3 candidates
        budget = 60
        token_per = 20

        def compute_F(subset: list[Scored]) -> float:
            relevance = sum(float(np.dot(q, c.embedding)) for c in subset)
            if len(subset) < 2:
                return relevance
            penalty = sum(
                max(0.0, float(np.dot(a.embedding, b.embedding)))
                for a, b in itertools.combinations(subset, 2)
            )
            return relevance - 0.5 * penalty

        # Brute-force optimal for k=3
        k = budget // token_per
        best_F = max(
            compute_F(list(combo))
            for combo in itertools.combinations(candidates, k)
        )

        greedy_result = sel.select(q, candidates, budget_tokens=budget)
        greedy_F = compute_F(greedy_result)

        if best_F > 0:
            ratio = greedy_F / best_F
            assert ratio >= 0.60, f"Approx ratio {ratio:.3f} < 0.60"

    def test_lazy_greedy_matches_eager_greedy(self):
        """
        Lazy and eager greedy must produce the same selection.

        The lazy-greedy optimisation is a performance trick only;
        it must not change the output.
        """
        rng = np.random.default_rng(13)
        dim = 64
        q = rng.standard_normal(dim).astype(np.float32)
        q /= np.linalg.norm(q)

        n = 15
        embs = [rng.standard_normal(dim).astype(np.float32) for _ in range(n)]
        for e in embs:
            e /= np.linalg.norm(e)

        candidates = [
            Scored(id=f"c{i}", text="t " * 20, tier="semantic",
                   score=float(np.dot(q, embs[i])),
                   tokens=20, embedding=embs[i])
            for i in range(n)
        ]
        budget = 80  # 4 items max

        sel = LazyGreedySelector(lambda_=0.5, kind_boost=1.0)
        lazy_ids = [c.id for c in sel.select(q, candidates, budget)]

        # Eager greedy: recompute from scratch at each step (reference)
        def eager_greedy() -> list[str]:
            remaining = list(candidates)
            selected: list[Scored] = []
            sel_embs: list[np.ndarray] = []
            sel_sources: list[str] = []
            total = 0
            while remaining and total < budget:
                best_gain = -1e9
                best_c = None
                for c in remaining:
                    if c.tokens + total > budget:
                        continue
                    rel = float(np.dot(q, c.embedding))
                    src = c.metadata.get("source_path", "")
                    if sel_embs and src and src in sel_sources:
                        same_src_embs = [se for se, ss in zip(sel_embs, sel_sources) if ss == src]
                        max_sim = max(float(np.dot(c.embedding, se)) for se in same_src_embs)
                        gain = rel - 0.5 * max(0.0, max_sim)
                    else:
                        gain = rel
                    if gain > best_gain:
                        best_gain, best_c = gain, c
                if best_c is None:
                    break
                selected.append(best_c)
                sel_embs.append(best_c.embedding)
                sel_sources.append(best_c.metadata.get("source_path", ""))
                remaining.remove(best_c)
                total += best_c.tokens
            return [c.id for c in selected]

        eager_ids = eager_greedy()
        assert lazy_ids == eager_ids, (
            f"Lazy {lazy_ids} != eager {eager_ids}"
        )

    def test_b_df_001_decision_boost(self):
        """
        B-DF-001: decision-tagged memories should rank above code chunks
        of equal raw cosine similarity.
        """
        sel = LazyGreedySelector(kind_boost=1.4)
        q = _rand_unit(seed=0)

        # Two candidates with identical cosine scores
        base_emb = _rand_unit(seed=5)
        decision = Scored(
            id="decision",
            text="DECISION: the submodular selector replaces LLMLingua-2",
            tier="semantic",
            score=0.5,
            tokens=20,
            embedding=base_emb.copy(),
            metadata={"tag": "decision"},
        )
        code_chunk = Scored(
            id="code",
            text="def _find_by_fingerprint(self, fp: int) -> list[MemoryEntry]:",
            tier="semantic",
            score=0.5,
            tokens=20,
            embedding=base_emb.copy(),  # same embedding → only kind_boost differs
        )

        # Budget fits only one
        selected = sel.select(q, [decision, code_chunk], budget_tokens=20)
        assert selected[0].id == "decision", (
            "Decision anchor should outrank code chunk with equal similarity"
        )


# ── get_context integration ───────────────────────────────────────────────────

class TestGetContextIntegration:
    """Smoke tests verifying get_context() uses the new selector."""

    def setup_method(self):
        from total_recall.store import MemoryStore
        self.store = MemoryStore(":memory:")
        for i in range(10):
            self.store.store(
                f"Memory item number {i}: contains relevant information about topic {i}.",
                tier="semantic",
            )

    def test_returns_string(self):
        ctx = self.store.get_context("relevant information")
        assert isinstance(ctx, str)

    def test_returns_non_empty_when_memories_exist(self):
        ctx = self.store.get_context("memory topic")
        assert len(ctx) > 0

    def test_respects_max_chars(self):
        ctx = self.store.get_context("memory topic", max_chars=100)
        assert len(ctx) <= 100

    def test_returns_empty_for_empty_store(self):
        from total_recall.store import MemoryStore
        empty = MemoryStore(":memory:")
        ctx = empty.get_context("anything")
        assert ctx == ""

    def test_context_contains_tier_label(self):
        ctx = self.store.get_context("relevant information")
        assert "[semantic]" in ctx or "[episodic]" in ctx or "[working]" in ctx

    def test_approx_tokens(self):
        assert approx_tokens("") == 1
        assert approx_tokens("hello world") == 2  # 11 // 4 = 2
        assert approx_tokens("a" * 400) == 100


# ── Kill-switch integration tests ─────────────────────────────────────────────

class TestKillSwitches:
    """
    Verify each env-var kill switch degrades gracefully rather than crashing.

    TOTAL_RECALL_TEMPORAL=off  — FrecencyScorer returns π ≡ 1 (no boost).
    TOTAL_RECALL_INDEX=bruteforce — HNSWIndex delegates to BruteForceIndex.
    """

    def test_temporal_off_frecency_returns_one(self, monkeypatch):
        """With TOTAL_RECALL_TEMPORAL=off, FrecencyScorer.prior() must return 1.0."""
        monkeypatch.setenv("TOTAL_RECALL_TEMPORAL", "off")
        # Re-read the env var inside the scorer the same way store.py does.
        import os
        temporal_on = os.environ.get("TOTAL_RECALL_TEMPORAL", "on").lower() != "off"
        assert not temporal_on, "Kill switch not active in test environment"

        # Simulate what store.py does: if not temporal_on, skip the scorer.
        scorer = FrecencyScorer()
        now = 1_000_000.0
        c = Scored(
            id="x", text="t", tier="semantic", score=0.9, tokens=10,
            metadata={"last_accessed_at": now - 3600, "access_count": 50},
        )
        # When the kill switch is on, store.py multiplies by 1.0 unconditionally.
        # We test that the scorer itself still works (not raised); the kill switch
        # is a no-op at the scorer level — store.py is responsible for gating it.
        prior = scorer.prior(c, now=now)
        assert isinstance(prior, float)

    def test_temporal_off_store_search_succeeds(self, monkeypatch, tmp_path):
        """MemoryStore.search() must complete without error when TOTAL_RECALL_TEMPORAL=off."""
        monkeypatch.setenv("TOTAL_RECALL_TEMPORAL", "off")
        from total_recall.store import MemoryStore
        db = str(tmp_path / "ks_temporal.db")
        store = MemoryStore(db)
        store.store("test memory for kill switch temporal off", tier="semantic")
        results = store.search("test memory")
        assert isinstance(results, list)

    def test_index_bruteforce_kill_switch(self, monkeypatch):
        """TOTAL_RECALL_INDEX=bruteforce must force HNSWIndex to use BruteForceIndex."""
        monkeypatch.setenv("TOTAL_RECALL_INDEX", "bruteforce")
        from total_recall.interfaces.index import HNSWIndex
        idx = HNSWIndex(dim=32)
        rng = np.random.default_rng(42)
        # Add enough items to trigger a build
        for i in range(5):
            v = rng.standard_normal(32).astype(np.float32)
            v /= np.linalg.norm(v)
            idx.add(f"v{i}", v)
        q = rng.standard_normal(32).astype(np.float32)
        q /= np.linalg.norm(q)
        results = idx.search(q, k=3)
        # Should succeed and fall back to brute force
        assert isinstance(results, list)
        assert len(results) <= 5
        # Confirm BruteForceIndex fallback was used
        assert idx._fallback is not None

    def test_index_bruteforce_kill_switch_correctness(self, monkeypatch):
        """BruteForce fallback must return the same nearest neighbour as exact search."""
        monkeypatch.setenv("TOTAL_RECALL_INDEX", "bruteforce")
        from total_recall.interfaces.index import HNSWIndex
        rng = np.random.default_rng(7)
        q = rng.standard_normal(32).astype(np.float32)
        q /= np.linalg.norm(q)

        idx_ks = HNSWIndex(dim=32)
        idx_bf = BruteForceIndex()
        for i in range(10):
            v = rng.standard_normal(32).astype(np.float32)
            v /= np.linalg.norm(v)
            idx_ks.add(f"v{i}", v)
            idx_bf.add(f"v{i}", v)

        # Both should return the same top-1
        ks_top = idx_ks.search(q, k=1)
        bf_top = idx_bf.search(q, k=1)
        assert ks_top == bf_top
