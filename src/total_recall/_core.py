"""
total_recall/_core.py — Vendored Ramanujan-Fourier Transform mathematics
=======================================================================
Self-contained subset of the DUST ARF paper mathematics:
  §1  Linear sieve   — μ(n), φ(n), spf(n) in O(Q) time
  §2  Ramanujan sums — c_q(n) via von Sterneck formula
  §3  Forward RFT    — O((N+Q) log Q) fast path
  §4  Inverse RFT    — sparse reconstruction O(K·N)

This module is intentionally dependency-free except for numpy.
Source: DUST Research Laboratory ARF paper, May 2026.
"""

from __future__ import annotations

from math import gcd
from typing import Dict, List, Tuple

import numpy as np

# ── §1  Sieves ───────────────────────────────────────────────────────────────

class Sieves:
    """
    Pre-computed number-theoretic arrays for 0 … Q.

    Attributes
    ----------
    Q    : upper bound
    mu   : int8[Q+1]   Möbius function μ(n)
    phi  : int64[Q+1]  Euler totient φ(n)
    spf  : int32[Q+1]  smallest prime factor
    divs : list[list]  divs[n] = sorted divisors of n, n=0..Q
    """

    __slots__ = ("Q", "mu", "phi", "spf", "divs")

    def __init__(self, Q: int) -> None:
        self.Q    = Q
        self.mu, self.phi, self.spf = _linear_sieve(Q)
        self.divs = _build_divisor_lists(Q)

    def c(self, q: int, n: int) -> int:
        """c_q(n) via von Sterneck.  O(log q)."""
        return _c_single(q, n, self.mu, self.phi)


def _linear_sieve(Q: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    mu  = np.ones(Q + 1, dtype=np.int8)
    phi = np.arange(Q + 1, dtype=np.int64)
    spf = np.arange(Q + 1, dtype=np.int32)
    mu[0] = 0
    primes: list[int] = []

    for i in range(2, Q + 1):
        if spf[i] == i:
            primes.append(i)
            mu[i]  = -1
            phi[i] = i - 1
        for p in primes:
            ip = i * p
            if ip > Q:
                break
            spf[ip] = p
            if i % p == 0:
                mu[ip]  = 0
                phi[ip] = phi[i] * p
                break
            else:
                mu[ip]  = -mu[i]
                phi[ip] = phi[i] * (p - 1)

    return mu, phi, spf


def _build_divisor_lists(Q: int) -> list[list[int]]:
    divs: list[list[int]] = [[] for _ in range(Q + 1)]
    for d in range(1, Q + 1):
        for n in range(d, Q + 1, d):
            divs[n].append(d)
    return divs


def _c_single(q: int, n: int, mu: np.ndarray, phi: np.ndarray) -> int:
    n_mod_q = int(n) % int(q)
    g = int(q) if n_mod_q == 0 else gcd(n_mod_q, int(q))
    r = int(q) // g
    mu_r = int(mu[r])
    if mu_r == 0:
        return 0
    return mu_r * int(phi[q]) // int(phi[r])


# ── §2  Ramanujan vectors ────────────────────────────────────────────────────

def ramanujan_vec(q: int, N: int, sv: Sieves) -> np.ndarray:
    """c_q(n) for n = 0 … N-1, vectorised.  Returns float64[N]."""
    n_vals = np.arange(N, dtype=np.int64)
    g      = np.gcd(n_vals % q, q)
    r      = np.int64(q) // g
    mu_r   = sv.mu[r].astype(np.int64)
    phi_r  = sv.phi[r]
    phi_q  = np.int64(sv.phi[q])
    cq     = mu_r * phi_q // phi_r
    return cq.astype(np.float64)


# ── §3  Forward RFT ──────────────────────────────────────────────────────────

def rft(x: np.ndarray, Q: int, sv: Sieves) -> np.ndarray:
    """
    Fast RFT via Möbius-sieve identity.

    Returns F : float64[Q+1], F[0] unused, F[q] = coefficient at order q.
    Complexity: O((N + Q) log Q).
    """
    N = len(x)
    S = np.zeros(Q + 2, dtype=np.float64)
    for d in range(1, min(Q, N) + 1):
        S[d] = x[::d].sum()
    if Q >= N:
        S[N : Q + 1] = x[0]

    F   = np.zeros(Q + 1, dtype=np.float64)
    mu  = sv.mu
    for q in range(1, Q + 1):
        acc = 0.0
        for d in sv.divs[q]:
            mu_val = int(mu[q // d])
            if mu_val:
                acc += mu_val * d * S[d]
        F[q] = acc
    return F


# ── §4  Inverse RFT ──────────────────────────────────────────────────────────

def irft(coeffs: dict[int, float], N: int, sv: Sieves) -> np.ndarray:
    """
    Sparse IRFT from coefficient dictionary {q: F(q)}.

    x̂[n] = (1/N) · Σ_q  F(q) / φ(q) · c_q(n)

    Returns float64[N].
    """
    x_hat = np.zeros(N, dtype=np.float64)
    for q, Fq in coeffs.items():
        if Fq == 0.0:
            continue
        cq    = ramanujan_vec(q, N, sv)
        phi_q = float(sv.phi[q])
        x_hat += (Fq / phi_q) * cq
    return x_hat / N
