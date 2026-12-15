"""
total_recall.integrations.llamaindex — LlamaIndex adapters
===========================================================

Drop-in LlamaIndex components backed by a Total Recall MemoryStore.
Follows LlamaIndex v0.10+ (llama-index-core) protocol contracts.

Requires: pip install llama-index-core  (or pip install llama-index)

Classes
-------
  TotalRecallReader
      SimpleDirectoryReader-style reader that loads memories from a
      Total Recall store as LlamaIndex Documents.  Use for indexing
      an existing memory store into a LlamaIndex pipeline.

  TotalRecallRetriever
      BaseRetriever backed by MemoryStore.search().  Returns NodeWithScore
      objects for use in QueryEngine, RouterQueryEngine, etc.

Example
-------
  from llama_index.core import VectorStoreIndex
  from llama_index.core.query_engine import RetrieverQueryEngine
  from total_recall.integrations.llamaindex import TotalRecallRetriever

  retriever = TotalRecallRetriever(db_path="~/.total_recall.db", k=5)
  engine = RetrieverQueryEngine.from_args(retriever=retriever)
  response = engine.query("how does the RFC encoder work?")
  print(response)
"""

from __future__ import annotations

from typing import Any, List, Optional

try:
    from llama_index.core.retrievers import BaseRetriever  # type: ignore[import-not-found]
    from llama_index.core.schema import (  # type: ignore[import-not-found]
        Document,
        NodeWithScore,
        QueryBundle,
        TextNode,
    )
    _LLAMAINDEX_AVAILABLE = True
except ImportError:
    _LLAMAINDEX_AVAILABLE = False
    # Stubs so the module can be imported without llama-index
    class BaseRetriever:  # type: ignore[no-redef]
        pass

from total_recall.store import MemoryStore


def _require_llamaindex() -> None:
    if not _LLAMAINDEX_AVAILABLE:
        raise ImportError(
            "llama-index-core is required for TotalRecall LlamaIndex adapters.\n"
            "Install it with:  pip install llama-index-core"
        )


class TotalRecallReader:
    """
    Load memories from a Total Recall store as LlamaIndex Documents.

    Use this to build a LlamaIndex index from an existing memory store,
    or to combine a memory store with other data sources via
    ``SimpleDirectoryReader.load_data()``.

    Parameters
    ----------
    db_path     : Path to the Total Recall SQLite database.
    tier        : Load memories from one tier only (default: all tiers).
    max_memories: Maximum number of memories to load (default 1000).

    Example
    -------
      from llama_index.core import VectorStoreIndex
      from total_recall.integrations.llamaindex import TotalRecallReader

      reader = TotalRecallReader(db_path="~/.total_recall.db")
      docs   = reader.load_data()
      index  = VectorStoreIndex.from_documents(docs)
    """

    def __init__(
        self,
        db_path:      str = "~/.total_recall.db",
        tier:         str | None = None,
        max_memories: int = 1000,
        store:        MemoryStore | None = None,
    ) -> None:
        _require_llamaindex()
        self._store       = store or MemoryStore(db_path)
        self._tier        = tier
        self._max_memories = max_memories

    def load_data(self) -> List[Any]:
        """Load memories as LlamaIndex Documents."""
        _require_llamaindex()
        where = f"AND tier = '{self._tier}'" if self._tier else ""
        rows = self._store._conn.execute(
            f"SELECT id, text, tier, metadata_json, created_at "
            f"FROM memories {where} "
            f"ORDER BY access_count DESC, created_at DESC "
            f"LIMIT ?",
            (self._max_memories,),
        ).fetchall()
        import json
        return [
            Document(
                text=r[1],
                doc_id=r[0],
                metadata={
                    "tier":       r[2],
                    "created_at": r[4],
                    **json.loads(r[3] or "{}"),
                },
            )
            for r in rows
        ]


class TotalRecallRetriever(BaseRetriever):
    """
    LlamaIndex BaseRetriever backed by Total Recall's hybrid search.

    Returns ``NodeWithScore`` objects for use in LlamaIndex query engines,
    routers, and rerankers.  The ``score`` field maps to the Total Recall
    cosine similarity score (0.0 – 1.0).

    Parameters
    ----------
    db_path   : Path to the Total Recall SQLite database.
    k         : Number of results per query (default 5).
    tier      : Restrict to one tier (default: all tiers).
    hybrid    : Enable FTS5 keyword lane (default True).
    min_score : Minimum similarity threshold (default 0.0).
    hyde      : Enable HyDE query expansion (default False).
    expand    : Enable PRF expansion (default False).

    Example
    -------
      from llama_index.core.query_engine import RetrieverQueryEngine
      from total_recall.integrations.llamaindex import TotalRecallRetriever

      retriever = TotalRecallRetriever(db_path="~/.total_recall.db", k=5)
      engine    = RetrieverQueryEngine.from_args(retriever=retriever)
      response  = engine.query("how does the RFC encoder work?")
    """

    def __init__(
        self,
        db_path:   str  = "~/.total_recall.db",
        k:         int  = 5,
        tier:      str | None = None,
        hybrid:    bool = True,
        min_score: float = 0.0,
        hyde:      bool = False,
        expand:    bool = False,
        store:     MemoryStore | None = None,
    ) -> None:
        _require_llamaindex()
        self._store     = store or MemoryStore(db_path)
        self._k         = k
        self._tier      = tier
        self._hybrid    = hybrid
        self._min_score = min_score
        self._hyde      = hyde
        self._expand    = expand
        super().__init__()

    def _retrieve(self, query_bundle: Any) -> List[Any]:
        """Retrieve NodeWithScore objects for a LlamaIndex query."""
        _require_llamaindex()
        query_str = (
            query_bundle.query_str
            if hasattr(query_bundle, "query_str")
            else str(query_bundle)
        )
        results = self._store.search(
            query_str,
            k=self._k,
            tier=self._tier,
            hybrid=self._hybrid,
            min_score=self._min_score,
            hyde=self._hyde,
            expand=self._expand,
        )
        nodes = []
        for r in results:
            node = TextNode(
                text=r["text"],
                id_=r["id"],
                metadata={
                    "tier":    r["tier"],
                    "snr_db":  r.get("snr_db", 0.0),
                    **r.get("metadata", {}),
                },
            )
            nodes.append(NodeWithScore(node=node, score=r["score"]))
        return nodes

    def get_relevant_documents(self, query: str) -> List[Any]:
        """Compatibility shim for older LlamaIndex versions."""
        _require_llamaindex()
        return self._retrieve(QueryBundle(query_str=query))
