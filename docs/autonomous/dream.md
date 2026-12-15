# Dream Engine

The dream engine is an idle-triggered REM scheduler that runs memory consolidation and autonomous code drafting while your machine is idle.

## Launch

```bash
total-recall dream [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--idle MINUTES` | `20` | Minutes of inactivity before triggering a dream cycle |
| `--mode {rem,sleep,deep}` | `rem` | Dream mode (see below) |
| `--once` | off | Run one cycle immediately then exit |
| `--backlog` | off | Also run the backlog agent after each sleep cycle |
| `--no-backlog` | off | Force-disable backlog agent (overrides auto-detect) |
| `--force` | off | Bypass rate limiting between cycles |
| `--max-backlog N` | `5` | Maximum backlog items to process per cycle |
| `--backlog-model MODEL` | — | Override LLM model for backlog tasks |
| `--duration HOURS` | `8` | Total run time for `--mode deep` |
| `--interval MINUTES` | `5` | Minutes between deep-dream sub-cycles |
| `--parallel N` | `3` | Max parallel enrichment workers |
| `--repo PATH` | `.` | Git repo root for code-patching tasks |
| `--ollama MODEL` | — | Use a local Ollama model |
| `--openai MODEL` | — | Use an OpenAI model |
| `--db PATH` | `~/.total_recall.db` | Database path |

---

## Dream modes

### rem (default)

Full REM cycle: memory consolidation + enrichment + optional backlog agent.

```bash
total-recall dream              # idle daemon, Ctrl-C to stop
total-recall dream --once       # one REM pass then exit
```

### sleep

Memory consolidation only — no backlog agent, no code drafting. Faster and cheaper.

```bash
total-recall dream --mode sleep
total-recall dream --mode sleep --backlog   # consolidation + AI backlog loop
```

### deep

Long-running analysis loop — repeatedly enriches and consolidates memory over several hours without code implementation.

```bash
total-recall dream --mode deep --duration 2    # 2-hour analysis loop
total-recall dream --mode deep --duration 8 --interval 10
```

---

## Common patterns

### Single pass then exit

```bash
total-recall dream --once
```

### Single pass with backlog agent

```bash
export GITHUB_TOKEN=ghp_…
total-recall dream --once --backlog
```

### Force a pass immediately (bypass rate limit)

```bash
total-recall dream --once --backlog --force
```

### Continuous daemon — consolidation only

```bash
total-recall dream --mode sleep
```

### Full autonomous daemon

```bash
export ANTHROPIC_API_KEY=sk-ant-…
total-recall dream --backlog --idle 20
```

Or launch everything with:

```bash
total-recall boot . --dream --backlog
```

### Process up to 10 backlog items per cycle

```bash
total-recall dream --once --backlog --max-backlog 10
```

---

## How a REM cycle works

1. **Sleep pass** — `sleep` command runs: promotes hot episodic memories to semantic, compacts near-duplicate clusters
2. **Consolidation** — `consolidate` runs: removes exact near-duplicates (cosine ≥ 0.92)
3. **Enrichment** — tags memories with context, links related memories
4. **Backlog agent** (if `--backlog`) — Claude picks up `todo` tasks, drafts code on a `dream/YYYYMMDD-HHMM` git branch, marks tasks `needs-review`
5. **Dream log** — all activity is written to the database for `morning-report`

---

## API key auto-detection

The `--backlog` flag is auto-enabled when any of these are set:
- `ANTHROPIC_API_KEY`
- `GITHUB_TOKEN`
- `TOTAL_RECALL_LLM_API_KEY`
- `TOTAL_RECALL_OLLAMA_MODEL` ← **Ollama counts — no API key needed**

You do not need `--backlog` explicitly if a key (or Ollama model) is in your environment. Pass `--no-backlog` to disable it.

---

## Using Ollama as the LLM backend

Ollama lets you run the full dream engine — including backlog analysis and dream-log interpretation — with **no API key**, using a locally running model.

### Set up

```bash
export TOTAL_RECALL_OLLAMA_MODEL=llama3:8b
export TOTAL_RECALL_OLLAMA_URL=http://localhost:11434   # default, can omit
```

### Dream commands with Ollama

```bash
# Single REM cycle — one pass then exit
total-recall dream --once --ollama llama3:8b

# Single cycle with backlog agent
total-recall dream --once --backlog --ollama llama3:8b

# Run for 2 hours (deep analysis loop)
total-recall dream --ollama llama3:8b --duration 2 --mode rem

# Full overnight daemon (8 hours, cycles every 5 minutes)
total-recall dream --ollama llama3:8b --duration 8 --mode deep

# Background — safe to close terminal
nohup total-recall dream --ollama llama3:8b --duration 8 \
  > /tmp/dream.log 2>&1 &
echo "PID: $!  |  tail -f /tmp/dream.log"

# Interpret what the dream engine did
total-recall dream-log interpret --model llama3:8b
```

### Env var shortcut

If `TOTAL_RECALL_OLLAMA_MODEL` is set, you can drop the `--ollama` flag entirely:

```bash
export TOTAL_RECALL_OLLAMA_MODEL=llama3:8b
total-recall dream --once          # automatically uses llama3:8b
total-recall dream --duration 2    # 2-hour loop, no flags needed
```

### Checking server status

```bash
# Is Ollama responding?
curl http://localhost:11434/api/tags

# What models are available?
total-recall list-models

# If using Docker
docker exec total-recall-ollama ollama list
```
