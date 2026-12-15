"""
total_recall/interfaces/prefetcher.py — Ramanujan Harmonic Cache Warmer.

Integer-exact cache warming via Ramanujan harmonic analysis: find the dominant period of when memories are read, and
load the ones due next before they are asked for.

Overview
--------
The RamanujanPrefetcher scans access-log history and predicts WHICH
memories a user is likely to access in the coming hours, based on
the dominant integer period extracted from their historical access
pattern via the Ramanujan Fourier Transform (RFT).

This is the *proactive* counterpart to RamanujanTemporalPrior (which
is *reactive* — it reweights candidates that are already in a search
result).  The prefetcher suggests memories to pre-load before the user
asks, enabling zero-latency context injection at session start.

Algorithm
---------
For each memory m with at least min_accesses entries in access_log:

1. Load all timestamps T = {t₁, t₂, ..., tₙ} from access_log.
2. Bin into daily signal: s[d] = |{tᵢ : ⌊tᵢ/86400⌋ = d}|.
3. Apply RFT up to Q days: F(q) = Σ_{d|gcd(n,q)} μ(q/d)·Σ_n s[n·d].
4. Dominant period: q* = argmax_{q=2..Q} |F(q)|.
5. Mean access phase: φ̄ = mean(tᵢ/86400 mod q*).
6. Phase score at time t:
     ψ(m, t) = exp(−½·(φ_dist(t) / (σ·q*))²)
   where φ_dist = circular distance of (t/86400 mod q*) from φ̄.
7. A memory is a warmup candidate iff ψ(m, t) > threshold.

The list is sorted by ψ (phase score) descending.  The caller
(begin_session or hive_server.py) decides how many to pre-load.

Key distinction from LRU/LFU/Frecency prefetching
---------------------------------------------------
• LRU/LFU use only access count and recency — no period detection.
• Frecency (exp-decay × tanh(count)) decays toward zero between
  accesses: a memory accessed every 7 days scores poorly on day 6.
• The Ramanujan prefetcher PEAKS on day 6 (one day before the
  predicted day-7 access) — it surfaces the memory BEFORE the user
  asks, rather than after.
• Because RFT extracts integer periods exactly (zero spectral leakage),
  a true 7-day cycle produces a single spike at q*=7.  The DFT of
  the same signal smears energy across bins 6, 7, 8 and must be
  windowed; no windowing is required here.

Usage
-----
    from total_recall.interfaces.prefetcher import RamanujanPrefetcher

    pf = RamanujanPrefetcher(store._conn)
    candidates = pf.get_warmup_candidates(now=time.time(), top_k=10)
    for c in candidates:
        print(c["memory_id"], c["q_star"], c["phase_score"])
"""

from __future__ import annotations

import math
import sqlite3
import time
from typing import Any

import numpy as np

from total_recall._core import Sieves
from total_recall._core import rft as _rft


