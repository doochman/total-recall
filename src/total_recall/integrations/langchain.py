"""
total_recall.integrations.langchain — LangChain adapters
=========================================================

Drop-in LangChain components backed by a Total Recall MemoryStore.
All classes follow LangChain's standard protocol contracts so they slot into
any existing LangChain pipeline without modification.

Requires: pip install langchain-core  (or pip install langchain)

Classes
-------
  TotalRecallRetriever
      BaseRetriever backed by MemoryStore.search().  Supports hybrid
      semantic+keyword search, HyDE expansion, and tier filtering.

  TotalRecallChatHistory
      BaseChatMessageHistory backed by MemoryStore.  Stores each message
      as an episodic memory and retrieves the conversation in insertion order.

  TotalRecallMemory
      A simple LangChain Memory wrapper that injects relevant context into
      every LLM call.  Wraps TotalRecallRetriever for context retrieval and
      TotalRecallChatHistory for history storage.

Example
-------
  from langchain_openai import ChatOpenAI
  from langchain_core.prompts import ChatPromptTemplate
  from langchain_core.runnables import RunnablePassthrough

  from total_recall.integrations.langchain import TotalRecallRetriever

  retriever = TotalRecallRetriever(db_path="~/.total_recall.db", k=5)
  llm       = ChatOpenAI(model="gpt-4o-mini")

  prompt = ChatPromptTemplate.from_template(
      "Context:\\n{context}\\n\\nQuestion: {question}"
  )
  chain = (
      {"context": retriever, "question": RunnablePassthrough()}
      | prompt
      | llm
  )
  answer = chain.invoke("how does the RFC encoder work?")
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, List, Optional, Sequence

try:
    from langchain_core.callbacks import CallbackManagerForRetrieverRun  # type: ignore[import-not-found]
    from langchain_core.chat_history import BaseChatMessageHistory  # type: ignore[import-not-found]
    from langchain_core.documents import Document  # type: ignore[import-not-found]
    from langchain_core.messages import (  # type: ignore[import-not-found]
        AIMessage,
        BaseMessage,
        HumanMessage,
    )
    from langchain_core.retrievers import BaseRetriever  # type: ignore[import-not-found]
    _LANGCHAIN_AVAILABLE = True
except ImportError:
    _LANGCHAIN_AVAILABLE = False
    # Define stubs so the module can be imported even without langchain
    class BaseRetriever:  # type: ignore[no-redef]
        pass
    class BaseChatMessageHistory:  # type: ignore[no-redef]
        pass

from total_recall.store import MemoryStore


def _require_langchain() -> None:
    if not _LANGCHAIN_AVAILABLE:
        raise ImportError(
            "langchain-core is required for TotalRecall LangChain adapters.\n"
            "Install it with:  pip install langchain-core"
        )


class TotalRecallRetriever(BaseRetriever):
    """
    LangChain BaseRetriever backed by Total Recall's hybrid search.

    Each retrieved memory is returned as a LangChain ``Document`` where:
      - ``page_content`` is the memory text
      - ``metadata`` contains id, tier, score, and the stored memory metadata

    Parameters
    ----------
    db_path   : Path to the Total Recall SQLite database.
    k         : Number of results to return per query (default 5).
    tier      : Restrict results to one tier: "working", "episodic", "semantic".
    hybrid    : Enable FTS5 keyword lane alongside cosine (default True).
    min_score : Minimum score threshold (default 0.0).
    hyde      : Enable HyDE query expansion (default False).
    rrf       : Use Reciprocal Rank Fusion fusion (default False).
    expand    : Enable Pseudo-Relevance Feedback expansion (default False).

    Example
    -------
      retriever = TotalRecallRetriever(db_path="~/.total_recall.db", k=5)
      docs = retriever.invoke("how does the RFC encoder work?")
      for doc in docs:
          print(doc.page_content)
          print(doc.metadata["score"])
    """

    def __init__(
        self,
        db_path:   str  = "~/.total_recall.db",
        k:         int  = 5,
        tier:      str | None = None,
        hybrid:    bool = True,
        min_score: float = 0.0,
        hyde:      bool = False,
        rrf:       bool = False,
        expand:    bool = False,
        store:     MemoryStore | None = None,
    ) -> None:
        _require_langchain()
        self._store = store or MemoryStore(db_path)
        self._k          = k
        self._tier       = tier
        self._hybrid     = hybrid
        self._min_score  = min_score
        self._hyde       = hyde
        self._rrf        = rrf
        self._expand     = expand

    def _get_relevant_documents(
        self,
        query: str,
        *,
        run_manager: Any = None,
    ) -> List[Any]:
        _require_langchain()
        results = self._store.search(
            query,
            k=self._k,
            tier=self._tier,
            hybrid=self._hybrid,
            min_score=self._min_score,
            hyde=self._hyde,
            rrf=self._rrf,
            expand=self._expand,
        )
        return [
            Document(
                page_content=r["text"],
                metadata={
                    "id":      r["id"],
                    "tier":    r["tier"],
                    "score":   r["score"],
                    "snr_db":  r.get("snr_db", 0.0),
                    **r.get("metadata", {}),
                },
            )
            for r in results
        ]

    # Streaming support — yields docs one at a time as they are scored
    def stream(self, query: str, **kwargs: Any):  # type: ignore[override]
        _require_langchain()
        for r in self._store.stream_search(
            query,
            k=self._k,
            tier=self._tier,
            hybrid=self._hybrid,
            min_score=self._min_score,
        ):
            yield Document(
                page_content=r["text"],
                metadata={
                    "id":           r["id"],
                    "tier":         r["tier"],
                    "score":        r["score"],
                    "snr_db":       r.get("snr_db", 0.0),
                    "stream_stage": r.get("stream_stage", ""),
                    **r.get("metadata", {}),
                },
            )


class TotalRecallChatHistory(BaseChatMessageHistory):
    """
    LangChain BaseChatMessageHistory backed by Total Recall MemoryStore.

    Messages are stored as episodic memories with metadata:
      ``{"session_id": session_id, "role": role, "message_index": i}``

    ``add_message()`` stores each message.
    ``messages`` property retrieves all messages for the session in order.
    ``clear()`` deletes all messages for the session.

    Parameters
    ----------
    session_id : Unique identifier for this conversation session.
    db_path    : Path to the Total Recall SQLite database.
    store      : Provide an existing MemoryStore to share it with other components.

    Example
    -------
      history = TotalRecallChatHistory(session_id="my-session")
      history.add_user_message("What is BM25?")
      history.add_ai_message("BM25 is a ranking function…")
      print(history.messages)
    """

    def __init__(
        self,
        session_id: str = "default",
        db_path:    str = "~/.total_recall.db",
        store:      MemoryStore | None = None,
    ) -> None:
        _require_langchain()
        self._store      = store or MemoryStore(db_path)
        self.session_id  = session_id

    @property
    def messages(self) -> List[Any]:
        _require_langchain()
        import json
        rows = self._store._conn.execute(
            "SELECT text, metadata_json FROM memories "
            "WHERE json_extract(metadata_json, '$.session_id') = ? "
            "ORDER BY created_at ASC",
            (self.session_id,),
        ).fetchall()
        result = []
        for text, meta_json in rows:
            meta = json.loads(meta_json or "{}")
            role = meta.get("role", "human")
            if role == "ai":
                result.append(AIMessage(content=text))
            else:
                result.append(HumanMessage(content=text))
        return result

    def add_message(self, message: Any) -> None:
        _require_langchain()
        role = "ai" if isinstance(message, AIMessage) else "human"
        self._store.store(
            message.content,
            metadata={"session_id": self.session_id, "role": role},
            tier="episodic",
        )

    def clear(self) -> None:
        self._store._conn.execute(
            "DELETE FROM memories "
            "WHERE json_extract(metadata_json, '$.session_id') = ?",
            (self.session_id,),
        )
        self._store._conn.execute(
            "DELETE FROM memories_fts WHERE id NOT IN (SELECT id FROM memories)"
        )
        self._store._conn.commit()
