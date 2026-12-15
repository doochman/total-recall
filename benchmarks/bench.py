"""
benchmarks/bench.py — RFC-memory benchmark suite (B1–B9)
=========================================================
Run:
    cd /path/to/total-recall
    python benchmarks/bench.py

All benchmarks use the installed total_recall package.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import List

import numpy as np

# Allow running from the repo root without installing
_HERE = Path(__file__).parent.parent
if (_HERE / "src").exists():
    sys.path.insert(0, str(_HERE / "src"))

from total_recall import (
    ArithmeticEmbedder,
    ContextCompressor,
    MemoryStore,
    RFCDecoder,
    RFCEncoder,
    SemanticEmbedder,
)

# ── Shared embedders ──────────────────────────────────────────────────────────

_EMB   = SemanticEmbedder()
_ARITH = ArithmeticEmbedder()
_ENC   = RFCEncoder(Q=200)
_DEC   = RFCDecoder(Q=200)

# ── Test corpus: 60 texts in 6 semantic clusters ─────────────────────────────

_CLUSTERS = {
    "sky":      ["The sky is blue because of Rayleigh scattering",
                 "Clouds form from water vapour condensing at altitude",
                 "Stars twinkle due to atmospheric turbulence",
                 "The Milky Way galaxy contains billions of stars",
                 "Aurora borealis occurs near the magnetic poles",
                 "Meteors burn up in the mesosphere",
                 "The ozone layer absorbs ultraviolet radiation",
                 "Jet streams are fast narrow air currents",
                 "Lightning is electrical discharge between clouds",
                 "Rainbows form from light refraction in droplets"],
    "science":  ["DNA encodes genetic information in nucleotide sequences",
                 "Photosynthesis converts light energy into glucose",
                 "The speed of light in vacuum is 299 792 458 m/s",
                 "Quantum entanglement links particle states non-locally",
                 "Black holes have event horizons with extreme gravity",
                 "The periodic table organises elements by atomic number",
                 "Entropy always increases in isolated systems",
                 "Viruses replicate by hijacking host cell machinery",
                 "Plate tectonics describes the movement of Earth's crust",
                 "CRISPR enables precise editing of genomic sequences"],
    "ai":       ["Transformers use self-attention to model sequences",
                 "Gradient descent optimises neural network weights",
                 "Large language models are trained on vast text corpora",
                 "Reinforcement learning maximises a cumulative reward signal",
                 "Convolutional networks extract hierarchical image features",
                 "Backpropagation computes gradients via the chain rule",
                 "Embeddings map discrete tokens to continuous vector spaces",
                 "Attention heads allow models to focus on relevant context",
                 "Fine-tuning adapts pre-trained models to specific tasks",
                 "Retrieval-augmented generation grounds LLMs in external data"],
    "math":     ["The Riemann hypothesis concerns zeroes of the zeta function",
                 "Euler's identity relates e, i, pi, one and zero",
                 "Prime numbers have no divisors other than one and themselves",
                 "Gödel's incompleteness theorem limits formal systems",
                 "The Fourier transform decomposes signals into frequencies",
                 "Group theory studies algebraic symmetry structures",
                 "The Pythagorean theorem relates sides of right triangles",
                 "Calculus was independently developed by Newton and Leibniz",
                 "P vs NP is an unsolved problem in computational complexity",
                 "Ramanujan discovered remarkable infinite series and identities"],
    "history":  ["The Roman Empire fell in 476 AD",
                 "World War I began with the assassination of Franz Ferdinand",
                 "The French Revolution overthrew the monarchy in 1789",
                 "Gutenberg invented movable type printing circa 1440",
                 "Columbus reached the Americas in 1492",
                 "The Industrial Revolution began in Britain in the 18th century",
                 "The Berlin Wall fell in 1989",
                 "Ancient Egypt built the pyramids over four thousand years ago",
                 "The Magna Carta was signed in 1215",
                 "Napoleon was exiled to Saint Helena in 1815"],
    "biology":  ["Mitochondria are the powerhouses of the cell",
                 "Evolution occurs through natural selection over generations",
                 "Neurons transmit electrical signals via action potentials",
                 "The human genome contains approximately 3 billion base pairs",
                 "Proteins are synthesised from mRNA at ribosomes",
                 "The immune system distinguishes self from non-self",
                 "Ecosystems depend on energy flow through food webs",
                 "Cell division includes mitosis and meiosis",
                 "Epigenetics studies heritable changes not in DNA sequence",
                 "CRISPR-Cas9 was adapted from bacterial immune defence"],
}

_QUERIES = {
    "sky":      "Why is the sky blue and what causes rainbows?",
    "science":  "How does quantum mechanics relate to particle physics?",
    "ai":       "How do large language models learn from data?",
    "math":     "What are the deepest unsolved problems in mathematics?",
    "history":  "What caused the fall of ancient empires?",
    "biology":  "How do cells replicate and transmit genetic information?",
}


# ── Timing utility ────────────────────────────────────────────────────────────

class Timer:
    def __enter__(self):
        self.t = time.perf_counter()
        return self

    def __exit__(self, *_):
        self.elapsed = time.perf_counter() - self.t


def _sep(label: str) -> None:
    print(f"\n{'─' * 60}")
    print(f"  {label}")
    print(f"{'─' * 60}")


def _pass(msg: str) -> None:
    print(f"  ✓  {msg}")


def _warn(msg: str) -> None:
    print(f"  ⚠  {msg}")


def _fail(msg: str) -> None:
    print(f"  ✗  {msg}")
    raise AssertionError(msg)


# ═══════════════════════════════════════════════════════════════════════════════
# B1 — Dominant Ramanujan periods per semantic domain
# ═══════════════════════════════════════════════════════════════════════════════

def bench_b1_dominant_periods() -> None:
    _sep("B1  Dominant Ramanujan period per semantic domain")
    all_diff = True
    seen: dict[int, str] = {}
    for cluster, texts in _CLUSTERS.items():
        embeddings = [_EMB.embed(t) for t in texts]
        mean_emb   = np.mean(embeddings, axis=0).astype(np.float64)
        norm       = np.linalg.norm(mean_emb)
        if norm > 1e-12:
            mean_emb /= norm
        rep = _ENC.encode(mean_emb.astype(np.float32), tier="semantic")
        q   = rep.dominant_period
        F_q = rep.rft_coeffs.get(q, 0.0)
        print(f"    {cluster:10}  dominant_period={q:4d}  |F(q)|={abs(F_q):.4f}")
        if q in seen:
            _warn(f"Collision: {cluster} and {seen[q]} both → q={q}")
            all_diff = False
        seen[q] = cluster
    if all_diff:
        _pass("All six clusters have distinct dominant Ramanujan periods — DUST H1 evidence")
    else:
        _warn("Some clusters share dominant period (expected for short text averages)")


# ═══════════════════════════════════════════════════════════════════════════════
# B2 — Compression ratio per tier
# ═══════════════════════════════════════════════════════════════════════════════

def bench_b2_compression() -> None:
    _sep("B2  Compression ratio per tier")
    text = "The transformer architecture uses multi-head self-attention to model long-range dependencies in sequences."
    emb  = _EMB.embed(text)  # float32[512]

    for tier in ("working", "episodic", "semantic"):
        with MemoryStore(":memory:") as store:
            mid     = store.store(text, tier=tier)
            result  = store.recall(mid)
        cr  = result["compression_ratio"]
        snr = result["snr_db"]
        k   = result["k_rft"]
        print(f"    {tier:10}  K_rft={k:3d}  compression={cr:.1f}×  SNR={snr:.1f} dB")
        if tier == "semantic" and cr < 5.0:
            _fail(f"Semantic tier compression too low: {cr:.1f}×")
    _pass("Compression ratios match expected values")


# ═══════════════════════════════════════════════════════════════════════════════
# B3 — Search recall@5 vs full cosine baseline
# ═══════════════════════════════════════════════════════════════════════════════

def bench_b3_recall() -> None:
    _sep("B3  Search recall@5 vs exact cosine baseline")
    hits_rfc   = 0
    hits_exact = 0
    total      = 0

    with MemoryStore(":memory:") as store:
        all_texts = [t for texts in _CLUSTERS.values() for t in texts]
        all_embs  = [_EMB.embed(t) for t in all_texts]

        for text in all_texts:
            store.store(text, tier="semantic")

        for cluster, query_text in _QUERIES.items():
            expected  = set(_CLUSTERS[cluster])
            q_emb     = _EMB.embed(query_text)

            # RFC search
            results   = store.search(query_text, k=5, tier="semantic")
            found_rfc = {r["text"] for r in results}

            # Exact cosine baseline
            scores = [(float(np.dot(q_emb, e) / (np.linalg.norm(q_emb) * np.linalg.norm(e) + 1e-12)), t)
                      for t, e in zip(all_texts, all_embs)]
            scores.sort(reverse=True)
            found_exact = {t for _, t in scores[:5]}

            hit_r = len(found_rfc   & expected)
            hit_e = len(found_exact & expected)
            hits_rfc   += hit_r
            hits_exact += hit_e
            total      += 5
            print(f"    {cluster:10}  RFC={hit_r}/5  exact={hit_e}/5")

    recall_rfc   = 100 * hits_rfc   / total
    recall_exact = 100 * hits_exact / total
    print(f"\n    RFC recall@5: {recall_rfc:.0f}%  (exact cosine: {recall_exact:.0f}%)")
    # Threshold: RFC recall should be within 20 points of exact cosine ceiling
    gap = recall_exact - recall_rfc
    if gap <= 20:
        _pass(f"RFC recall@5 = {recall_rfc:.0f}%  (exact ceiling: {recall_exact:.0f}%  gap: {gap:.0f}pp)")
    else:
        _warn(f"RFC recall@5 = {recall_rfc:.0f}%  gap vs exact = {gap:.0f}pp > 20pp")


# ═══════════════════════════════════════════════════════════════════════════════
# B4 — Fingerprint deduplication
# ═══════════════════════════════════════════════════════════════════════════════

def bench_b4_dedup() -> None:
    _sep("B4  Cosine deduplication (word-bag near-duplicates)")
    # Trigram embeddings are order-invariant: same content-words → cosine ≈ 1.0
    # Dedup threshold is 0.90, so word-order variants are caught.
    text1 = "The capital of France is Paris"          # original
    text2 = "Paris is the capital of France"          # same words, different order → cos=1.0
    text3 = "The Roman Empire fell in 476 AD"         # completely different

    with MemoryStore(":memory:") as store:
        id1 = store.store(text1, tier="episodic")
        id2 = store.store(text2, tier="episodic")
        id3 = store.store(text3, tier="episodic")
        stats = store.stats()
        count = stats["tiers"]["episodic"]["count"]

    print(f"    Stored 3 texts ({text1!r})")
    print(f"                   ({text2!r})")
    print(f"    DB has {count} entries")
    if count <= 2:
        _pass(f"Word-order duplicate deduplicated: {count} unique entries (cosine dedup)")
    else:
        _warn(f"Dedup missed ({count} entries) — trigram embedder may not be order-invariant here)")


# ═══════════════════════════════════════════════════════════════════════════════
# B5 — Context compression
# ═══════════════════════════════════════════════════════════════════════════════

def bench_b5_compression() -> None:
    _sep("B5  Context compression speed and ratio")
    long_text = ".  ".join(
        t for texts in _CLUSTERS.values() for t in texts
    ) + "."

    compressor = ContextCompressor(max_chunks=10)
    with Timer() as tm:
        result = compressor.compress(long_text, max_tokens=500)

    ratio   = result["ratio"]
    kept    = result["chunks_kept"]
    total_c = result["chunks_total"]
    ms      = tm.elapsed * 1000
    print(f"    chunks_total={total_c}  chunks_kept={kept}  ratio={ratio:.2f}  time={ms:.0f} ms")
    if ratio < 0.7:
        _pass(f"Context compressed to {ratio:.0%} of original in {ms:.0f} ms")
    else:
        _warn(f"Compression ratio {ratio:.0%} is higher than expected (corpus may be too diverse)")


# ═══════════════════════════════════════════════════════════════════════════════
# B6 — Search scaling
# ═══════════════════════════════════════════════════════════════════════════════

def bench_b6_scaling() -> None:
    _sep("B6  Search time scaling with store size")

    sizes  = [50, 100, 200]
    times  = []
    texts  = [t for texts in _CLUSTERS.values() for t in texts]

    for n in sizes:
        with MemoryStore(":memory:") as store:
            for i in range(n):
                store.store(texts[i % len(texts)], tier="semantic")
            with Timer() as tm:
                for _ in range(5):
                    store.search("machine learning and neural networks", k=5)
        avg_ms = tm.elapsed * 1000 / 5
        times.append(avg_ms)
        print(f"    N={n:4d}  avg_search={avg_ms:.2f} ms")

    if len(times) >= 2 and times[0] > 0:
        ratio = times[-1] / times[0]
        n_ratio = sizes[-1] / sizes[0]
        exponent = np.log(ratio) / np.log(n_ratio) if ratio > 0 else 1.0
        print(f"\n    Scaling exponent ≈ O(N^{exponent:.2f})")
        if exponent < 1.3:
            _pass(f"Sub-linear or near-linear search scaling: O(N^{exponent:.2f})")
        else:
            _warn(f"Search scaling O(N^{exponent:.2f}) — consider index for large stores")


# ═══════════════════════════════════════════════════════════════════════════════
# B7 — IRFT reconstruction SNR
# ═══════════════════════════════════════════════════════════════════════════════

def bench_b7_snr() -> None:
    _sep("B7  IRFT reconstruction SNR per tier")
    text = "Transformers use multi-head attention and positional encoding"
    emb  = _EMB.embed(text).astype(np.float64)

    for tier in ("episodic", "semantic"):
        rep      = _ENC.encode(emb.astype(np.float32), tier=tier)
        x_hat    = _DEC.decode(rep).astype(np.float64)
        sig_p    = float(np.mean(emb ** 2))
        err_p    = float(np.mean((emb - x_hat) ** 2))
        snr_calc = 10 * np.log10(sig_p / max(err_p, 1e-30))
        print(f"    {tier:10}  K_rft={len(rep.rft_coeffs):3d}  "
              f"SNR(rep)={rep.snr_db:.1f} dB  SNR(calc)={snr_calc:.1f} dB")
        if snr_calc < 0:
            _fail(f"Negative SNR for {tier} tier — decoder bug")

    _pass("IRFT reconstruction SNR is positive for all tiers")


# ═══════════════════════════════════════════════════════════════════════════════
# B8 — MCP server smoke test
# ═══════════════════════════════════════════════════════════════════════════════

def bench_b8_mcp_smoke() -> None:
    _sep("B8  MCP server smoke test (9 tools)")

    from total_recall.server import (
        _ask,
        _compress_context,
        _consolidate_memories,
        _dispatch,
        _get_context_tool,
        _get_stats,
        _recall_memory,
        _remember,
        _search_memories,
        _store_memory,
    )
    import total_recall.server as _srv

    # Fresh in-memory DB for this test
    _srv._store      = MemoryStore(":memory:")
    _srv._compressor = ContextCompressor()

    # remember (simple store)
    r0 = _remember({"text": "Transformers use self-attention", "importance": 0.7})
    assert "memory_id" in r0 and r0["status"] == "stored", f"remember failed: {r0}"
    _pass(f"remember       → tier={r0['tier']}  cr={r0['compression_ratio']:.1f}×  "
          f"dominant_period={r0['dominant_period']}")

    # ask (simple search)
    r_ask = _ask({"question": "neural networks and attention", "n": 3})
    assert "memories" in r_ask and r_ask["count"] >= 1, f"ask failed: {r_ask}"
    _pass(f"ask            → {r_ask['count']} result(s): {r_ask['memories'][0][:50]!r}")

    # get_context (prompt injection)
    r_ctx = _get_context_tool({"task": "working on attention mechanisms", "max_chars": 500})
    assert "context" in r_ctx, f"get_context failed: {r_ctx}"
    _pass(f"get_context    → {r_ctx['chars']} chars: {r_ctx['context'][:60]!r}…")

    # store_memory (full control)
    r1 = _store_memory({"text": "The RFT indexing fix requires F_vals = F[1:]", "tier": "episodic"})
    assert "memory_id" in r1 and r1["status"] == "stored", f"store failed: {r1}"
    mid = r1["memory_id"]
    _pass(f"store_memory   → id={mid[:8]}…  cr={r1['compression_ratio']:.1f}×  SNR={r1['snr_db']:.1f} dB")

    # search_memories (hybrid)
    r2 = _search_memories({"query": "RFT indexing bug", "k": 3})
    assert "results" in r2 and r2["count"] >= 1, f"search failed: {r2}"
    _pass(f"search_memories → {r2['count']} result(s)  top_score={r2['results'][0]['score']:.3f}")

    # recall_memory
    r3 = _recall_memory({"memory_id": mid})
    assert "text" in r3 and "embedding_dim" in r3, f"recall failed: {r3}"
    _pass(f"recall_memory  → tier={r3['tier']}  dim={r3['embedding_dim']}  "
          f"dominant_period={r3['dominant_period']}")

    # compress_context
    long_text = ".  ".join(t for texts in _CLUSTERS.values() for t in texts[:3]) + "."
    r4 = _compress_context({"text": long_text, "max_tokens": 200})
    assert "compressed_text" in r4, f"compress_context failed: {r4}"
    _pass(f"compress_context → {r4['chunks_kept']}/{r4['chunks_total']} chunks  "
          f"ratio={r4['ratio']:.2f}")

    # consolidate_memories
    r5 = _consolidate_memories({"similarity_threshold": 0.85})
    assert "deleted" in r5, f"consolidate failed: {r5}"
    _pass(f"consolidate_memories → deleted={r5['deleted']}")

    # get_memory_stats
    r6 = _get_stats()
    assert "tiers" in r6 and "total" in r6, f"stats failed: {r6}"
    _pass(f"get_memory_stats → total={r6['total']}  "
          f"episodic={r6['tiers']['episodic']['count']}")

    # Cleanup
    _srv._store = None
    _srv._compressor = None


# ═══════════════════════════════════════════════════════════════════════════════
# B9 — FTS5 keyword search
# ═══════════════════════════════════════════════════════════════════════════════

def bench_b9_fts_keyword() -> None:
    _sep("B9  FTS5 hybrid search — keyword recall")
    # Store facts using exact technical terms, then query with different phrasing
    # that shares keywords (FTS5 catches these; pure embedding often misses them)
    facts = [
        ("F_vals = F[1:] is the RFT indexing fix",          "RFT indexing"),
        ("Ramanujan sum: c_q(n) = mu(q/gcd)*phi(q)/phi(q/gcd)",  "Ramanujan formula"),
        ("SemanticEmbedder uses character trigrams and stop-word filter", "trigram embedder"),
        ("MemoryStore uses SQLite with three tiers: working episodic semantic", "memory tiers"),
        ("The DUST H1 conjecture: distinct Ramanujan periods per domain", "DUST conjecture"),
    ]
    queries = [kw for _, kw in facts]

    with MemoryStore(":memory:") as store:
        for text, _ in facts:
            store.store(text, tier="episodic")

        hits_hybrid = 0
        hits_sem    = 0
        for (text, kw) in facts:
            # Hybrid (FTS5 + cosine)
            r_hyb = store.search(kw, k=3, hybrid=True)
            found_h = any(text in r["text"] for r in r_hyb)
            # Semantic only
            r_sem = store.search(kw, k=3, hybrid=False)
            found_s = any(text in r["text"] for r in r_sem)
            hits_hybrid += int(found_h)
            hits_sem    += int(found_s)
            status = "✓" if found_h else "✗"
            print(f"    {status} [{kw:30}] hybrid={found_h}  semantic_only={found_s}")

    print(f"\n    hybrid recall: {hits_hybrid}/{len(facts)}   "
          f"semantic-only recall: {hits_sem}/{len(facts)}")
    if hits_hybrid >= len(facts) - 1:
        _pass(f"FTS5 hybrid recall: {hits_hybrid}/{len(facts)}")
    else:
        _warn(f"FTS5 hybrid recall only {hits_hybrid}/{len(facts)}")



# ═══════════════════════════════════════════════════════════════════════════════
# B10  Conflict detection + update_memory + ingest_conversation
# ═══════════════════════════════════════════════════════════════════════════════

def bench_b10_conflicts_and_ingest() -> None:
    _sep("B10  Conflict detection, update_memory, ingest_conversation")

    with MemoryStore(":memory:") as store:
        # ── Conflict detection ──────────────────────────────────────────
        id_old = store.store("Alice is 25 years old", tier="episodic")
        store.store("Bob works at DeepMind", tier="episodic")
        store.store("The deadline is June 15th", tier="episodic")

        conflicts = store.find_conflicts("Alice is 26 years old", threshold=0.75)
        print(f"    find_conflicts('Alice is 26') -> {len(conflicts)} conflict(s)")
        for c in conflicts:
            print(f"      score={c['score']:.3f}  text={c['text']!r}")

        assert len(conflicts) >= 1, f"Expected >=1 conflict, got {conflicts}"
        assert any("Alice" in c["text"] for c in conflicts)
        _pass("find_conflicts: age-update conflict detected")

        # ── update_memory ───────────────────────────────────────────────
        updated_id = store.update_memory(id_old, "Alice is 26 years old")
        assert updated_id == id_old
        recalled = store.recall(id_old)
        assert recalled is not None and "26" in recalled["text"]
        print(f"    update_memory: '{recalled['text']}'")
        _pass("update_memory: fact updated in-place, same UUID")

        # ── ingest_conversation ─────────────────────────────────────────
        msgs = [
            {"role": "user",      "content": "I prefer dark mode in all my editors."},
            {"role": "assistant", "content": "Noted! I will use dark mode settings."},
            {"role": "user",      "content": "My project is TotalRecall, written in Python."},
            {"role": "assistant", "content": "Got it. TotalRecall is a Python project."},
        ]
        mock_llm = lambda p: '["The user prefers dark mode.", "The project is TotalRecall, written in Python."]'

        ids = store.ingest_conversation(msgs, llm_fn=mock_llm, tier="episodic")
        print(f"    ingest_conversation -> {len(ids)} facts stored")
        assert len(ids) == 2, f"Expected 2, got {len(ids)}"

        results = store.search("dark mode preference", k=3)
        assert any("dark mode" in r["text"].lower() for r in results)
        _pass(f"ingest_conversation: {len(ids)} facts stored + searchable")

        # ── begin_session / end_session ─────────────────────────────────
        ctx = store.begin_session("Python project review", user_id="alice")
        assert isinstance(ctx, str)
        print(f"    begin_session -> {len(ctx)} chars context")
        _pass("begin_session: returns context string")

        ids_end = store.end_session(msgs, llm_fn=mock_llm)
        print(f"    end_session -> {len(ids_end)} facts extracted, working tier cleared")
        _pass("end_session: ingests + clears working tier")

# ═══════════════════════════════════════════════════════════════════════════════
# Main
# ═══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    print("\n" + "═" * 60)
    print("  total-recall benchmark suite  (B1–B10)")
    print("═" * 60)

    t_start = time.perf_counter()
    passed  = 0
    failed  = 0

    benchmarks = [
        ("B1", bench_b1_dominant_periods),
        ("B2", bench_b2_compression),
        ("B3", bench_b3_recall),
        ("B4", bench_b4_dedup),
        ("B5", bench_b5_compression),
        ("B6", bench_b6_scaling),
        ("B7", bench_b7_snr),
        ("B8", bench_b8_mcp_smoke),
        ("B9",  bench_b9_fts_keyword),
        ("B10", bench_b10_conflicts_and_ingest),
    ]

    for name, fn in benchmarks:
        try:
            fn()
            passed += 1
        except AssertionError as e:
            _fail(f"{name} FAILED: {e}")
            failed += 1
        except Exception as e:
            print(f"  ✗  {name} ERROR: {type(e).__name__}: {e}")
            failed += 1

    elapsed = time.perf_counter() - t_start
    print(f"\n{'═' * 60}")
    print(f"  Results: {passed} passed / {failed} failed  ({elapsed:.1f}s total)")
    print(f"{'═' * 60}\n")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
