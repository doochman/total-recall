"""
total_recall — RFC-compressed agentic memory with MCP integration.

Public API
----------
  MemoryStore       — three-tier SQLite-backed store (working/episodic/semantic)
  ContextCompressor — sentence-level context compression
  SemanticEmbedder  — word-trigram embedding (default, zero dependencies)
  ArithmeticEmbedder — byte-frequency embedding (fast, lower quality)
  NeuralEmbedder    — sentence-transformers wrapper with SemanticEmbedder fallback
  RFCEncoder        — compress embedding → RFCRepresentation
  RFCDecoder        — reconstruct embedding from RFCRepresentation
  RFCRepresentation — dataclass: sparse {q: F(q)} + DCT residual

Quick start
-----------
  from total_recall import MemoryStore

  with MemoryStore("memories.db") as store:
      id_ = store.store("Paris is the capital of France", tier="semantic")
      results = store.search("What is the capital of France?")
      print(results[0]["text"])

MCP server
----------
  python -m total_recall          # start stdio MCP server
  python -m total_recall serve    # same
  python -m total_recall stats    # print stats to stdout
  python -m total_recall search "query"
  total-recall                    # if installed via pip
"""

# The memory library loads only when one of its names is used, so the control tower's modules (task_*, the Hive's routes, tr's
# helpers) import without numpy or the store: `from total_recall import task_inbox` touches none of it.
_LAZY = {
    "ArithmeticEmbedder": "embedders", "NeuralEmbedder": "embedders", "SemanticEmbedder": "embedders",
    "RFCDecoder": "encoder", "RFCEncoder": "encoder", "RFCRepresentation": "encoder",
    "BruteForceIndex": "interfaces", "Codec": "interfaces", "Embedder": "interfaces", "Float16Codec": "interfaces",
    "FrecencyScorer": "interfaces", "LazyGreedySelector": "interfaces", "ParagraphSegmenter": "interfaces",
    "RamanujanTemporalPrior": "interfaces", "Scored": "interfaces", "Scorer": "interfaces", "Segment": "interfaces",
    "Segmenter": "interfaces", "Selector": "interfaces", "approx_tokens": "interfaces",
    "ContextCompressor": "store", "MemoryStore": "store", "ReadOnlyError": "store",
}


def __getattr__(name: str):
    mod = _LAZY.get(name)
    if mod is None:
        raise AttributeError(f"module 'total_recall' has no attribute {name!r}")
    import importlib
    value = getattr(importlib.import_module(f".{mod}", __name__), name)
    globals()[name] = value
    return value


__version__ = "0.5.2"   # keep equal to pyproject.toml (tests/test_version.py checks)


def version() -> str:
    """Return the installed package version string."""
    try:
        from importlib.metadata import version as _v
        return _v("total-recall")
    except Exception:
        return __version__


__all__ = [
    # Core store
    "MemoryStore",
    "ReadOnlyError",
    "ContextCompressor",
    # Embedders
    "SemanticEmbedder",
    "ArithmeticEmbedder",
    "NeuralEmbedder",
    # Codec
    "RFCEncoder",
    "RFCDecoder",
    "RFCRepresentation",
    "Codec",
    "Float16Codec",
    # Segmenter
    "Segmenter",
    "Segment",
    "ParagraphSegmenter",
    # Embedder protocol
    "Embedder",
    # Index
    "BruteForceIndex",
    # Scorer / Selector
    "Scorer",
    "Selector",
    "Scored",
    "FrecencyScorer",
    "RamanujanTemporalPrior",
    "LazyGreedySelector",
    "approx_tokens",
    # Version
    "__version__",
    "version",
]