class RamanujanPrefetcher:
    """
    Predict which memories will be accessed in the next *window_days* days
    using the dominant Ramanujan-Fourier period of each memory's access log.

    Parameters
    ----------
    conn : sqlite3.Connection
        Live database connection (shared with MemoryStore).
    Q : int
        Maximum period to search in days (default 30).
    min_accesses : int
        Minimum access-log entries required to make a prediction.
        Default 5 (≈ one work week of data).
    phase_sigma : float
        Width of the Gaussian warmup window as a fraction of q*.
        Default 0.3 = a memory is "warm" within ±30% of its period around
        the predicted access time.
    threshold : float
        Minimum phase score ψ to include a memory in warmup candidates.
        Default 0.35 (roughly ±1σ of the Gaussian window).
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        Q: int = 30,
        min_accesses: int = 5,
        phase_sigma: float = 0.30,
        threshold: float = 0.35,
    ) -> None:
        self._conn = conn
        self._Q = Q
        self._min_accesses = min_accesses
        self._phase_sigma = phase_sigma
        self._threshold = threshold
        self._sv = Sieves(Q)

    # ── Public API ────────────────────────────────────────────────────────────

    def get_warmup_candidates(
        self,
        now: float | None = None,
        top_k: int = 20,
    ) -> list[dict[str, Any]]:
        """
        Return up to *top_k* memory IDs whose Ramanujan period predicts
        they are likely to be accessed near *now*.

        Parameters
        ----------
        now : float | None
            Unix timestamp to evaluate predictions at.  Defaults to time.time().
        top_k : int
            Maximum number of candidates to return.

        Returns
        -------
        List of dicts sorted by phase_score descending, each with keys:
          memory_id        : str   — UUID of the memory
          q_star           : int   — dominant period in days
          phase_score      : float — ψ ∈ (threshold, 1.0]
          n_accesses       : int   — total entries in access_log
          strength         : float — |F(q*)| / Σ|F(q)|, ∈ [0, 1]
          next_predicted_ts: float — Unix ts of next predicted access
        """
        if now is None:
            now = time.time()

        # Find memories with enough access history (single aggregated query)
        rows = self._conn.execute(
            """
            SELECT memory_id, COUNT(*) AS n_acc
            FROM   access_log
            GROUP  BY memory_id
            HAVING n_acc >= ?
            """,
            (self._min_accesses,),
        ).fetchall()

        candidates: list[dict[str, Any]] = []

        for memory_id, n_acc in rows:
            ts_rows = self._conn.execute(
                "SELECT ts FROM access_log WHERE memory_id = ? ORDER BY ts",
                (memory_id,),
            ).fetchall()
            timestamps = [float(r[0]) for r in ts_rows]
            if len(timestamps) < self._min_accesses:
                continue

            result = self._predict(timestamps, now)
            if result is None:
                continue

            q_star, phase_score, strength, next_ts = result
            if phase_score >= self._threshold:
                candidates.append(
                    {
                        "memory_id": memory_id,
                        "q_star": q_star,
                        "phase_score": round(phase_score, 4),
                        "n_accesses": n_acc,
                        "strength": round(strength, 4),
                        "next_predicted_ts": round(next_ts, 1),
                    }
                )

        candidates.sort(key=lambda c: c["phase_score"], reverse=True)
        return candidates[:top_k]

    def period_spectrum(self, memory_id: str) -> dict[str, Any]:
        """
        Return the full RFT spectrum for a memory's access-log history.

        Useful for debugging and the research dashboard.  Returns {} if
        the memory has fewer than min_accesses log entries.

        Keys: q_star, strength, mean_phase_abs, n_accesses,
              spectrum (list of [q, |F(q)|] sorted by magnitude desc).
        """
        rows = self._conn.execute(
            "SELECT ts FROM access_log WHERE memory_id = ? ORDER BY ts",
            (memory_id,),
        ).fetchall()
        timestamps = [float(r[0]) for r in rows]
        if len(timestamps) < self._min_accesses:
            return {}

        t0 = timestamps[0]
        t_last = timestamps[-1]
        N_days = max(int((t_last - t0) / 86400) + 2, self._Q + 2)
        Q_eff = min(self._Q, N_days - 1)
        signal = _build_signal(timestamps, t0, N_days)
        F = _rft(signal, Q_eff, self._sv)

        spectrum = sorted(
            [[q, round(float(abs(F[q])), 6)] for q in range(2, Q_eff + 1)],
            key=lambda x: x[1],
            reverse=True,
        )

        q_star, mean_phase_abs, strength = _extract_period(
            timestamps, Q_eff, self._sv
        )

        return {
            "memory_id": memory_id,
            "q_star": q_star,
            "strength": round(strength, 4),
            "mean_phase_abs": round(mean_phase_abs, 4),
            "n_accesses": len(timestamps),
            "spectrum": spectrum[:20],
        }

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _predict(
        self,
        timestamps: list[float],
        now: float,
    ) -> tuple[int, float, float, float] | None:
        """
        Returns (q_star, phase_score, strength, next_predicted_ts) or None.

        phase_score is the Gaussian ψ(now) ∈ [0, 1].
        next_predicted_ts is the Unix ts of the next predicted access after now.
        """
        t0 = timestamps[0]
        t_last = timestamps[-1]
        N_days = max(int((t_last - t0) / 86400) + 2, self._Q + 2)
        Q_eff = min(self._Q, N_days - 1)

        if Q_eff < 2:
            return None

        q_star, mean_phase_abs, strength = _extract_period(
            timestamps, Q_eff, self._sv
        )
        if q_star <= 1 or strength < 0.05:
            return None

        current_phase = (now / 86400.0) % q_star
        raw_dist = abs(current_phase - mean_phase_abs)
        phase_dist = min(raw_dist, q_star - raw_dist)

        sigma_days = self._phase_sigma * q_star
        phase_score = math.exp(-0.5 * (phase_dist / sigma_days) ** 2)
        phase_score *= strength  # scale by how clear the dominant period is

        # Next predicted access: when current_phase next equals mean_phase_abs
        cycles_until = (mean_phase_abs - current_phase) % q_star
        next_ts = now + cycles_until * 86400.0

        return q_star, phase_score, strength, next_ts


# ── Module-level helpers (shared with scorer.py) ─────────────────────────────

def _build_signal(
    timestamps: list[float], t0: float, N_days: int
) -> np.ndarray:
    signal = np.zeros(N_days, dtype=np.float64)
    for ts in timestamps:
        d = min(int((ts - t0) / 86400), N_days - 1)
        signal[d] += 1.0
    return signal


def _extract_period(
    timestamps: list[float],
    Q_eff: int,
    sv: Sieves,
) -> tuple[int, float, float]:
    """
    Returns (q_star, mean_phase_abs, strength).

    q_star        — dominant period in days (≥ 2; 1 = no clear pattern)
    mean_phase_abs — mean absolute phase (days mod q*) from Unix epoch
    strength       — |F(q*)| / Σ|F(q)| for q=2..Q, ∈ [0, 1]
    """
    t0 = timestamps[0]
    t_last = timestamps[-1]
    N_days = max(int((t_last - t0) / 86400) + 2, Q_eff + 2)
    signal = _build_signal(timestamps, t0, N_days)
    F = _rft(signal, Q_eff, sv)

    mags = np.abs(F[2 : Q_eff + 1])
    total_mag = float(mags.sum())
    if total_mag < 1e-10:
        return 1, 0.0, 0.0

    q_star = int(np.argmax(mags)) + 2
    strength = float(mags[q_star - 2]) / total_mag

    epoch_days = [ts / 86400.0 for ts in timestamps]
    phases = [d % q_star for d in epoch_days]
    mean_phase_abs = float(np.mean(phases))

    return q_star, mean_phase_abs, strength
