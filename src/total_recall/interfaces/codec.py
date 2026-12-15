"""
total_recall/interfaces/codec.py — Codec protocol + Float16Codec default.

A Codec is a pair (encode, decode) that maps a float32 vector to a
compact byte string and back, with a documented reconstruction error ε.

The math contract:
  ‖decode(encode(v)) − v‖ / ‖v‖  ≤  epsilon

Default backend: Float16Codec
  encode = np.float16.tobytes()  (identity, just lowers precision)
  epsilon ≈ 1e-3  (relative precision of float16)
  bytes_per_vector = 2 × DIM = 1024 for DIM=512

Alt backends (Sprint 1a, behind R0' bake-off gate):
  OPQCodec    — Optimised Product Quantisation, ~50 bytes, ε ≈ 0.05
  RaBitQCodec — Binary quantisation with analytical error bound
  MRLCodec    — Matryoshka prefix truncation (requires MRL-trained embedder)

Kill switch: TOTAL_RECALL_CODEC=float16 forces the identity codec
regardless of which backend is configured.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import numpy as np


@dataclass(frozen=True)
class CodecInfo:
    """Static description of a Codec backend."""

    version: int         # migration version that introduced this codec
    name: str            # human-readable identifier
    bytes_per_vector: int  # storage cost per encoded vector
    epsilon: float       # documented max relative reconstruction error


@runtime_checkable
class Codec(Protocol):
    """
    Protocol: np.ndarray ↔ bytes.

    Any object with .info, .encode(), .decode() conforms.
    """

    info: CodecInfo

    def encode(self, vec: np.ndarray) -> bytes:
        """Compress a normalised float32 vector to bytes."""
        ...

    def decode(self, code: bytes) -> np.ndarray:
        """Reconstruct an approximate float32 vector from bytes."""
        ...


class Float16Codec:
    """
    Identity codec: store as float16.

    Lossless to float16 precision.  epsilon ≈ 1e-3 (relative).
    bytes_per_vector = 2 × DIM.  No training, no parameters.

    This is the current production codec (emb_f16 column in migrations
    001-003).  When OPQ or RaBitQ wins the R0' bake-off, Float16Codec
    becomes the fallback behind TOTAL_RECALL_CODEC=float16.
    """

    info = CodecInfo(
        version=0,
        name="float16",
        bytes_per_vector=1024,  # 512 floats × 2 bytes
        epsilon=1e-3,
    )

    def encode(self, vec: np.ndarray) -> bytes:
        return vec.astype(np.float16).tobytes()

    def decode(self, code: bytes) -> np.ndarray:
        return np.frombuffer(code, dtype=np.float16).astype(np.float32)
