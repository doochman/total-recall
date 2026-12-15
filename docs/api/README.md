# Python API

## MemoryStore

```python
from total_recall import MemoryStore, ReadOnlyError

# Standard — read/write, entity extraction in foreground
with MemoryStore("agent.db") as mem:
    # Store memories
    mem.remember("The user prefers concise bullet points")
    mem.remember("Deadline is June 15th. Stack: FastAPI + React.", tier="semantic")

    # Retrieve context for an LLM system prompt
    ctx = mem.get_context("billing API", max_chars=800)
    # → inject ctx into system prompt

    # Semantic Q&A
    answers = mem.ask("When is the deadline?")
    print(answers[0])  # → 'Deadline is June 15th...'

    # Raw search (all optional flags)
    results = mem.search(
        "authentication",
        k=5,
        entity_expand=True,   # blend entity centroids into query vector
        rerank=True,           # cross-encoder reranking (lazy-loaded)
        hyde=True,             # HyDE query expansion via LLM
        rrf=True,              # Reciprocal Rank Fusion
    )
    for r in results:
        print(r["text"], r["score"])

    # Bulk store
    ids = mem.store_batch(["fact A", "fact B", "fact C"], tier="semantic")

    # Inspect store health
    s = mem.stats()
    # → {"tiers": {...}, "total": 42, "db_size_mb": 1.3,
    #    "hnsw_built": False, "hnsw_index_size": 0}

    print(len(mem))   # total memory count

# Read-only replica — raises ReadOnlyError on any write attempt
reader = MemoryStore("agent.db", readonly=True)
results = reader.search("auth")
reader.close()

# Async entity extraction — store() returns immediately; extraction runs in background
store = MemoryStore("agent.db", async_entities=True)
store.remember("Alice built the billing service in Go")  # returns fast
```

### `MemoryStore(path, *, tier="episodic", readonly=False, async_entities=False)`

Open (or create) a memory database at `path`.

- **`readonly=True`** — opens via SQLite URI `?mode=ro`; skips migrations; raises `ReadOnlyError` (a `PermissionError` subclass) on any write.
- **`async_entities=True`** — entity extraction runs in a background thread; `remember()` / `store()` return immediately. Auto-disabled in readonly mode.

### `remember(text, *, tier=None, tags=None) → str`

Store a memory. Returns the new memory UUID.

### `store_batch(texts, *, tier="episodic") → list[str]`

Store multiple texts in a single atomic transaction. Returns a list of UUIDs.

### `search(query, *, k=5, tier=None, tag=None, entity_expand=False, rerank=False, hyde=False, rrf=False, expand=False) → list[dict]`

Hybrid cosine + BM25 search. Returns up to `k` results sorted by relevance.

- **`entity_expand=True`** — extracts entities from the query; blends entity embedding centroids with the query vector before search.
- **`rerank=True`** — loads `cross-encoder/ms-marco-MiniLM-L-6-v2` on first call and re-scores the top-20 candidates. Override model with `TOTAL_RECALL_RERANK_MODEL`.
- **`hyde=True`** — generates a hypothetical answer via Ollama/LLM, embeds it, and uses it as the query vector.
- **`rrf=True`** — Reciprocal Rank Fusion instead of the default cosine+BM25 bonus fusion.
- **`expand=True`** — Pseudo-Relevance Feedback: blends top-3 cosine hits into the query embedding.

### `ask(question, *, k=8, tier=None) → list[str]`

Q&A wrapper around `search`. Returns a list of relevant text strings.

### `get_context(topic, *, max_chars=800, k=10) → str`

Returns a formatted string of top-k memories relevant to `topic`, trimmed to `max_chars`. Designed for injection into an LLM system prompt.

### `recall(memory_id) → dict`

Fetch a single memory by UUID. Increments `access_count`.

### `update(memory_id, new_text) → None`

Replace the text and re-embed a memory.

### `delete(memory_id) → None`

Delete a memory by UUID.

### `stats() → dict`

Returns a dict with tier breakdown, total count, `db_path`, `db_size_mb`, `hnsw_built`, and `hnsw_index_size`.

```python
{
    "tiers": {"working": {"count": 12, "capacity": 2000}, ...},
    "kinds": {"FILE": 9, "manual": 3},
    "total": 42,
    "db_path": "/home/user/agent.db",
    "db_size_mb": 1.3,
    "hnsw_built": False,
    "hnsw_index_size": 0,
}
```

### `__len__() → int`

`len(store)` returns the total number of stored memories.

---

## ReadOnlyError

```python
from total_recall import ReadOnlyError

reader = MemoryStore("memories.db", readonly=True)
try:
    reader.remember("this will fail")
except ReadOnlyError as e:
    print(e)  # "MemoryStore is read-only: ..."
```

`ReadOnlyError` is a subclass of `PermissionError`.

---

## MemoryResult

Search results are plain dicts:

```python
{
    "id":           "abc123-def456",   # UUID
    "tier":         "episodic",        # "working" | "episodic" | "semantic"
    "text":         "…memory text…",
    "score":        0.87,              # cosine similarity (0–1)
    "access_count": 3,
    "created_at":   "2026-06-01T10:00:00Z",
    "metadata":     {"tags": ["decision"], "source": "manual"},
}
```

---

## Async usage

`MemoryStore` is synchronous. For async contexts, wrap in a thread pool:

```python
import asyncio
from total_recall import MemoryStore

async def recall_context(topic: str) -> str:
    loop = asyncio.get_event_loop()
    with MemoryStore("agent.db") as mem:
        return await loop.run_in_executor(None, mem.get_context, topic)
```

Or use `async_entities=True` to keep `store()` non-blocking while extraction happens in the background.
