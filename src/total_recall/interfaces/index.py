"""
total_recall/interfaces/index.py — Index protocol + BruteForceIndex default.

An Index maintains an in-memory mapping from string IDs to float32
vectors and answers approximate nearest-neighbour queries.

The Index interface is intentionally storage-agnostic: it operates on
in-memory numpy arrays.  Persistence and SQLite coordination live in
store.py.

Default backend: BruteForceIndex
  Exact cosine via numpy matmul.  O(N·D) per query.  Accurate for
  N < ~2 000 without any build cost.

Active backend at N ≥ 2 000: HNSWIndex (Sprint 0b, wrapping the
  existing store.py L1884-1925 code path).

Alt backend (v0.4, behind RAM telemetry gate): IVF-PQ
  Inverted file with product quantisation codes.  Only considered
  when N > 50 000 and RAM pressure > 70%.

Kill switch: TOTAL_RECALL_INDEX=bruteforce forces the brute-force path
regardless of N.
"""

from __future__ import annotations

import os
from typing import Any, Protocol, runtime_checkable

import numpy as np


@runtime_checkable
class Index(Protocol):
    """Protocol: vector store with kNN query."""

    def add(self, id_: str, vec: np.ndarray) -> None:
        """Insert a vector.  Replaces any existing entry with the same id_."""
        ...

    def search(self, query: np.ndarray, k: int) -> list[str]:
        """Return the top-k most similar IDs (by cosine similarity)."""
        ...

    def remove(self, id_: str) -> None:
        """Delete an entry by ID.  No-op if absent."""
        ...

    def __len__(self) -> int:
        """Number of indexed vectors."""
        ...


class BruteForceIndex:
    """
    Exact cosine search via numpy matmul.

    No build cost.  Best for N < 2 000.  Used as the test baseline
    for correctness of approximate backends.

    Conforms to the Index protocol.
    """

    def __init__(self) -> None:
        self._ids: list[str] = []
        self._matrix: np.ndarray | None = None  # shape (N, D)

    def add(self, id_: str, vec: np.ndarray) -> None:
        # Replace existing entry if present
        if id_ in self._ids:
            idx = self._ids.index(id_)
            if self._matrix is not None:
                self._matrix[idx] = vec.astype(np.float32)
            return

        v = vec.astype(np.float32).reshape(1, -1)
        if self._matrix is None:
            self._matrix = v
        else:
            self._matrix = np.vstack([self._matrix, v])
        self._ids.append(id_)

    def search(self, query: np.ndarray, k: int) -> list[str]:
        if self._matrix is None or len(self._ids) == 0:
            return []
        q = query.astype(np.float32)
        scores = (self._matrix @ q).tolist()
        ranked = sorted(zip(scores, self._ids), reverse=True)
        return [id_ for _, id_ in ranked[:k]]

    def remove(self, id_: str) -> None:
        if id_ not in self._ids:
            return
        idx = self._ids.index(id_)
        self._ids.pop(idx)
        if self._matrix is not None:
            self._matrix = np.delete(self._matrix, idx, axis=0)
            if len(self._matrix) == 0:
                self._matrix = None

    def __len__(self) -> int:
        return len(self._ids)


class HNSWIndex:
    """
    Approximate cosine search via hnswlib.

    Lazy-builds the index on first search call or when build() is called
    explicitly.  Mirrors the existing HNSW logic from store.py L1884-1925
    behind the Index protocol.

    Requires hnswlib to be installed.  Falls back transparently to
    BruteForceIndex when hnswlib is absent (kills switch automatic).
    """

    def __init__(self, dim: int = 512, ef_construction: int = 200, M: int = 16, ef_search: int = 100) -> None:
        self._dim = dim
        self._ef_construction = ef_construction
        self._M = M
        self._ef_search = ef_search
        self._ids: list[str] = []
        self._pending: list[tuple[str, np.ndarray]] = []
        self._index: Any = None
        self._fallback: BruteForceIndex | None = None

    def _ensure_hnswlib(self) -> bool:
        if os.environ.get("TOTAL_RECALL_INDEX", "").lower() == "bruteforce":
            return False
        try:
            import hnswlib  # noqa: F401
            return True
        except ImportError:
            return False

    def _build(self) -> None:
        if not self._ensure_hnswlib():
            if self._fallback is None:
                self._fallback = BruteForceIndex()
            for id_, vec in self._pending:
                self._fallback.add(id_, vec)
            self._pending.clear()
            return

        import hnswlib  # noqa: PLC0415
        list(zip(self._ids, [])) if self._index else []
        # Collect all vectors: already indexed + pending
        pending_ids = [p[0] for p in self._pending]
        pending_vecs = [p[1] for p in self._pending]

        n = len(self._ids) + len(pending_ids)
        idx = hnswlib.Index(space="cosine", dim=self._dim)
        idx.init_index(max_elements=max(n * 2, 1000),
                       ef_construction=self._ef_construction, M=self._M)

        if self._index is not None:
            # Re-fetch existing vectors from the old index
            for i, id_ in enumerate(self._ids):
                vec = self._index.get_items([i])[0]
                idx.add_items(np.array([vec], dtype=np.float32), [i])
            base = len(self._ids)
        else:
            base = 0

        for j, (id_, vec) in enumerate(zip(pending_ids, pending_vecs)):
            idx.add_items(vec.reshape(1, -1).astype(np.float32), [base + j])
            self._ids.append(id_)

        idx.set_ef(self._ef_search)
        self._index = idx
        self._pending.clear()

    def add(self, id_: str, vec: np.ndarray) -> None:
        self._pending.append((id_, vec))

    def search(self, query: np.ndarray, k: int) -> list[str]:
        if self._pending:
            self._build()

        if self._fallback is not None:
            return self._fallback.search(query, k)

        if self._index is None or len(self._ids) == 0:
            return []

        k_fetch = min(k, len(self._ids))
        labels, _ = self._index.knn_query(
            query.reshape(1, -1).astype(np.float32), k=k_fetch
        )
        return [self._ids[lbl] for lbl in labels[0]]

    def remove(self, id_: str) -> None:
        # hnswlib doesn't support removal; mark as stale and rebuild lazily
        if id_ in self._ids:
            self._ids.remove(id_)
            self._index = None  # triggers rebuild on next search

    def __len__(self) -> int:
        return len(self._ids) + len(self._pending)
