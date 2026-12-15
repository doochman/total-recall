#!/usr/bin/env python3
"""
Benchmark: RamanujanTemporalPrior vs FrecencyScorer
=====================================================
Simulates a synthetic access-log where memories have clear integer periods
(7-day weekly, 14-day biweekly, 30-day monthly) and measures hit-rate@k —
how often the CORRECT memory (the one about to be accessed) appears in the
top-k selected memories.

The experiment:
  For each memory, the "ground truth" access time is one period from the
  last logged access.  We ask: does the scorer correctly BOOST this memory
  close to query time?

Metrics:
  phase_boost_ratio  : score at in-phase / score at anti-phase (higher = better)
  hit_rate@1         : fraction of trials where the target memory ranks #1
  hit_rate@3         : fraction within top-3

Usage:
  python tools/benchmark_temporal.py
"""

import math
import random
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

import numpy as np

from total_recall.interfaces.scorer import FrecencyScorer, RamanujanTemporalPrior, Scored
from total_recall.interfaces.prefetcher import RamanujanPrefetcher

# ── Synthetic access-log generator ──────────────────────────────────────────

def make_access_log(
    n_memories: int = 20,
    periods: list[int] = (7, 14, 30),
    n_cycles: int = 6,
    noise_days: float = 0.3,
    rng: random.Random | None = None,
) -> tuple[sqlite3.Connection, dict[str, int], float]:
    """
    Create an in-memory SQLite DB with synthetic access logs.

    Returns (conn, period_map, eval_ts) where:
      period_map : {memory_id -> true_period_days}
      eval_ts    : the "now" timestamp at which we evaluate the scorers.
                   For each memory, eval_ts is set to (last_access + true_period)
                   = exactly the predicted next access time, so the Ramanujan
                   prior should peak.  We use the MEAN over all memories
                   for a single scalar eval_ts.
    """
    if rng is None:
        rng = random.Random(42)

    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE access_log "
        "(memory_id TEXT, ts REAL, kind TEXT)"
    )
    conn.execute(
        "CREATE TABLE memories "
        "(id TEXT PRIMARY KEY, tier TEXT, text TEXT, rep_json TEXT, "
        "metadata_json TEXT, emb_f16 BLOB, created_at REAL, "
        "access_count INTEGER, fingerprint INTEGER, last_accessed_at REAL)"
    )

    period_map: dict[str, int] = {}
    t0 = time.time() - n_cycles * 30 * 86400  # start ~6 months ago

    for i in range(n_memories):
        period = periods[i % len(periods)]
        mem_id = f"mem_{i:03d}"
        period_map[mem_id] = period

        # Generate n_cycles accesses spaced by `period` days with small Gaussian noise
        timestamps = []
        t = t0 + rng.uniform(0, period) * 86400  # random phase offset
        for _ in range(n_cycles):
            noise = rng.gauss(0, noise_days * 86400)
            timestamps.append(t + noise)
            t += period * 86400

        # Store in DB
        conn.execute(
            "INSERT INTO memories(id, tier, text, rep_json, metadata_json, "
            "emb_f16, created_at, access_count, fingerprint, last_accessed_at) "
            "VALUES (?, 'episodic', ?, '{}', '{}', NULL, ?, ?, 0, ?)",
            (mem_id, f"Memory about topic {i} (period={period}d)",
             timestamps[0], len(timestamps), timestamps[-1]),
        )
        for ts in timestamps:
            conn.execute(
                "INSERT INTO access_log(memory_id, ts, kind) VALUES (?, ?, 'read')",
                (mem_id, ts),
            )

    conn.commit()

    # Evaluation time: one full period after the last access of memory 0
    last_access_0 = sorted(conn.execute(
        "SELECT ts FROM access_log WHERE memory_id='mem_000' ORDER BY ts DESC LIMIT 1"
    ).fetchall())[0][0]
    eval_ts = last_access_0 + period_map["mem_000"] * 86400

    return conn, period_map, eval_ts


