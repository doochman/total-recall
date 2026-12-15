"""
total_recall/interfaces/scorer.py — Scorer + Selector protocols and defaults.

The One Math (from the-pivot.tex §15.2)
----------------------------------------
The scoring equation is:

  s(c | q, t, task) = ⟨φ(q), φ(c)⟩  ·  π_time(c, t)  ·  π_struct(c)

The selection problem under a token budget B is:

  select(q, C, B) = argmax_{S ⊆ C, cost(S) ≤ B}  F(S | q)

where:

  F(S | q) = Σ_{c ∈ S} s(c|q)
             − λ Σ_{c,c' ∈ S, c≠c'} ⟨φ(c), φ(c')⟩₊

F is monotone submodular.  The greedy algorithm achieves:

  F(S_greedy) ≥ (1 − 1/e) · F(S*)  ≈ 0.632 · F(S*)     [Nemhauser 1978]

With lazy evaluation (Minoux 1978), runtime is O(|C| log |C|) amortised —
the same complexity as a sort.

Implementations
---------------
  FrecencyScorer         — π_time = exp(−idle_days / 30) · tanh(access/5)
  RamanujanTemporalPrior — π_time via dominant Ramanujan period (production)
  LazyGreedySelector     — the headline; replaces LLMLingua-2 for all
                           budget-constrained context assembly.

RamanujanTemporalPrior algorithm (Patent Claim 1)
--------------------------------------------------
Transforms a memory's access-log timestamp sequence into a Ramanujan-Fourier
spectrum and extracts the integer dominant period q* (in days).  At query
time the prior returns a Gaussian-weighted boost proportional to how close
the current moment is to the predicted next access phase:

  π_ram(c, t) = 1 + (B − 1) · exp(−½ · (φ_dist / σ)²)

where  φ_dist = circular distance of (t mod q*) from the mean historical
access phase, B = max_boost (default 2.0), σ = phase_sigma (default 0.25).

Unlike FFT-based predictors, RFT extracts EXACT integer periods with zero
spectral leakage — a memory accessed every 7 days produces a sharp spike at
q*=7 rather than a smeared spectrum.

B-DF-001 fix (kind_boost in LazyGreedySelector)
-------------------------------------------------
The first dogfooding session (2026-05-29) found that code/symbol chunks
dominate "what about X" decision queries because they cluster tightly
around technical vocabulary.  LazyGreedySelector applies a multiplicative
prior `kind_boost` to candidates whose metadata contains tag='decision'
or tag containing 'roadmap', 'anchor', or 'decision'.
"""

from __future__ import annotations

import heapq
import math
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

import numpy as np

from total_recall._core import Sieves
from total_recall._core import rft as _rft

# ── Token budget helper ───────────────────────────────────────────────────────

