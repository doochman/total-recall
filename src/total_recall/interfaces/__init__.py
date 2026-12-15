"""
total_recall/interfaces — The five architectural interfaces.

Every third-party or optional component lives behind one of these
protocols.  The public API and store.py are never allowed to reference
a third-party package directly; they only depend on these protocols.

See ROADMAP.md §0b and the-pivot.tex §15 for the discipline.

Interfaces
----------
  Segmenter        text → list[Segment]
  Embedder         text → np.ndarray (normalised float32)
  Codec            np.ndarray ↔ bytes  (with epsilon guarantee)
  Index            vector store (add / search / remove)
  Scorer           candidate → float  (relevance × temporal prior)
  Selector         (query_emb, candidates, budget) → subset
  Prefetcher       access_log → warmup candidates (Ramanujan period)

Default backends (zero external dependencies)
----------------------------------------------
  ParagraphSegmenter     — blank-line + sentence-boundary split
  EmbedderAdapter        — wraps any object with .embed()
  Float16Codec           — identity, epsilon ≈ 1e-3
  BruteForceIndex        — numpy matmul, exact, O(N·D)
  FrecencyScorer         — cosine × exp-decay recency prior
  RamanujanTemporalPrior — cosine × integer-period phase boost (Patent 1)
  LazyGreedySelector     — Nemhauser 1978 + Minoux 1978 lazy-greedy MMR
  RamanujanPrefetcher    — proactive cache warming via dominant period (Patent 1)
"""

from .codec import Codec, CodecInfo, Float16Codec
from .embedder import Embedder, EmbedderAdapter
from .index import BruteForceIndex, Index
from .prefetcher import RamanujanPrefetcher
from .scorer import (
    FrecencyScorer,
    LazyGreedySelector,
    RamanujanTemporalPrior,
    Scored,
    Scorer,
    Selector,
    approx_tokens,
)
from .segmenter import ParagraphSegmenter, Segment, Segmenter

__all__ = [
    # Segmenter
    "Segmenter",
    "Segment",
    "ParagraphSegmenter",
    # Embedder
    "Embedder",
    "EmbedderAdapter",
    # Codec
    "Codec",
    "CodecInfo",
    "Float16Codec",
    # Index
    "Index",
    "BruteForceIndex",
    # Scorer / Selector
    "Scorer",
    "Selector",
    "Scored",
    "FrecencyScorer",
    "RamanujanTemporalPrior",
    "LazyGreedySelector",
    "approx_tokens",
    # Prefetcher
    "RamanujanPrefetcher",
]
