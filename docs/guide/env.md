# Environment Variables

All environment variables are optional. Defaults work out of the box.

## Database

| Variable | Default | Description |
|---|---|---|
| `TOTAL_RECALL_DB` | `~/.total_recall.db` | Path to the SQLite database. Override per project. |

## LLM / AI backends

| Variable | Description |
|---|---|
| `ANTHROPIC_API_KEY` | Anthropic Claude direct API key (`sk-ant-…`). Used by `dream --backlog`, `backlog-run`, `consolidate-llm`. |
| `GITHUB_TOKEN` | GitHub token (`ghp_…`). Enables GitHub Models / GitHub Copilot inference via `models.inference.ai.azure.com`. Used as fallback when `ANTHROPIC_API_KEY` is not set. |
| `TOTAL_RECALL_LLM_API_KEY` | Custom OpenAI-compatible API key. |
| `TOTAL_RECALL_LLM_BASE_URL` | Base URL for a custom OpenAI-compatible endpoint. Used together with `TOTAL_RECALL_LLM_API_KEY`. |
| `TOTAL_RECALL_OLLAMA_MODEL` | **Local Ollama model name** — e.g. `llama3:8b`, `mistral:7b`, `phi3:mini`. No API key needed. When set, auto-enables backlog processing in `dream`. See [Ollama guide](#ollama--local-models) below. |
| `TOTAL_RECALL_OLLAMA_URL` | Ollama server base URL. Default: `http://localhost:11434`. Override for Docker, LAN GPU servers, or non-default ports. |

LLM backend priority order:
1. `ANTHROPIC_API_KEY`
2. `GITHUB_TOKEN` → GitHub Models
3. `TOTAL_RECALL_LLM_API_KEY` + `TOTAL_RECALL_LLM_BASE_URL`
4. `TOTAL_RECALL_OLLAMA_MODEL` → local Ollama (no key needed)

> Ollama is the only backend that **requires no API key** — just a running Ollama server and one env var.

---

## Ollama — local models

Set these two variables to route all LLM calls to a locally running Ollama instance:

```bash
export TOTAL_RECALL_OLLAMA_MODEL=llama3:8b
export TOTAL_RECALL_OLLAMA_URL=http://localhost:11434   # default, can omit
```

Once set, the following features use Ollama automatically — **no flags required**:

| Feature | Command | What the model does |
|---|---|---|
| HyDE query expansion | `ask` / `search` | Generates hypothetical document to improve recall |
| Memory consolidation | `consolidate-llm` | Synthesises cluster summaries |
| Backlog analysis | `backlog-run` | Breaks tasks into subtasks, scores against memory |
| Dream daemon | `dream` | Auto-enables backlog pass when `TOTAL_RECALL_OLLAMA_MODEL` is set |
| Dream journal | `dream-log interpret` | Writes first-person narrative of overnight activity |

### Running Ollama in Docker

If Ollama runs inside Docker (e.g. via `docker-compose.yml`), the model is still reachable on `localhost:11434` — set the same env vars and everything works identically.

To manage models in a Docker container:

```bash
# List installed models
docker exec total-recall-ollama ollama list

# Pull a new model
docker exec total-recall-ollama ollama pull mistral:7b

# Call the REST API directly
curl http://localhost:11434/api/tags
curl http://localhost:11434/api/generate \
  -H 'Content-Type: application/json' \
  -d '{"model":"llama3:8b","prompt":"hello","stream":false}'
```

### Quick model reference

| Model | Size | Use case |
|---|---|---|
| `phi3:mini` | 2.2 GB | CPU-only / fastest |
| `mistral:7b` | 4.1 GB | Fast, strong at code |
| `llama3:8b` | 4.7 GB | Best balance (recommended default) |
| `qwen2.5-coder:7b` | 4.7 GB | Code-heavy projects |
| `llama3:70b` | 40 GB | Near-GPT-4 quality (requires large VRAM) |

## Hive Mind auth

| Variable | Description |
|---|---|
| `HIVE_SECRET` | Master bearer token for the hive server. Auth is disabled if unset. |
| `HIVE_READ_TOKEN` | Read-only token for consumer agents. |
| `HIVE_ADMIN_TOKEN` | Admin token (full access + tier management). |
| `HIVE_URL` | Default hive server URL for `live-sync` thin-client mode. |

## Search / AI tuning

| Variable | Description |
|---|---|
| `TOTAL_RECALL_OLLAMA_MODEL` | Ollama model name for HyDE query expansion (e.g. `llama3`, `mistral`). Defaults to routing via `localhost:11434/v1`. |
| `TOTAL_RECALL_RERANK_MODEL` | Cross-encoder model for `search(rerank=True)` (default: `cross-encoder/ms-marco-MiniLM-L-6-v2`). Any `sentence-transformers` cross-encoder works. |

## Kill switches (tuning)

| Variable | Values | Description |
|---|---|---|
| `TOTAL_RECALL_TEMPORAL` | `off` | Disable FrecencyScorer. Search uses raw cosine similarity. |
| `TOTAL_RECALL_INDEX` | `bruteforce` | Force exact brute-force index (skip HNSW). Useful for tiny databases or debugging. |
| `TOTAL_RECALL_REPO_MAP` | `off` | Skip auto-map generation in `boot`. |
| `TOTAL_RECALL_REPO_MAP_PAGERANK` | `on` | Sort repo map entries by PageRank score. |
| `TOTAL_RECALL_WORKING_CAP` | integer | Override working-tier capacity (default `2000`). Useful for large monorepos. |

## Setting variables

### Shell session

```bash
export ANTHROPIC_API_KEY=sk-ant-…
export TOTAL_RECALL_DB=~/.myproject.db
total-recall boot .
```

### .env file

Create a `.env` file in your project root:

```bash
GITHUB_TOKEN=ghp_…
TOTAL_RECALL_DB=/home/user/projects/myapp/.total_recall.db
```

Load it before running:

```bash
source .env && total-recall dream --once --backlog
```

> Add `.env` to your `.gitignore` — it contains secrets.
