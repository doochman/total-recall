"""
total_recall/interfaces/embedder.py — Embedder protocol + adapter.

An Embedder maps a text string to a normalised float32 vector of
dimension DIM.  The inner product ⟨φ(q), φ(c)⟩ is the relevance
signal for all retrieval operations.

Default backend: the existing SemanticEmbedder / NeuralEmbedder from
embedders.py already satisfy this protocol structurally.

EmbedderAdapter wraps any object with a .embed() method so it conforms
to the typed protocol (useful for tests and for swapping backends).

Alt backends (Sprint 2, behind bake-off gate):
  nomic-embed-code, jina-embeddings-v2-base-code, BAAI/bge-small-en-v1.5
  All accessed via TOTAL_RECALL_MODEL env var through the existing
  NeuralEmbedder path — no new code required, just a model download.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

import numpy as np


@runtime_checkable
class Embedder(Protocol):
    """
    Protocol: text → normalised float32 vector.

    Existing SemanticEmbedder and NeuralEmbedder in embedders.py satisfy
    this protocol structurally — no inheritance needed.
    """

    DIM: int

    def embed(self, text: str) -> np.ndarray:
        """Return a normalised float32 vector of shape (DIM,)."""
        ...

    def embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        """Embed multiple texts.  Sequential default is fine."""
        ...

    @staticmethod
    def similarity(a: np.ndarray, b: np.ndarray) -> float:
        """Cosine similarity between two normalised vectors."""
        ...


class EmbedderAdapter:
    """
    Thin adapter: wraps any object with a .embed() method so it
    satisfies the typed Embedder protocol.

    Usage
    -----
      from sentence_transformers import SentenceTransformer
      model = SentenceTransformer("nomic-ai/nomic-embed-text-v1.5")
      embedder = EmbedderAdapter(model, dim=768)
    """

    def __init__(self, backend: Any, dim: int = 512) -> None:
        self._backend = backend
        self.DIM = dim

    def embed(self, text: str) -> np.ndarray:
        raw = self._backend.encode([text], convert_to_numpy=True)[0].astype(np.float32)
        norm = float(np.linalg.norm(raw))
        if norm > 1e-12:
            raw = raw / norm
        if len(raw) != self.DIM:
            out = np.zeros(self.DIM, dtype=np.float32)
            n = min(len(raw), self.DIM)
            out[:n] = raw[:n]
            norm2 = float(np.linalg.norm(out))
            if norm2 > 1e-12:
                out /= norm2
            return out
        return raw

    def embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        return [self.embed(t) for t in texts]

    @staticmethod
    def similarity(a: np.ndarray, b: np.ndarray) -> float:
        na = float(np.linalg.norm(a))
        nb = float(np.linalg.norm(b))
        if na < 1e-12 or nb < 1e-12:
            return 0.0
        return float(np.dot(a.astype(np.float64), b.astype(np.float64)) / (na * nb))
