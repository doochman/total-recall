"""
total_recall/encoder.py — RFC embedding encoder / decoder
=========================================================
Converts float embeddings → sparse Ramanujan coefficient representations
and back, with an optional DCT residual for improved reconstruction.

Algorithm
---------
Encode:
  1. Forward RFT of the D-dimensional embedding.
     Returns F[Q+1] where F[q] is the coefficient at Ramanujan period q.
  2. Keep the top-K_rft coefficients by magnitude.
  3. Compute residual = embedding − IRFT(sparse).
  4. Forward FFT of residual; keep top-K_dct spectral lines.

Decode:
  1. IRFT from sparse dict → approximate embedding.
  2. IFFT from stored spectral lines → residual estimate.
  3. Sum → reconstructed embedding.

K budgets per tier
------------------
  working   K_rft=DIM, K_dct=0  — lossless (but expensive; use raw instead)
  episodic  K_rft=40,  K_dct=40 — ~6× compression, good SNR for indexing
  semantic  K_rft=10,  K_dct=0  — ~17× compression, sufficient for retrieval
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np

from ._core import Sieves, irft, rft

# ── Module-level sieve cache (initialised on first use) ──────────────────────

_Q = 200    # Ramanujan basis size — covers periods 1..200
_sieves_cache: Sieves | None = None


def get_sieves(Q: int = _Q) -> Sieves:
    global _sieves_cache
    if _sieves_cache is None or _sieves_cache.Q < Q:
        _sieves_cache = Sieves(Q)
    return _sieves_cache


# ── K budget per tier ─────────────────────────────────────────────────────────

TIER_K: dict[str, tuple[int, int]] = {
    "working":  (200, 0),    # use raw storage (see MemoryStore)
    "episodic": (40,  40),
    "semantic": (10,  0),
}

VALID_TIERS = tuple(TIER_K)


# ── RFCRepresentation ─────────────────────────────────────────────────────────

@dataclass
class RFCRepresentation:
    """
    Compressed representation of one memory embedding.

    Fields
    ------
    rft_coeffs    : sparse {q: F(q)} dict, K_rft entries
    dct_residual  : flattened (index, re, im) triples, K_dct entries × 3 floats
    dim           : original embedding length
    tier          : storage tier
    snr_db        : reconstruction SNR in dB (informational)
    """

    rft_coeffs:   dict[int, float]
    dct_residual: list[float]
    dim:          int
    tier:         str
    snr_db:       float = 0.0

    # ── Fingerprint: sign vector of top-10 RFT magnitudes → int bitmask ──
    @property
    def fingerprint(self) -> int:
        top = sorted(self.rft_coeffs.items(), key=lambda kv: abs(kv[1]), reverse=True)[:10]
        fp  = 0
        for i, (_, v) in enumerate(top):
            if v >= 0:
                fp |= (1 << i)
        return fp

    # ── Dominant period (q with max |F(q)|) ──────────────────────────────
    @property
    def dominant_period(self) -> int:
        if not self.rft_coeffs:
            return 0
        return max(self.rft_coeffs, key=lambda q: abs(self.rft_coeffs[q]))

    # ── Serialisation ─────────────────────────────────────────────────────
    def to_dict(self) -> dict:
        return {
            "rft":    {str(k): float(v) for k, v in self.rft_coeffs.items()},
            "dct":    [float(x) for x in self.dct_residual],
            "dim":    self.dim,
            "tier":   self.tier,
            "snr_db": self.snr_db,
        }

    @classmethod
    def from_dict(cls, d: dict) -> RFCRepresentation:
        return cls(
            rft_coeffs  = {int(k): float(v) for k, v in d["rft"].items()},
            dct_residual= [float(x) for x in d.get("dct", [])],
            dim         = int(d["dim"]),
            tier        = d.get("tier", "episodic"),
            snr_db      = float(d.get("snr_db", 0.0)),
        )

    # ── Storage size estimate ─────────────────────────────────────────────
    @property
    def stored_bytes(self) -> int:
        k_rft = len(self.rft_coeffs)
        k_dct = len(self.dct_residual) // 3
        return k_rft * 12 + k_dct * 12    # (int q, float F) or (int i, float re, float im)

    @property
    def compression_ratio(self) -> float:
        raw = self.dim * 4    # float32 baseline
        return raw / max(self.stored_bytes, 1)


# ── RFCEncoder ────────────────────────────────────────────────────────────────

class RFCEncoder:
    """Encode a float embedding vector into an RFCRepresentation."""

    def __init__(self, Q: int = _Q) -> None:
        self.Q  = Q
        self.sv = get_sieves(Q)

    def encode(self, embedding: np.ndarray, tier: str = "episodic") -> RFCRepresentation:
        if tier not in TIER_K:
            raise ValueError(f"tier must be one of {VALID_TIERS}, got {tier!r}")

        K_rft, K_dct = TIER_K[tier]
        x = embedding.astype(np.float64)
        N = len(x)

        # ── Forward RFT ──────────────────────────────────────────────────
        # rft() returns F[Q+1]; F[0] unused, F[q] = coefficient at period q
        F      = rft(x, self.Q, self.sv)
        F_vals = F[1:]                         # length Q, F_vals[i] = F(q=i+1)

        K_actual = min(K_rft, self.Q)
        if K_actual >= len(F_vals):
            top_raw = np.arange(len(F_vals))
        else:
            top_raw = np.argpartition(np.abs(F_vals), -K_actual)[-K_actual:]
        top_q  = top_raw + 1                   # 1-based period indices
        coeffs = {int(q): float(F[q]) for q in top_q}

        # ── DCT residual ─────────────────────────────────────────────────
        dct_res: list[float] = []
        x_hat_rft = irft(coeffs, N, self.sv)
        residual  = x - x_hat_rft

        if K_dct > 0:
            R           = np.fft.rfft(residual)
            K_dct_act   = min(K_dct, len(R))
            top_r       = np.argpartition(np.abs(R), -K_dct_act)[-K_dct_act:]
            for idx in top_r:
                dct_res.extend([int(idx), float(R[idx].real), float(R[idx].imag)])

            R2 = np.zeros(len(R), dtype=complex)
            for i in range(0, len(dct_res), 3):
                ix, re, im = int(dct_res[i]), dct_res[i + 1], dct_res[i + 2]
                R2[ix] = complex(re, im)
            x_hat = x_hat_rft + np.fft.irfft(R2, n=N)
        else:
            x_hat = x_hat_rft

        # ── SNR ──────────────────────────────────────────────────────────
        sig_p = float(np.mean(x ** 2))
        err_p = float(np.mean((x - x_hat) ** 2))
        if err_p > 1e-30:
            snr_db = 10.0 * math.log10(max(sig_p, 1e-30) / err_p)
        else:
            snr_db = 99.0

        return RFCRepresentation(
            rft_coeffs  = coeffs,
            dct_residual= dct_res,
            dim         = N,
            tier        = tier,
            snr_db      = snr_db,
        )


# ── RFCDecoder ────────────────────────────────────────────────────────────────

class RFCDecoder:
    """Reconstruct embedding from RFCRepresentation."""

    def __init__(self, Q: int = _Q) -> None:
        self.Q  = Q
        self.sv = get_sieves(Q)

    def decode(self, rep: RFCRepresentation) -> np.ndarray:
        N     = rep.dim
        x_hat = irft(rep.rft_coeffs, N, self.sv)

        if rep.dct_residual:
            n_rfft = N // 2 + 1
            R2     = np.zeros(n_rfft, dtype=complex)
            data   = rep.dct_residual
            for i in range(0, len(data), 3):
                ix  = int(data[i])
                re_ = data[i + 1]
                im_ = data[i + 2]
                if 0 <= ix < n_rfft:
                    R2[ix] = complex(re_, im_)
            x_hat += np.fft.irfft(R2, n=N)

        return x_hat.astype(np.float32)
