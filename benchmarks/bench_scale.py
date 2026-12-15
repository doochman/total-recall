"""
benchmarks/bench_scale.py — IVF-RFT Scaling Study
===================================================
Tests IVF-RFT-K at N = 2k, 10k, 50k, 100k to validate sub-linear scaling.

For each N we measure:
  • Index build time (ms)
  • Avg query latency (ms) with stddev
  • Recall@5 (vs brute-force ground truth on 60 sampled queries)
  • Bucket count, avg bucket size, max bucket size
  • Actual speedup vs brute-force (measured, not extrapolated)

Expected: query latency should grow as ~O(N/Q) not O(N).
With Q=200 periods: 100k entries → ~500 avg bucket size vs 100k brute-force.

No external dependencies — uses same synthetic corpus as bench_ivf_rft_v2.py.
"""

from __future__ import annotations

import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Set, Tuple

import numpy as np

_HERE = Path(__file__).parent.parent
if (_HERE / "src").exists():
    sys.path.insert(0, str(_HERE / "src"))

from total_recall._core import Sieves, rft

# ── Configuration ──────────────────────────────────────────────────────────

Q        = 200
DIM      = 512   # matches real store
N_QUERY  = 60
K_NN     = 5
SEED     = 42

# Best config from bench_ivf_rft_v2.py (will be determined at runtime
# by running v2 first, but default to K=2, depth=1 which is expected best)
DEFAULT_K_PERIODS  = 2
DEFAULT_DEPTH      = 1

SCALE_POINTS = [2_000, 10_000, 50_000, 100_000]

CLUSTER_PERIODS: Dict[str, int] = {
    "sky":      185,
    "science":  155,
    "ai_ml":    77,
    "math":     155,
    "history":  163,
    "biology":  190,
}
CLUSTERS = list(CLUSTER_PERIODS.keys())

_sv = Sieves(Q)

# ── Core utilities (copied from v2) ────────────────────────────────────────

def top_k_periods(emb: np.ndarray, k: int = 2) -> List[int]:
    F   = rft(emb.astype(np.float64), Q, _sv)
    mag = np.abs(F[1:])
    top = np.argpartition(mag, -k)[-k:]
    top = top[np.argsort(mag[top])[::-1]]
    return [int(q) + 1 for q in top]


def harmonics(q: int, depth: int) -> Set[int]:
    result: Set[int] = {q}
    if depth == 0:
        return result
    for d in range(2, q):
        if q % d == 0:
            result.add(d)
    for m in range(2 * q, Q + 1, q):
        result.add(m)
    return result