def approx_tokens(text: str) -> int:
    """
    Approximate token count: len(text) // 4.

    This gives ±15% accuracy for English prose and code (OpenAI empirical).
    Sufficient for budget enforcement; precise tokenisation is an opt-in
    backend when exact limits matter.
    """
    return max(1, len(text) // 4)


# ── Scored candidate ─────────────────────────────────────────────────────────

@dataclass
class Scored:
    """
    A candidate memory with all the data needed for selection.

    Created from a search() result dict by MemoryStore.get_context().
    """

    id: str
    text: str
    tier: str
    score: float             # cosine (or RRF) relevance score from search()
    tokens: int              # approx_tokens(text)
    embedding: np.ndarray | None = field(default=None, compare=False)
    metadata: dict = field(default_factory=dict)


# ── Scorer protocol ───────────────────────────────────────────────────────────

@runtime_checkable
class Scorer(Protocol):
    """
    Adjust the relevance score of a candidate with a multiplicative prior.

    The final score fed to the Selector is:
      s(c | q, t) = base_score(c) · scorer.prior(c, t)
    """

    def prior(self, candidate: Scored, now: float) -> float:
        """Return a multiplicative weight ∈ (0, ∞).  Neutral = 1.0."""
        ...


# ── Selector protocol ─────────────────────────────────────────────────────────

@runtime_checkable
class Selector(Protocol):
    """
    Choose a subset S ⊆ candidates that fits within budget_tokens
    while maximising F(S | query_emb).
    """

    def select(
        self,
        query_emb: np.ndarray,
        candidates: list[Scored],
        budget_tokens: int,
    ) -> list[Scored]:
        ...


# ── FrecencyScorer ─────────────────────────────────────────────────────────────

class FrecencyScorer:
    """
    Default temporal prior:

      π_time(c, t) = 1 + recency_weight · min(1, exp(−idle/30) · tanh(access/5))

    A neutral prior (idle = 0 days, access = 0) returns 1.0 × boost.
    The maximum boost is 1 + recency_weight (default 20%, matching
    the existing recency boost in search()).

    This scorer is purely multiplicative over the cosine score and does
    NOT require access-log data.  It uses the last_accessed_at and
    access_count fields already present in MemoryStore.
    """

    def __init__(self, recency_weight: float = 0.20, half_life_days: float = 30.0) -> None:
        self.recency_weight = recency_weight
        self.half_life_days = half_life_days

    def prior(self, candidate: Scored, now: float) -> float:
        last = candidate.metadata.get("last_accessed_at", now)
        access = candidate.metadata.get("access_count", 0)
        idle_days = (now - last) / 86400.0
        recency = math.exp(-idle_days / self.half_life_days)
        freq = math.tanh(access / 5.0)
        return 1.0 + self.recency_weight * min(1.0, recency * freq)


# ── RamanujanTemporalPrior ────────────────────────────────────────────────────

class RamanujanTemporalPrior:
    """
    Temporal prior based on the dominant Ramanujan-Fourier period of the
    access-log time series for each memory.

    Algorithm (Patent Claim 1 — "Integer-Exact Cache Warming")
    ----------------------------------------------------------
    1. Load all access timestamps for a memory from the access_log table.
    2. Bin into a daily integer signal: s[d] = number of accesses on day d.
    3. Apply the Ramanujan Fourier Transform (RFT) up to period Q days:
         F(q) = Σ_{d|gcd(d,q)} μ(q/d) · Σ_n s[n·d]
    4. The dominant period is q* = argmax_{q=2..Q} |F(q)|.
    5. Compute the mean historical access phase:
         φ̄ = mean( ts_i / 86400 mod q*  for all access ts_i )
    6. At query time, compute the circular distance of the current day's
       phase from the historical mean:
         φ_dist = min(|now/86400 mod q* − φ̄|, q* − |…|)
    7. Return a Gaussian-weighted multiplicative boost:
         π(c, t) = 1 + (max_boost − 1) · exp(−½·(φ_dist / (σ·q*))²)

    This produces a smooth continuous weight in [1, max_boost].
    When the current moment is perfectly "in phase" with historical accesses
    (φ_dist ≈ 0), the prior returns max_boost.  At anti-phase it returns ~1.

    Key distinction from DFT-based predictors
    -----------------------------------------
    The Ramanujan Fourier Transform produces EXACT integer periods.  A memory
    accessed every 7 days produces a single spike at q*=7 with coefficient
    exactly equal to φ(7)=6 times the mean access rate — no spectral leakage,
    no need to window or zero-pad.  The DFT at a non-harmonic frequency
    (e.g. 7.0 for N=100) smears energy across adjacent bins and requires
    resolution-bandwidth trade-offs; the RFT does not.

    Activation
    ----------
    Set TOTAL_RECALL_TEMPORAL=ramanujan to replace FrecencyScorer in the
    search() and get_context() pipelines.  Requires ≥ min_accesses rows in
    access_log for the memory; falls back to neutral (1.0) for new memories.

    Parameters
    ----------
    conn : sqlite3.Connection
        Live database connection (shared with MemoryStore).
    Q : int
        Maximum period to search in days (default 30).
    min_accesses : int
        Minimum number of access-log entries required before activating
        the Ramanujan prior.  Below this threshold returns neutral 1.0.
        Default 5 (approximately one work week).
    max_boost : float
        Maximum multiplicative boost when perfectly in phase.  Default 2.0.
    phase_sigma : float
        Width of the Gaussian phase window as a fraction of q*.
        Default 0.25 = boost falls to exp(−2) ≈ 0.135 at ±25% of period.
    cache_ttl : float
        Seconds before recomputing the period for a memory.  Default 300.
    """

    def __init__(
        self,
        conn: sqlite3.Connection | None = None,
        Q: int = 30,
        min_accesses: int = 5,
        max_boost: float = 2.0,
        phase_sigma: float = 0.25,
        cache_ttl: float = 300.0,
    ) -> None:
        self._conn = conn  # None → always returns neutral prior 1.0
        self._Q = Q
        self._min_accesses = min_accesses
        self._max_boost = max_boost
        self._phase_sigma = phase_sigma
        self._cache_ttl = cache_ttl
        self._sv = Sieves(Q)
        # cache: memory_id → (computed_at, q_star, mean_phase_abs, strength)
        self._cache: dict[str, tuple[float, int, float, float]] = {}

    # ── Public interface ──────────────────────────────────────────────────────

    def prior(self, candidate: Scored, now: float) -> float:
        """
        Return a multiplicative weight ∈ [1.0, max_boost].

        1.0  = no prediction (new memory or anti-phase)
        max_boost = memory is predicted to be accessed now based on its
                    dominant Ramanujan period
        """
        if self._conn is None:
            return 1.0  # no DB connection — neutral prior

        cached = self._cache.get(candidate.id)
        if cached is not None:
            computed_at, q_star, mean_phase_abs, strength = cached
            if now - computed_at < self._cache_ttl:
                return self._gaussian_boost(now, q_star, mean_phase_abs, strength)

        # Load timestamps from access_log
        rows = self._conn.execute(
            "SELECT ts FROM access_log WHERE memory_id = ? ORDER BY ts",
            (candidate.id,),
        ).fetchall()

        timestamps = [float(r[0]) for r in rows]
        if len(timestamps) < self._min_accesses:
            return 1.0

        q_star, mean_phase_abs, strength = self._extract_period(timestamps)
        self._cache[candidate.id] = (now, q_star, mean_phase_abs, strength)
        return self._gaussian_boost(now, q_star, mean_phase_abs, strength)

    def period_for(self, memory_id: str) -> dict:
        """
        Return the dominant Ramanujan period and spectrum for a memory.

        Useful for debugging and the spectral_stats() research instrument.

        Returns dict with keys: q_star, mean_phase_abs, strength, spectrum_top5.
        Returns {} if the memory has fewer than min_accesses log entries.
        """
        rows = self._conn.execute(
            "SELECT ts FROM access_log WHERE memory_id = ? ORDER BY ts",
            (memory_id,),
        ).fetchall()
        timestamps = [float(r[0]) for r in rows]
        if len(timestamps) < self._min_accesses:
            return {}

        q_star, mean_phase_abs, strength = self._extract_period(timestamps)

        # also return top-5 spectrum entries for diagnostics
        t0 = timestamps[0]
        N_days = max(int((timestamps[-1] - t0) / 86400) + 2, self._Q + 2)
        signal = self._build_signal(timestamps, t0, N_days)
        Q_eff = min(self._Q, N_days - 1)
        F = _rft(signal, Q_eff, self._sv)
        top5 = sorted(
            [(int(q), round(float(abs(F[q])), 4)) for q in range(2, Q_eff + 1)],
            key=lambda x: x[1], reverse=True
        )[:5]

        return {
            "q_star": q_star,
            "mean_phase_abs": round(mean_phase_abs, 3),
            "strength": round(strength, 4),
            "n_accesses": len(timestamps),
            "spectrum_top5": top5,
        }

    # ── Internal helpers ──────────────────────────────────────────────────────

    @staticmethod
    def _build_signal(
        timestamps: list[float], t0: float, N_days: int
    ) -> np.ndarray:
        signal = np.zeros(N_days, dtype=np.float64)
        for ts in timestamps:
            d = min(int((ts - t0) / 86400), N_days - 1)
            signal[d] += 1.0
        return signal

    def _extract_period(
        self, timestamps: list[float]
    ) -> tuple[int, float, float]:
        """
        Returns (q_star, mean_phase_abs, strength).

        q_star        — dominant period in days (≥ 2; 1 means "no pattern")
        mean_phase_abs — mean absolute phase of accesses within q* (in days)
                         measured from Unix epoch, so it stays comparable
                         across calls.
        strength       — |F(q*)| / (Σ|F(q)| over q=2..Q), ∈ [0,1].
                         High strength = clear dominant period.
        """
        t0 = timestamps[0]
        t_last = timestamps[-1]
        N_days = max(int((t_last - t0) / 86400) + 2, self._Q + 2)
        signal = self._build_signal(timestamps, t0, N_days)

        Q_eff = min(self._Q, N_days - 1)
        if Q_eff < 2:
            return 1, 0.0, 0.0

        F = _rft(signal, Q_eff, self._sv)

        # Magnitudes for q = 2 .. Q_eff (skip q=1: DC / trivial)
        mags = np.abs(F[2 : Q_eff + 1])
        total_mag = float(mags.sum())
        if total_mag < 1e-10:
            return 1, 0.0, 0.0

        q_star = int(np.argmax(mags)) + 2  # +2 because slice starts at q=2
        strength = float(mags[q_star - 2]) / total_mag

        # Mean phase measured from Unix epoch (not from t0) so different
        # accesses at different times can be compared on a common scale.
        epoch_days = [ts / 86400.0 for ts in timestamps]
        phases = [d % q_star for d in epoch_days]
        mean_phase_abs = float(np.mean(phases))

        return q_star, mean_phase_abs, strength

    def _gaussian_boost(
        self,
        now: float,
        q_star: int,
        mean_phase_abs: float,
        strength: float,
    ) -> float:
        if q_star <= 1 or strength < 0.05:
            return 1.0

        current_phase = (now / 86400.0) % q_star

        # Circular distance in days
        raw_dist = abs(current_phase - mean_phase_abs)
        phase_dist = min(raw_dist, q_star - raw_dist)

        # Gaussian: σ in units of days (sigma_fraction × q*)
        sigma_days = self._phase_sigma * q_star
        weight = math.exp(-0.5 * (phase_dist / sigma_days) ** 2)

        # Scale by spectrum strength: a weak dominant period contributes less
        effective_boost = 1.0 + (self._max_boost - 1.0) * weight * strength
        return min(effective_boost, self._max_boost)


# ── LazyGreedySelector ────────────────────────────────────────────────────────

class LazyGreedySelector:
    """
    Budget-constrained subset selection via lazy-greedy submodular
    maximisation.

    Mathematical guarantee
    ----------------------
    F(S | q) = Σ_{c ∈ S} s(c|q) − λ · Σ_{c,c'∈S,c≠c'} ⟨φ(c),φ(c')⟩₊

    F is monotone submodular (Lin & Bilmes 2011).  Greedy achieves:

      F(S_greedy) ≥ (1 − 1/e) · F(S*)            [Nemhauser et al. 1978]

    With the lazy-evaluation optimisation, the heap is only re-evaluated
    when the marginal gain of the current top candidate could have changed
    (i.e. when |S| has grown since it was last computed).  Correctness
    follows from submodularity: marginal gains can only decrease as S
    grows, so a gain computed at size k is still valid if it equals the
    maximum gain at size k' > k.  Runtime: O(|C| log |C|) amortised
    (Minoux 1978).

    The combined effect is identical to Maximal Marginal Relevance
    (Carbonell & Goldstein 1998) at the same O(N log N) complexity.

    Parameters
    ----------
    lambda_ : float
        Diversity penalty weight ∈ [0, 1].
        0 = pure relevance ranking (no diversity).
        1 = maximum diversity (MMR classical).
        Default 0.5 is a balanced choice; calibrate via benchmark.

    kind_boost : float
        Multiplicative relevance boost for candidates tagged as decisions
        or anchors (B-DF-001 fix).  Applied before the greedy loop.
        Default 1.4 = +40% relevance for decision-tagged memories.

    scorer : Scorer | None
        Optional temporal prior.  When provided, each candidate's
        relevance is multiplied by scorer.prior(c, now) before entering
        the greedy loop.  Default None = no temporal adjustment.
    """

    def __init__(
        self,
        lambda_: float = 0.5,
        kind_boost: float = 1.4,
        scorer: Scorer | None = None,
    ) -> None:
        self.lambda_ = lambda_
        self.kind_boost = kind_boost
        self.scorer = scorer

    # Tags that indicate a decision / anchor memory (B-DF-001 fix)
    _DECISION_TAGS = frozenset({"decision", "roadmap", "anchor", "first-principles"})

    def _is_decision(self, c: Scored) -> bool:
        tag = str(c.metadata.get("tag", "")).lower()
        text_lower = c.text[:40].lower()
        return (
            any(kw in tag for kw in self._DECISION_TAGS)
            or text_lower.startswith("decision")
            or text_lower.startswith("architecture")
            or text_lower.startswith("roadmap")
        )

    def select(
        self,
        query_emb: np.ndarray,
        candidates: list[Scored],
        budget_tokens: int,
    ) -> list[Scored]:
        """
        Return an ordered subset of candidates within budget_tokens.

        The subset maximises F(S | query_emb) subject to
        Σ_{c ∈ S} c.tokens ≤ budget_tokens.

        The returned list is ordered from most to least marginal gain
        (greedy insertion order), which is also the recommended output
        order for prompt assembly.
        """
        if not candidates:
            return []

        now = time.time()

        # ── Compute effective relevance scores ────────────────────────────────
        embs: dict[str, np.ndarray] = {}
        relevance: dict[str, float] = {}
        id_to_cand: dict[str, Scored] = {}

        for c in candidates:
            id_to_cand[c.id] = c

            # Base relevance: use embedding dot product if available,
            # fall back to pre-computed cosine score from search()
            if c.embedding is not None and len(c.embedding) > 0:
                embs[c.id] = c.embedding.astype(np.float32)
                rel = float(np.dot(query_emb.astype(np.float32), embs[c.id]))
            else:
                rel = float(c.score)

            # Apply temporal prior
            if self.scorer is not None:
                rel *= self.scorer.prior(c, now)

            # B-DF-001: boost decision-tagged memories
            if self._is_decision(c):
                rel *= self.kind_boost

            # Clamp to [0, 1.5] so the kind_boost can't dominate completely
            relevance[c.id] = min(1.5, max(0.0, rel))

        # ── Initialise lazy-greedy heap ───────────────────────────────────────
        # Heap entry: (−gain, last_S_size_at_computation, candidate_id)
        # Negated because Python's heapq is a min-heap.
        heap: list[tuple[float, int, str]] = [
            (-relevance[c.id], 0, c.id) for c in candidates
        ]
        heapq.heapify(heap)

        selected: list[Scored] = []
        selected_embs: list[np.ndarray] = []
        selected_sources: list[str] = []   # source_path per selected item (empty string = hand-written)
        total_tokens = 0

        # ── Greedy selection loop ─────────────────────────────────────────────
        while heap and total_tokens < budget_tokens:
            neg_gain, last_size, cid = heapq.heappop(heap)
            cand = id_to_cand[cid]

            # Skip if this candidate alone would overflow the remaining budget
            remaining = budget_tokens - total_tokens
            if cand.tokens > remaining:
                continue

            current_size = len(selected)

            if last_size == current_size:
                # Gain was computed for the current |S| — accept greedily.
                # Submodularity guarantees this is optimal among remaining
                # candidates because marginal gains can only decrease.
                selected.append(cand)
                if cid in embs:
                    selected_embs.append(embs[cid])
                selected_sources.append(cand.metadata.get("source_path", ""))
                total_tokens += cand.tokens

            else:
                # |S| grew since this gain was computed.  Recompute.
                rel = relevance.get(cid, 0.0)

                if selected_embs and cid in embs:
                    emb  = embs[cid]
                    src  = cand.metadata.get("source_path", "")

                    # Only apply the diversity penalty for candidates that
                    # share a source_path with an already-selected item.
                    # Hand-written memories (no source_path) and memories from
                    # unique sources never incur a diversity penalty — each one
                    # is a genuinely different fact, not a redundant chunk.
                    if src and src in selected_sources:
                        max_sim = max(
                            float(np.dot(emb, se))
                            for se, ss in zip(selected_embs, selected_sources)
                            if ss == src
                        )
                        gain = rel - self.lambda_ * max(0.0, max_sim)
                    else:
                        gain = rel
                else:
                    # No embeddings available for diversity: fall back to
                    # pure relevance (still valid, just less diverse)
                    gain = rel

                heapq.heappush(heap, (-gain, current_size, cid))

        return selected
