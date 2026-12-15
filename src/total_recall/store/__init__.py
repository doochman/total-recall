"""
total_recall.store — Memory store package
==========================================

This package wraps the core MemoryStore implementation.  The public API
surface lives here; internal sub-modules hold the implementation:

  store/_impl.py        — original monolithic implementation (3 k lines)
  store/_search.py      — (future) search / get_context mixin
  store/_lifecycle.py   — (future) sleep / consolidate / forget mixin
  store/_ingest.py      — (future) store / store_file / ingest mixin
  store/_session.py     — (future) session / task / dream mixin
  store/_async.py       — (future) async wrappers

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
