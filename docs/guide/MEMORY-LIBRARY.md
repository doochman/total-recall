> **The optional memory library.** This is the manual for `total_recall.MemoryStore`, the memory layer Total Recall began as.
> The backlog does not need it. For Total Recall itself, start at the [README](../../README.md).

 # Total Recall

**Persistent memory for AI agents. Autonomous dreaming. Zero infrastructure.**

Your AI agent forgets everything the moment the context window fills. Total Recall fixes that — a self-managing, searchable memory that lives in a single SQLite file, requires no server, and works with every major agent framework in under five minutes.

```python
from total_recall import MemoryStore

with MemoryStore("agent.db") as mem:
    mem.remember("Alice is lead engineer. She prefers async Python.")
    mem.remember("API deadline: Friday June 20th. Stack: FastAPI + React.")

    # Inject into any LLM system prompt — always fresh, always relevant:
    ctx = mem.get_context("working on the billing module", max_chars=800)
    system_prompt = f"You are a helpful assistant.\n\n{ctx}\n\nUser: ..."
```

Three lines. No Docker. No API key. Works tonight.

---

## Set up your API key

Total Recall uses an LLM for autonomous dream cycles, backlog planning, and memory consolidation.
Store your token **encrypted on this machine** — it survives repo wipes and can never be touched by AI coding agents.

### GitHub Models (recommended — free with GitHub Copilot)

| Step | Where to go |
|---|---|
| 1. Create token | **github.com → Settings → Developer settings → Personal access tokens → Fine-grained tokens** |
| 2. Set permissions | **Account permissions → Models → Read and write** |
| 3. Copy token | Starts with `github_pat_` or `ghp_` |

```bash
python -m total_recall secret set GITHUB_TOKEN
# prompts for value — not echoed, not stored in history
```

### Anthropic Claude (alternative)

| Step | Where to go |
|---|---|
| 1. Create key | **console.anthropic.com → API Keys → Create Key** |
| 2. Copy key | Starts with `sk-ant-` |

```bash
python -m total_recall secret set ANTHROPIC_API_KEY
```

### Manage secrets

```bash
python -m total_recall secret list            # names + masked values
python -m total_recall secret get GITHUB_TOKEN
python -m total_recall secret delete GITHUB_TOKEN
```

Secrets live at `~/.config/total-recall/secrets.enc` — AES-encrypted, machine-local.
They are injected automatically when you run `hive-server`, `dream`, or `backlog-run`.

---

## Navigation

| Section | What's inside |
|---|---|
| [Guide →](./) | Installation, quick start, core concepts |
| [CLI Reference →](../cli/) | Every command with flags and examples |
| [Autonomous Agent →](../autonomous/) | Dream engine, task backlog, morning report |
| [Hive Mind →](../hive/) | Shared memory for agent teams |
| [Python API →](../api/) | `MemoryStore` class and all 26 MCP tools |

---

## Why your agent needs this

Large language models are stateless. Every new conversation they forget your name, your preferences, your project's architecture, your decisions from last week. You end up re-explaining context constantly, and the agent gives you generic advice because it doesn't remember your specific situation.

Total Recall gives your agent a persistent brain:

- **Remember anything** — facts, decisions, code context, user preferences, project state
- **Retrieve what matters** — hybrid neural + keyword search finds the right memory in ~17 ms
- **Forget gracefully** — Ebbinghaus decay evicts stale memories; frequent ones get promoted to long-term
- **Work while you sleep** — the dream engine autonomously consolidates, self-improves, and drafts code on isolated git branches for you to review in the morning

---

## What it does

### Hybrid search — semantic + keyword, one SQLite file

Every memory is stored three ways simultaneously:
1. **float16 embedding** — 384-dim neural vector for semantic similarity
2. **FTS5 BM25 index** — full-text keyword search with code-aware tokenization
3. **RFC compressed vector** — Ramanujan Fourier Transform for long-term storage (17× smaller at semantic tier)

The search pipeline fuses all three in ~17 ms:

```
Query
 ├─ embed(query)  →  float16 cosine scan (numpy matmul)
 ├─ BM25 search   →  FTS5 keyword scan (code-tokenized)
 └─ union → rerank → recency boost → top-k
```