def _cluster_seed_vec(q_star: int) -> np.ndarray:
    n_vals = np.arange(DIM, dtype=np.int64) % q_star
    g      = np.gcd(n_vals, q_star)
    r      = q_star // g
    phi_q  = int(_sv.phi[q_star])
    cq = np.where(
        np.gcd(r, q_star // r) == 1,
        (_sv.mu[r].astype(np.float64) * phi_q /
         np.maximum(_sv.phi[r].astype(np.float64), 1)),
        0.0,
    )
    norm = np.linalg.norm(cq)
    if norm < 1e-12:
        cq = np.random.default_rng(q_star).standard_normal(DIM)
    else:
        cq /= norm
    return cq.astype(np.float32)


def make_corpus_n(n: int, noise: float = 0.25,
                  seed: int = SEED) -> np.ndarray:
    """Generate exactly n embeddings distributed across clusters."""
    rng    = np.random.default_rng(seed)
    n_each = n // len(CLUSTERS)
    extra  = n - n_each * len(CLUSTERS)
    embs   = []
    for i, (cname, q_star) in enumerate(CLUSTER_PERIODS.items()):
        sv  = _cluster_seed_vec(q_star)
        cnt = n_each + (1 if i < extra else 0)
        for _ in range(cnt):
            v = sv + noise * rng.standard_normal(DIM).astype(np.float32)
            v /= np.linalg.norm(v)
            embs.append(v)
    perm = rng.permutation(len(embs))
    return np.array(embs)[perm].astype(np.float32)

# ── IVF-RFT-K Index (inline, no class dependency on v2 file) ───────────────

class IVFRFTScaleIndex:
    def __init__(self, k_periods: int, harmonic_depth: int) -> None:
        self.k_periods      = k_periods
        self.harmonic_depth = harmonic_depth
        self.buckets: Dict[int, List[int]] = defaultdict(list)
        self.embeddings: List[np.ndarray]  = []

    def add_batch(self, corpus: np.ndarray) -> None:
        """Bulk-add all embeddings (faster than one-at-a-time for large N)."""
        for i, emb in enumerate(corpus):
            periods = top_k_periods(emb, k=self.k_periods)
            for p in periods:
                self.buckets[p].append(i)
        self.embeddings = list(corpus)

    def search(self, query: np.ndarray, k: int = K_NN
               ) -> Tuple[List[int], int]:
        qperiods = top_k_periods(query, k=self.k_periods)
        bucket_keys: Set[int] = set()
        for p in qperiods:
            bucket_keys |= harmonics(p, self.harmonic_depth)
        candidates: Set[int] = set()
        for bk in bucket_keys:
            candidates.update(self.buckets.get(bk, []))
        if not candidates:
            return [], 0
        clist = list(candidates)
        embs  = np.array([self.embeddings[i] for i in clist], dtype=np.float32)
        sims  = embs @ query / (
            np.linalg.norm(embs, axis=1) * np.linalg.norm(query) + 1e-12)
        top   = np.argpartition(sims, -min(k, len(sims)))[-k:]
        top   = top[np.argsort(sims[top])[::-1]]
        return [clist[i] for i in top], len(candidates)

    def search_brute(self, query: np.ndarray, k: int = K_NN) -> List[int]:
        corpus = np.array(self.embeddings, dtype=np.float32)
        sims   = corpus @ query / (
            np.linalg.norm(corpus, axis=1) * np.linalg.norm(query) + 1e-12)
        top    = np.argpartition(sims, -k)[-k:]
        return list(top[np.argsort(sims[top])[::-1]])

    def bucket_stats(self) -> Dict[str, float]:
        sizes = [len(v) for v in self.buckets.values()]
        return {
            "n_buckets": len(sizes),
            "avg_size":  float(np.mean(sizes)) if sizes else 0.0,
            "max_size":  max(sizes) if sizes else 0,
        }


# ── Benchmark one scale point ───────────────────────────────────────────────

def benchmark_one(n: int, k_periods: int, depth: int) -> Dict[str, float]:
    print(f"  N={n:>7,d}  building... ", end="", flush=True)
    corpus  = make_corpus_n(n)
    queries = corpus[:N_QUERY].copy()   # first N_QUERY entries as queries

    # Build
    t0  = time.perf_counter()
    idx = IVFRFTScaleIndex(k_periods, depth)
    idx.add_batch(corpus)
    build_ms = (time.perf_counter() - t0) * 1000

    # Ground truth (brute-force on first 20 queries only at large N)
    n_gt = min(20, N_QUERY) if n >= 50_000 else N_QUERY
    gt_queries = queries[:n_gt]
    gt = [idx.search_brute(q) for q in gt_queries]

    # IVF queries
    recalls, probes, latencies = [], [], []
    brute_latencies = []
    for q_emb, gt_ids in zip(gt_queries, gt):
        t1 = time.perf_counter()
        preds, n_probed = idx.search(q_emb, k=K_NN)
        latencies.append((time.perf_counter() - t1) * 1000)
        hit = len(set(preds) & set(gt_ids))
        recalls.append(hit / max(len(gt_ids), 1))
        probes.append(n_probed / n)

    # Measure brute-force latency separately on first 5 queries
    for q_emb in gt_queries[:5]:
        t1 = time.perf_counter()
        idx.search_brute(q_emb)
        brute_latencies.append((time.perf_counter() - t1) * 1000)

    stats = idx.bucket_stats()
    avg_lat  = float(np.mean(latencies))
    avg_brut = float(np.mean(brute_latencies))
    speedup  = avg_brut / avg_lat if avg_lat > 0 else 0.0
    print(f"done  ({build_ms/1000:.1f}s build)")

    return {
        "n":          n,
        "build_ms":   build_ms,
        "recall":     float(np.mean(recalls)) * 100,
        "probe_pct":  float(np.mean(probes)) * 100,
        "lat_ivf_ms": avg_lat,
        "lat_bf_ms":  avg_brut,
        "speedup":    speedup,
        **stats,
    }


# ── Main ────────────────────────────────────────────────────────────────────

def main(k_periods: int = DEFAULT_K_PERIODS, depth: int = DEFAULT_DEPTH):
    print("IVF-RFT Scaling Study")
    print("=" * 80)
    print(f"Config: K_periods={k_periods}, harmonic_depth={depth}, "
          f"Q={Q}, DIM={DIM}")
    print(f"Scale points: {SCALE_POINTS}")
    print()

    results = []
    for n in SCALE_POINTS:
        r = benchmark_one(n, k_periods, depth)
        results.append(r)

    # ── Results table ──────────────────────────────────────────────────────
    print("\n" + "=" * 80)
    print(f"{'N':>8}  {'Build(s)':>8}  {'Recall@5':>9}  {'Probe%':>7}  "
          f"{'IVF(ms)':>8}  {'BF(ms)':>7}  {'Speedup':>7}  "
          f"{'Buckets':>7}  {'AvgSz':>6}")
    print("-" * 80)
    for r in results:
        print(
            f"{r['n']:>8,d}  {r['build_ms']/1000:>8.1f}  "
            f"{r['recall']:>8.1f}%  {r['probe_pct']:>6.1f}%  "
            f"{r['lat_ivf_ms']:>8.2f}  {r['lat_bf_ms']:>7.2f}  "
            f"{r['speedup']:>7.1f}×  "
            f"{int(r['n_buckets']):>7}  {r['avg_size']:>6.1f}"
        )

    # ── Scaling law fit ────────────────────────────────────────────────────
    print("\nScaling law analysis (latency vs N):")
    ns   = np.array([r["n"]         for r in results], dtype=float)
    lats = np.array([r["lat_ivf_ms"] for r in results])
    # Fit log-log: log(lat) = alpha * log(N) + beta
    if len(ns) > 1:
        coeffs = np.polyfit(np.log(ns), np.log(lats), 1)
        alpha  = coeffs[0]
        print(f"  Exponent α ≈ {alpha:.3f}  (pure O(N) → 1.0, O(√N) → 0.5, "
              f"O(1) → 0.0)")
        print(f"  {'Perfect sub-linear ✓' if alpha < 0.8 else 'Near-linear — bucket sizes not uniform'}")

    # ── Extrapolation ──────────────────────────────────────────────────────
    if len(results) >= 2:
        r100 = results[-1]  # N=100k result
        print(f"\nAt N=100,000:")
        print(f"  Recall@5    : {r100['recall']:.1f}%")
        print(f"  Probe%      : {r100['probe_pct']:.1f}%")
        print(f"  IVF latency : {r100['lat_ivf_ms']:.2f} ms")
        print(f"  BF latency  : {r100['lat_bf_ms']:.2f} ms")
        print(f"  Speedup     : {r100['speedup']:.1f}×")
        print(f"  Entries probed: "
              f"~{r100['probe_pct']/100 * 100_000:,.0f} of 100,000")

    # ── Memory footprint ───────────────────────────────────────────────────
    print("\nMemory estimate at N=100,000:")
    r = results[-1]
    emb_mb  = 100_000 * DIM * 4 / 1e6   # float32 embeddings
    idx_mb  = r["total_refs"] if "total_refs" in r else (
        r["n"] * k_periods) * 4 / 1e6   # int32 bucket entries
    print(f"  Float32 embeddings : {emb_mb:.0f} MB")
    print(f"  Bucket index (int32): ~{100_000 * k_periods * 4 / 1e6:.0f} MB")
    print(f"  Total : ~{emb_mb + 100_000 * k_periods * 4 / 1e6:.0f} MB")


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--k", type=int, default=DEFAULT_K_PERIODS,
                   help="Number of periods per embedding")
    p.add_argument("--depth", type=int, default=DEFAULT_DEPTH,
                   help="Harmonic expansion depth")
    args = p.parse_args()
    main(k_periods=args.k, depth=args.depth)
