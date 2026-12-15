"""
total_recall.integrations — Framework integration adapters
==========================================================

Provides drop-in retriever and memory classes for popular agent frameworks.
All adapters are optional — the core package works without them.

Available adapters
------------------
  langchain   — LangChain BaseRetriever + BaseChatMessageHistory
  llamaindex  — LlamaIndex BaseReader + BaseRetriever

Installation
------------
LangChain:
    pip install langchain-core          # or pip install langchain

LlamaIndex:
    pip install llama-index-core        # or pip install llama-index

Usage
-----
  # LangChain
  from total_recall.integrations.langchain import TotalRecallRetriever
  retriever = TotalRecallRetriever(db_path="~/.total_recall.db", k=5)
  docs = retriever.invoke("how does the RFC encoder work?")

  # LlamaIndex
  from total_recall.integrations.llamaindex import TotalRecallRetriever
  retriever = TotalRecallRetriever(db_path="~/.total_recall.db")
  nodes = retriever.retrieve("how does the RFC encoder work?")
"""

from __future__ import annotations

__all__ = ["langchain", "llamaindex"]
