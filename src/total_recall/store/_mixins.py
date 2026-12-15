"""
Mixin classes that extend MemoryStore without bloating _impl.py.

StreamSearchMixin  — stream_search() two-stage iterator
EntityGraphMixin   — entity_graph(), find_memories_by_entity(),
                     list_entities(), merge_entities()

Both mixins rely only on attributes/methods that MemoryStore provides
(self._conn, self.embedder, self.search, self._fts_candidates,
self._cosine_candidates, self._load_one).  They contain *no* imports from
_impl.py and therefore introduce *no* circular dependency.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Iterator

import numpy as np

from ..embedders import _cosine
from ..entities import (
    find_memories_by_entity as _find_memories_by_entity,
)
from ..entities import (
    list_entities as _list_entities,
)
from ..entities import (
    query_entity_graph as _query_entity_graph,
)

log = logging.getLogger(__name__)


# ── StreamSearchMixin ─────────────────────────────────────────────────────────

class StreamSearchMixin:
    """
    Adds ``stream_search()`` to MemoryStore.

    Yields results in two stages so callers can act on fast keyword hits
    immediately without waiting for full semantic scoring.
    """

    def stream_search(
        self,
        query:     str,
        k:         int        = 5,
        tier:      str | None = None,
        hybrid:    bool       = True,
        min_score: float      = 0.0,
    ) -> Iterator[dict[str, Any]]:
        """
        Stream search results as each retrieval stage completes.

        Yields results in two stages so the caller can act on the fastest
        hits immediately without waiting for the full hybrid pipeline:

        Stage 1 — keyword  (instant, ~1 ms):
            FTS5 BM25 matches, quick-scored by cosine.  Zero model-load
            latency if the embedder is cold.  Yields up to *k* results.

        Stage 2 — semantic (fast, ~5–20 ms):
            Cosine candidates not already yielded in Stage 1.  Adds the
            results that keyword search missed.

        Each yielded dict has the same shape as ``search()`` results, plus
        a ``"stream_stage"`` key with value ``"fts"`` or ``"cosine"``.

        Callers can ``break`` after the first result for a "best-effort
        instant answer" without waiting for semantic scoring.

        Example
        -------
          for result in store.stream_search("RFC encoder design"):
              print(result["text"])   # print as each stage arrives
              if result["score"] > 0.9:
                  break               # stop after first great match

        Async usage
        -----------
          Use ``asearch(query)`` for async/await usage.  ``stream_search()``
          is synchronous only; it does NOT block the event loop.
        """
        seen_ids: set[str] = set()

        # Embed the query once (needed for cosine scoring in both stages)
        try:
            query_emb = self.embedder.embed(query)  # type: ignore[attr-defined]
        except Exception:
            # Fallback: run the full search and yield all results
            yield from self.search(  # type: ignore[attr-defined]
                query, k=k, tier=tier, hybrid=hybrid, min_score=min_score
            )
            return

        # ── Stage 1: FTS5 keyword hits ─────────────────────────────────────
        if hybrid:
            fts_ids = self._fts_candidates(query, tier, top_n=k)  # type: ignore[attr-defined]
            for id_ in fts_ids:
                if id_ in seen_ids:
                    continue
                entry = self._load_one(id_)  # type: ignore[attr-defined]
                if entry is None:
                    continue
                seen_ids.add(id_)
                if entry.emb_f16 is not None:
                    ex_emb = np.frombuffer(
                        entry.emb_f16, dtype=np.float16
                    ).astype(np.float32)
                    score = float(min(_cosine(query_emb, ex_emb) * 1.15, 1.0))
                else:
                    score = 0.5
                if score >= min_score:
                    yield {
                        "id":           entry.id,
                        "text":         entry.text,
                        "tier":         entry.tier,
                        "score":        round(score, 4),
                        "metadata":     entry.metadata,
                        "snr_db":       round(entry.rep.snr_db, 1),
                        "stream_stage": "fts",
                    }

        # ── Stage 2: cosine candidates not already yielded ─────────────────
        cosine_ids = self._cosine_candidates(  # type: ignore[attr-defined]
            query_emb, tier, top_n=k * 4
        )
        yielded = 0
        for id_ in cosine_ids:
            if yielded >= k:
                break
            if id_ in seen_ids:
                continue
            entry = self._load_one(id_)  # type: ignore[attr-defined]
            if entry is None:
                continue
            seen_ids.add(id_)
            if entry.emb_f16 is not None:
                ex_emb = np.frombuffer(
                    entry.emb_f16, dtype=np.float16
                ).astype(np.float32)
                score = float(_cosine(query_emb, ex_emb))
            else:
                continue
            if score >= min_score:
                yield {
                    "id":           entry.id,
                    "text":         entry.text,
                    "tier":         entry.tier,
                    "score":        round(score, 4),
                    "metadata":     entry.metadata,
                    "snr_db":       round(entry.rep.snr_db, 1),
                    "stream_stage": "cosine",
                }
                yielded += 1


# ── EntityGraphMixin ──────────────────────────────────────────────────────────

class EntityGraphMixin:
    """
    Adds entity-graph operations to MemoryStore:
        entity_graph(), find_memories_by_entity(),
        list_entities(), merge_entities()
    """

    def entity_graph(
        self,
        entity_name: str | None = None,
        depth:       int        = 1,
        limit:       int        = 100,
    ) -> dict[str, Any]:
        """
        Return the entity knowledge graph.

        Parameters
        ----------
        entity_name
            If given, return the subgraph centred on this entity up to
            *depth* hops away.  Accepts partial matches (case-insensitive).
        depth
            How many hops to traverse from the seed entity (default 1).
            depth=2 returns entities two relationships away.
        limit
            Maximum number of entities in the full graph (default 100).
            Ignored when *entity_name* is specified.

        Returns
        -------
        dict with "nodes" and "edges" keys:
          nodes: [{"id", "name", "type", "mentions"}, …]
          edges: [{"from", "to", "relation", "confidence"}, …]

        Example
        -------
          graph = store.entity_graph("Alice")
          # → {"nodes": [{"name": "Alice", "type": "PERSON", …}, …],
          #    "edges": [{"from": "Alice-id", "to": "Python-id",
          #               "relation": "USES", "confidence": 0.85}, …]}
        """
        return _query_entity_graph(
            self._conn,  # type: ignore[attr-defined]
            entity_name=entity_name,
            depth=depth,
            limit=limit,
        )

    def find_memories_by_entity(
        self,
        entity_name: str,
        k:           int = 20,
    ) -> list[dict[str, Any]]:
        """
        Find all memories that mention the named entity.

        Accepts partial case-insensitive matches so
        ``find_memories_by_entity("Alice")`` also matches memories tagged
        to "Alice Smith".

        Returns a list of memory dicts (id, text, tier, created_at, metadata).

        Example
        -------
          mems = store.find_memories_by_entity("Python")
          for m in mems:
              print(m["text"])
        """
        return _find_memories_by_entity(
            self._conn, entity_name, k=k  # type: ignore[attr-defined]
        )

    def list_entities(
        self,
        entity_type:  str | None = None,
        min_mentions: int        = 1,
        limit:        int        = 100,
    ) -> list[dict[str, Any]]:
        """
        List entities stored in the knowledge graph.

        Parameters
        ----------
        entity_type  : Filter to a specific type (PERSON, ORG, TECH, CODE, …).
        min_mentions : Only return entities mentioned at least this many times.
        limit        : Maximum results (default 100, sorted by mention count).

        Example
        -------
          people = store.list_entities(entity_type="PERSON")
          # → [{"name": "Alice", "type": "PERSON", "mentions": 12, …}, …]
        """
        return _list_entities(
            self._conn,  # type: ignore[attr-defined]
            entity_type=entity_type,
            min_mentions=min_mentions,
            limit=limit,
        )

    def merge_entities(self, entity_id_a: str, entity_id_b: str) -> str:
        """
        Merge two entities into one (e.g. "Alice" + "Alice Smith" → "Alice Smith").

        The entity with higher mention_count is kept as the canonical entity.
        All links and relations from the discarded entity are re-pointed to the
        kept entity.

        Returns the ID of the surviving (kept) entity.
        """
        rows = self._conn.execute(  # type: ignore[attr-defined]
            "SELECT id, name, canonical, mention_count FROM entities WHERE id IN (?, ?)",
            (entity_id_a, entity_id_b),
        ).fetchall()
        if len(rows) < 2:
            raise ValueError(
                f"One or both entity IDs not found: {entity_id_a!r}, {entity_id_b!r}"
            )

        # Keep the entity with more mentions (more established in the graph)
        rows.sort(key=lambda r: r[3], reverse=True)
        keep_id,   keep_name,   _keep_can,   keep_cnt   = rows[0]
        remove_id, remove_name, _remove_can, remove_cnt = rows[1]

        # Re-point all links from removed → kept
        self._conn.execute(  # type: ignore[attr-defined]
            "UPDATE OR IGNORE entity_links SET entity_id = ? WHERE entity_id = ?",
            (keep_id, remove_id),
        )
        self._conn.execute(  # type: ignore[attr-defined]
            "DELETE FROM entity_links WHERE entity_id = ?", (remove_id,)
        )
        # Re-point all relations from removed → kept
        self._conn.execute(  # type: ignore[attr-defined]
            "UPDATE OR IGNORE entity_relations SET from_id = ? WHERE from_id = ?",
            (keep_id, remove_id),
        )
        self._conn.execute(  # type: ignore[attr-defined]
            "UPDATE OR IGNORE entity_relations SET to_id = ? WHERE to_id = ?",
            (keep_id, remove_id),
        )
        self._conn.execute(  # type: ignore[attr-defined]
            "DELETE FROM entity_relations WHERE from_id = ? OR to_id = ?",
            (remove_id, remove_id),
        )
        # Update mention count and timestamp, then delete the removed entity
        self._conn.execute(  # type: ignore[attr-defined]
            "UPDATE entities SET mention_count = ?, updated_at = ? WHERE id = ?",
            (keep_cnt + remove_cnt, time.time(), keep_id),
        )
        self._conn.execute(  # type: ignore[attr-defined]
            "DELETE FROM entities WHERE id = ?", (remove_id,)
        )
        self._conn.commit()  # type: ignore[attr-defined]
        log.info("Merged entity %r into %r (kept: %r)", remove_name, keep_name, keep_id)
        return keep_id