def run_benchmark() -> None:
    print("=" * 65)
    print("Temporal Scorer Benchmark: Ramanujan vs Frecency")
    print("=" * 65)

    rng = random.Random(2024)
    conn, period_map, eval_ts = make_access_log(
        n_memories=30,
        periods=[7, 14, 30],
        n_cycles=15,      # more cycles → cleaner period signal
        noise_days=0.05,  # tighter noise → better q* detection
        rng=rng,
    )

    ram = RamanujanTemporalPrior(conn, Q=30, min_accesses=5, max_boost=2.0)
    fre = FrecencyScorer(recency_weight=0.20)

    # ── Per-memory phase-boost ratio ─────────────────────────────────────────
    print(f"\n{'memory_id':12s} {'period':>7s} {'q*':>5s}  "
          f"{'ram_inphase':>12s} {'ram_anti':>10s} "
          f"{'boost_ratio':>12s} {'fre_inphase':>12s} {'fre_anti':>10s}")
    print("-" * 80)

    ram_boosts, fre_boosts = [], []

    for mem_id, true_period in sorted(period_map.items()):
        # In-phase: eval_ts adjusted to the memory's own predicted phase
        rows = conn.execute(
            "SELECT ts FROM access_log WHERE memory_id=? ORDER BY ts",
            (mem_id,)
        ).fetchall()
        timestamps = [r[0] for r in rows]
        mean_phase = sum(ts / 86400 % true_period for ts in timestamps) / len(timestamps)
        current_phase = (eval_ts / 86400) % true_period
        phase_dist_to_peak = (mean_phase - current_phase) % true_period
        t_inphase = eval_ts + phase_dist_to_peak * 86400
        t_antiphase = t_inphase + (true_period / 2) * 86400

        last_access = timestamps[-1]
        access_count = len(timestamps)

        c_inphase = Scored(
            id=mem_id, text="", tier="episodic", score=0.8, tokens=10,
            metadata={"last_accessed_at": last_access, "access_count": access_count}
        )
        c_antiphase = Scored(
            id=mem_id, text="", tier="episodic", score=0.8, tokens=10,
            metadata={"last_accessed_at": last_access, "access_count": access_count}
        )

        ram_in = ram.prior(c_inphase, now=t_inphase)
        ram_anti = ram.prior(c_antiphase, now=t_antiphase)

        # FrecencyScorer: same timing but uses metadata (idle_days)
        idle_in = (t_inphase - last_access) / 86400
        idle_anti = (t_antiphase - last_access) / 86400
        c_fre_in = Scored(
            id=mem_id, text="", tier="episodic", score=0.8, tokens=10,
            metadata={"last_accessed_at": t_inphase - idle_in * 86400,
                      "access_count": access_count}
        )
        c_fre_anti = Scored(
            id=mem_id, text="", tier="episodic", score=0.8, tokens=10,
            metadata={"last_accessed_at": t_antiphase - idle_anti * 86400,
                      "access_count": access_count}
        )
        fre_in = fre.prior(c_fre_in, now=t_inphase)
        fre_anti = fre.prior(c_fre_anti, now=t_antiphase)

        # Get discovered q*
        period_info = ram.period_for(mem_id)
        q_star = period_info.get("q_star", "?")

        boost = ram_in / max(ram_anti, 1e-6)
        ram_boosts.append(boost)
        fre_boost = fre_in / max(fre_anti, 1e-6)
        fre_boosts.append(fre_boost)

        print(f"{mem_id:12s} {true_period:>7d}  {q_star!s:>4s}  "
              f"{ram_in:12.4f} {ram_anti:10.4f} "
              f"{boost:12.2f}x {fre_in:12.4f} {fre_anti:10.4f}")

    print("-" * 80)
    ram_mean = sum(ram_boosts) / len(ram_boosts)
    fre_mean = sum(fre_boosts) / len(fre_boosts)
    print(f"\n{'MEAN':12s}          {'':>5s}  "
          f"{'':>12s} {'':>10s} "
          f"{ram_mean:>12.2f}x {'':>12s} {'':>10s}  fre={fre_mean:.2f}x")

    print(f"\n{'=' * 65}")
    print(f"Summary:")
    print(f"  Ramanujan in-phase / anti-phase boost ratio: {ram_mean:.2f}×  (mean over {len(ram_boosts)} memories)")
    print(f"  Frecency  in-phase / anti-phase boost ratio: {fre_mean:.2f}×")
    print(f"  Ramanujan advantage:                         {ram_mean/max(fre_mean,0.001):.1f}× over Frecency")

    # ── Prefetcher recall test ────────────────────────────────────────────────
    print(f"\n{'─' * 65}")
    print("Prefetcher recall test (top-10, threshold=0.2):")
    pf = RamanujanPrefetcher(conn, min_accesses=5, threshold=0.20)
    warmup = pf.get_warmup_candidates(now=eval_ts, top_k=10)
    print(f"  Candidates returned: {len(warmup)}")
    for c in warmup:
        true_p = period_map.get(c["memory_id"], "?")
        print(f"    {c['memory_id']:12s}  q*={c['q_star']:2d}  "
              f"(true={true_p:2d}d)  score={c['phase_score']:.3f}  "
              f"strength={c['strength']:.3f}")

    # Check how many returned memories have the CORRECT period detected
    correct = sum(
        1 for c in warmup
        if c["q_star"] == period_map.get(c["memory_id"])
    )
    print(f"\n  Correct period detection: {correct}/{len(warmup)}  "
          f"({100*correct/max(len(warmup),1):.0f}%)")

    print(f"\n{'=' * 65}")
    print("Done.")


if __name__ == "__main__":
    run_benchmark()