The BM25 layer is **code-aware** — `getUserById` is indexed as `get`, `user`, `by`, `id` so sub-word searches work automatically without configuration.

### Three-tier memory — like human memory, not a flat database

| Tier | Analogy | Capacity | Compression | What goes here |
|------|---------|----------|-------------|----------------|
| `working` | Working memory | 2,000 | float16 2× | Current task scratchpad, open files |
| `episodic` | Short-term | 10,000 | RFT 2.1× | Conversation history, session facts |
| `semantic` | Long-term | 100,000 | RFT 17× | Learned facts, reference knowledge |

`remember()` scores importance automatically and routes to the right tier. When episodic fills up, frequently-accessed memories graduate to semantic. Low-access memories decay and are evicted. The tier boundaries are soft — `sleep()` promotes on access patterns, not rigid rules.

### MCP server — 31 tools, plug-and-play

Total Recall ships a built-in stdio MCP server. One command, works tonight:

```bash
total-recall init        # wizard: detect VS Code / Claude Desktop, write config
total-recall serve       # start manually if you prefer
```

31 tools covering: store, search, recall, update, delete, find conflicts, compress context, session lifecycle, codebase ingestion, entity graph, task backlog, file-access telemetry, prefetch candidates, repo map.

### Autonomous dreaming — the agent improves itself overnight

When your machine is idle, the dream engine:
1. Consolidates episodic memories into semantic ones
2. Scans memory for `TODO`/`FIXME`/known issues and generates tasks
3. Implements tasks on isolated `dream/YYYYMMDD-HHmm` git branches
4. Runs `pytest` — keeps the branch only if tests pass
5. Presents a morning report: what it did, what passed, what needs your approval

Nothing ever auto-merges. You always `approve` or `reject`.

---

## How does it compare?

There are a handful of agent memory systems today. Here's an honest look at where Total Recall sits:

### The field

| | **Total Recall** | **mem0** | **Zep** | **Letta (MemGPT)** | **Chroma** |
|---|---|---|---|---|---|
| **Infrastructure** | SQLite, zero deps | Cloud-first (self-host: Docker) | Docker + Postgres | Self-hosted server | SQLite or server |
| **MCP native** | ✅ 31 tools | ❌ | ❌ | ❌ | ❌ |
| **Autonomous dreaming** | ✅ | ❌ | ❌ | ❌ | ❌ |
| **Human-in-the-loop HITL** | ✅ pin/annotate | partial | ❌ | ❌ | ❌ |
| **Three-tier memory model** | ✅ | ❌ flat | ❌ flat | working + archival | ❌ flat |
| **Memory decay / Ebbinghaus** | ✅ | ✅ | partial | ❌ | ❌ |
| **LLM entity graph** | 🔜 roadmap | ✅ | ✅ temporal KG | ❌ | ❌ |
| **Code-aware BM25** | ✅ | ❌ | ❌ | ❌ | ❌ |
| **HyDE query expansion** | ✅ | ❌ | ❌ | ❌ | ❌ |
| **Codebase ingestion** | ✅ CLI + MCP | ❌ | ❌ | ❌ | manual |
| **Offline / air-gapped** | ✅ | ❌ | ❌ | partial | ✅ |
| **Open source** | ✅ Apache 2.0 | ✅ Apache 2 | ✅ Apache 2 | ✅ Apache 2 | ✅ Apache 2 |

### Where Total Recall wins

**Zero infrastructure, genuinely.** No Docker. No Postgres. No cloud account. One `pip install` and a single `.db` file. This isn't a marketing claim — there is literally no network call in the default configuration. Your memories never leave your machine.

**MCP-first.** The 31-tool MCP server is the primary interface, not an afterthought. It's been designed specifically to work well with VS Code Copilot and Claude Desktop — the two tools most developers actually use.

**Autonomous dreaming is unique.** No other open-source agent memory system has a built-in idle-time code execution loop with git branch isolation, test gates, and a morning approval workflow. mem0 and Zep are retrieval layers. Total Recall is an agent that also improves your code.

**Code-aware search.** The BM25 tokenizer splits `getUserById` → `get user by id` at index and query time. Semantic search + code-tokenized BM25 + HyDE (hypothetical document expansion) together handle the vocabulary gap between how you think about code and how it's written.

