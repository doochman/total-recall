> **This folder documents the optional memory library** (`from total_recall import MemoryStore`). For the backlog, the
> inbox and agents, start at the [README](../../README.md) and the [guide](../GUIDE.md).

# Introduction

Total Recall is an agentic memory engine for AI assistants and autonomous coding agents. It solves the **context window problem**: your agent can only see a few thousand tokens at a time, but your project has hundreds of files, thousands of decisions, and months of history.

Total Recall stores all of that in a local SQLite database and retrieves only the relevant slice when needed.

## Core concepts

### Memory tiers

Memories flow through three tiers automatically:

| Tier | Purpose | Capacity | Promoted when |
|---|---|---|---|
| **working** | Scratchpad — immediate session context | 2,000 | — |
| **episodic** | Recent events, observations, decisions | 10,000 | Accessed ≥ 3 times → semantic |
| **semantic** | Long-term knowledge, permanent facts | 100,000 | Always kept |

### How retrieval works

Every search runs a **hybrid pipeline**:
1. Float16 cosine similarity against all-MiniLM-L6-v2 embeddings (HNSW index, ~17 ms)
2. FTS5 BM25 keyword union
3. FrecencyScorer re-ranks by `tanh(access_count/5) × exp(-idle_days/30)` — recently-used memories float to the top

### Three-tier decay

Memories that are never accessed slowly decay and are eventually evicted from the working and episodic tiers. The semantic tier is permanent. This mirrors how human memory works.

## What runs where

```
~/.total_recall.db          ← single SQLite file, WAL mode
                                all memories, embeddings, tasks, dream log

total-recall boot .         ← live-sync watcher + Memory Explorer UI
total-recall serve          ← MCP stdio server (used by Claude / VS Code)
total-recall dream          ← idle-triggered REM daemon
total-recall hive-server    ← optional REST/SSE/MCP multi-agent server
```

Everything can run from a single terminal. Nothing requires a network connection unless you use the Hive Mind or an LLM API.
