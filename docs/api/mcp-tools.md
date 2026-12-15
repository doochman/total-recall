# MCP Tools Reference

When Total Recall is wired into Claude Desktop or VS Code Copilot via MCP, the AI assistant can call these **31 tools** directly during a conversation.

## Quick-access tools

| Tool | Description |
|---|---|
| `remember` | Store a memory (auto-routes tier by importance) |
| `ask` | Natural-language Q&A against stored memories |
| `get_context` | Formatted context string for an LLM system prompt |
| `store_memory` | Store a memory with explicit tier/tag control |
| `search_memories` | Hybrid cosine + BM25 search; supports `entity_expand`, `rerank`, `hyde`, `rrf` |
| `recall_memory` | Fetch one memory by UUID; increments access count |
| `update_memory` | Replace memory text and regenerate embedding |
| `delete_memory` | Delete a memory by UUID |

## Batch / file ingestion

| Tool | Description |
|---|---|
| `store_memories_batch` | Store multiple texts in one atomic transaction |
| `store_file` | Read and index a file from disk |
| `store_directory` | Recursively index all files in a directory |

## Context & session

| Tool | Description |
|---|---|
| `compress_context` | Summarise + store a long text block |
| `ingest_conversation` | Store a multi-turn conversation transcript |
| `get_session_context` | Retrieve the context window for the current session |
| `begin_session` | Mark a new agent session start |
| `end_session` | Mark session end and flush session memories |

## Maintenance

| Tool | Description |
|---|---|
| `sleep_consolidate` | Heuristic episodic → semantic promotion (no LLM) |
| `consolidate_memories` | Dedup near-duplicate memories by cosine similarity |
| `forget_stale` | Evict cold memories below decay threshold |
| `find_conflicts` | Find memories that contradict each other |

## Stats

| Tool | Description |
|---|---|
| `get_memory_stats` | Tier breakdown (count / capacity / fill), `db_size_mb`, `hnsw_built`, `hnsw_index_size` |

## Entity graph

| Tool | Description |
|---|---|
| `get_entity_graph` | Adjacency graph of named entities and their relations |
| `find_memories_by_entity` | All memories mentioning a specific entity |
| `list_entities` | All entities with mention counts |
| `merge_entities` | Merge two entity nodes (e.g. 'Python' + 'python') |

## Task backlog

| Tool | Description |
|---|---|
| `add_task` | Add a task to the backlog |
| `list_tasks` | List tasks; filter by status |
| `update_task` | Move a task through its lifecycle (`todo → needs-review → done`) |

## File-access telemetry

| Tool | Description |
|---|---|
| `log_file_access` | Record that a file was read/written this session (feeds co-occurrence ranking) |
| `get_prefetch_candidates` | Files most likely to be needed next, ranked by co-occurrence |
| `get_repo_map` | Compact project outline (file list + top-level symbols) |

## Example (Claude conversation)

When Claude has Total Recall wired in, it can:

```
User: What did we decide about the auth service?

Claude: [calls search_memories("auth service decision", entity_expand=true)]
        Based on your memory: "Auth uses JWT with RS256. Refresh tokens
        expire after 7 days. The public key lives at /etc/keys/auth.pub
        (stored 3 days ago, accessed 5 times)"
```