**The tier model matches how memory actually works.** A flat vector store treats a quick note and a core architecture decision identically. The working/episodic/semantic hierarchy means your agent surfaces what's recently relevant without drowning in old noise.

### Where Total Recall is weaker

**No LLM entity graph — yet.** mem0 and Zep both extract named entities (people, places, relationships) and build a graph from them, enabling queries like "what did Alice say about the API?" Total Recall does semantic + keyword search but has no entity extraction or graph traversal. This is on the roadmap (T4.3) but isn't here yet. If your application is fundamentally relationship-graph-shaped, mem0 or Zep are ahead.

**Scale ceiling.** Total Recall's HNSW index handles ~100k memories well. For millions of documents, a dedicated vector database (Chroma, Qdrant, Weaviate) will outperform it. Total Recall is for agent memory, not a document search engine.

**Neural embeddings need a model download.** The best recall (~95% @5) requires `sentence-transformers/all-MiniLM-L6-v2` (~90 MB, one-time). The zero-dep fallback (trigram hashing) gets ~77% @5 — still good, but if you're in a strict offline environment with no model pre-downloaded, plan for that.

**The dreaming stack needs an LLM.** The passive memory tier (consolidation, search, `get_context`) is fully local. The autonomous code-generation features require `ANTHROPIC_API_KEY` or `GITHUB_TOKEN`. This is intentional — code generation that touches your repo should use a capable frontier model — but it means the full feature set isn't truly offline.

**Still pre-1.0.** The core retrieval engine is stable and has 320 tests. The dreaming/sandbox/hive-mind layer is production-usable but evolving. Expect some API surface changes before v1.0.

---

## Quickstart

### 1. Install

```bash
# Best recall — downloads all-MiniLM-L6-v2 on first use (~90 MB):
pip install "total-recall[neural]"

# Zero-dep fallback — built-in trigram embedder, no PyTorch:
pip install total-recall
```

### 2. Run the setup wizard

```bash
total-recall init
```

This detects VS Code or Claude Desktop, writes the MCP config, and bootstraps your first memory store. Done in 30 seconds.

### 3. Use it in Python

```python
from total_recall import MemoryStore

mem = MemoryStore("agent.db")

# Store facts — auto-routed to the right tier by importance:
mem.remember("The user prefers bullet-point answers")
mem.remember("We use pytest + hatchling. Always run tests before committing.")
mem.remember("Authentication uses JWT with 24h expiry. Refresh endpoint: POST /auth/refresh")

# Ask a question:
answers = mem.ask("how does authentication work?")
print(answers[0])   # → "Authentication uses JWT with 24h expiry..."

# Get a formatted context block for your system prompt:
ctx = mem.get_context("debugging the auth middleware", max_chars=1200)
# Inject ctx into your LLM call — the most relevant memories, formatted.
```

### 4. Index your codebase

```bash
# Index a project directory — files are chunked and stored:
total-recall boot ./my-project

# Or from Python:
mem.store_directory("./my-project", extensions=[".py", ".ts", ".md"])

# Now search for anything in your code:
total-recall search "JWT token validation"
# → [0.91] src/auth/middleware.py:L42 — "validate_jwt() checks expiry and signature..."
```

### 5. Connect to VS Code or Claude Desktop

After `total-recall init`, just restart your editor. The MCP server starts automatically and your agent now has access to all 31 memory tools.

To verify it's working, ask your agent: *"what do you know about my project?"* — it should surface facts it previously stored.

---

## Core concepts in 5 minutes

### `remember()` vs `store()` vs `ask()` vs `get_context()`

| Method | Use when | Returns |
|--------|----------|---------|
| `remember(text)` | You want to store a fact, preference, or decision | `memory_id` |
| `store(text, tier=...)` | You need explicit tier control | `memory_id` |
| `ask(question)` | You want direct answers to a question | `list[str]` |
| `get_context(topic)` | You need a formatted block to inject into a prompt | `str` |
| `search(query)` | You need full result objects with scores and metadata | `list[dict]` |

### Sessions — context that clears automatically

