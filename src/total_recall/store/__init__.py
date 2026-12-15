"""
total_recall.store — Memory store package
==========================================

This package wraps the core MemoryStore implementation.  The public API
surface lives here; internal sub-modules hold the implementation:

  store/_impl.py        — the MemoryStore implementation
  store/_search.py      — search and get_context
  store/_mixins.py      — shared helpers

All existing imports continue to work unchanged::

  from total_recall.store import MemoryStore
  from total_recall.store import ContextCompressor, classify_source
"""
from __future__ import annotations

from ._impl import (
    _CAPACITY,
    _DEDUP_THRESHOLD,
    ContextCompressor,
    MemoryEntry,
    MemoryStore,
    ReadOnlyError,
    _dedup_threshold,
    classify_source,
)

__all__ = [
    "MemoryStore",
    "ReadOnlyError",
    "ContextCompressor",
    "MemoryEntry",
    "classify_source",
    "_CAPACITY",
    "_DEDUP_THRESHOLD",
    "_dedup_threshold",
]