```python
with mem.session() as s:
    # Working-tier memories auto-cleared when the session ends
    s.remember("currently debugging issue #142")
    s.remember("hypothesis: the race condition is in the connection pool")
    ctx = s.get_context("connection pool bug")
    # ... do work ...
# On exit: working memories cleared, important findings promoted to episodic
```

### HyDE — better search for code and factual queries

Standard semantic search finds memories that *sound like* your query. HyDE (Hypothetical Document Embeddings) generates a synthetic answer first, then searches for memories that match the *answer* — much better for code and factual queries:

```python
# Standard:
results = mem.search("how does the codec handle working tier?")

# HyDE — shifts query from 'question space' into 'answer space':
results = mem.search("how does the codec handle working tier?", hyde=True)
# Typically +8–15% recall on factual/code queries
```

### The dream engine

```bash
# Index a project and start the full autonomous stack:
total-recall boot ./my-project --dream --backlog

# Add a task to the backlog:
total-recall task add "Add rate limiting to the auth endpoints" --priority 4

# Check what happened overnight:
total-recall morning-report

# Review a dream branch:
git diff main dream/20260602-0312
total-recall approve dream/20260602-0312   # merge it
total-recall reject dream/20260602-0312    # discard it
```

---

## Performance

All numbers from benchmarks against real data (BEIR NFCorpus, 3,633 docs).

| Metric | Value |
|--------|-------|
| Median search latency | ~17 ms |
| Recall@5 (neural embedder) | ~95% |
| Recall@5 (trigram fallback) | ~77% |
| nDCG@5 `get_context()` | 0.91 |
| Episodic compression | 2.1× (SNR 3.5 dB avg) |
| Semantic compression | 17.1× (SNR 0.2 dB avg) |
| SNR field accuracy | bit-exact (MAE 0.0000 dB) |
| Test suite | 320 tests, all passing |

---

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                      total-recall                           │
│                                                             │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌───────────┐  │
│  │ Segment  │→ │  Embed   │→ │  Codec   │→ │   Index   │  │
│  │ (para-   │  │ (MiniLM  │  │ (float16 │  │ (bruteforce│  │
│  │  graph)  │  │ or trig- │  │ + RFT)   │  │ or HNSW)  │  │
│  └──────────┘  │  ram)    │  └──────────┘  └───────────┘  │
│                └──────────┘                                 │
│  ┌──────────────────────────────────────────────────────┐  │
│  │  SQLite (.db)                                        │  │
│  │  memories table · memories_fts (BM25) · access_log  │  │
│  │  tasks · hive_events · dream_log                     │  │
│  └──────────────────────────────────────────────────────┘  │
│                                                             │
│  ┌─────────────┐  ┌─────────────┐  ┌────────────────────┐  │
│  │    Scorer   │  │  Selector   │  │    MCP Server      │  │
│  │ (Ramanujan  │  │ (Lazy Greedy│  │   31 tools · stdio │  │
│  │  temporal)  │  │  submodular)│  │   VS Code · Claude │  │
│  └─────────────┘  └─────────────┘  └────────────────────┘  │
└─────────────────────────────────────────────────────────────┘
```

Five interfaces, all owned in-tree, no third-party types in the public API. Each has a kill switch for testing or degraded-mode operation.

---

## Environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `TOTAL_RECALL_DB` | `~/.total_recall.db` | Database path |
| `TOTAL_RECALL_MODEL` | `all-MiniLM-L6-v2` | Sentence-transformer model |
| `TOTAL_RECALL_LLM_URL` | — | OpenAI-compatible LLM for HyDE + dreaming |
| `TOTAL_RECALL_LLM_MODEL` | `llama3` | LLM model name |
| `TOTAL_RECALL_WORKING_CAP` | `2000` | Working-tier capacity |
| `TOTAL_RECALL_DEDUP_THRESHOLD` | `0.78` | Cosine similarity above which new memories are treated as duplicates |
| `TOTAL_RECALL_TEMPORAL` | `on` | Set `off` to disable recency boosting |
| `TOTAL_RECALL_INDEX` | auto | Set `bruteforce` to skip HNSW |
| `ANTHROPIC_API_KEY` | — | Claude API (dreaming, backlog runner) |
| `GITHUB_TOKEN` | — | GitHub Copilot / Models API |
