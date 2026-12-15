# Quick Start

## 1. Index your project

```bash
cd my-project
total-recall boot .
```

This starts two processes:
- **live-sync** — watches the directory for file changes and indexes them
- **Memory Explorer** — opens a force-graph visualization in your browser

Press `Ctrl-C` to stop both.

## 2. Search your memory

```bash
total-recall search 'authentication logic'
total-recall search 'JWT expiry' --k 10
total-recall search 'pool bug' --tier working
```

## 3. Store a decision

```bash
total-recall store 'Decided to use Postgres instead of SQLite for the user table'
total-recall store 'Auth uses JWT; refresh tokens expire after 7 days' --tier episodic
```

## 4. Ask a question

```bash
total-recall ask 'what did we decide about the database?'
total-recall ask 'open bugs' --tag bug
```

## 5. Check what was indexed

```bash
total-recall recent          # newest memories
total-recall stats           # tier breakdown
```

---

## Autonomous mode

Total Recall can work through your task backlog while you sleep. You can use a cloud API key **or** a free local Ollama model — no account required.

### With a cloud API key

```bash
export ANTHROPIC_API_KEY=sk-ant-…
# or
export GITHUB_TOKEN=ghp_…

total-recall boot . --dream --backlog
```

### With Ollama (free, local, no API key)

```bash
# Pull a model first (one-time)
./scripts/ollama-setup.sh           # installs Ollama + pulls llama3:8b
# or manually: ollama pull llama3:8b

export TOTAL_RECALL_OLLAMA_MODEL=llama3:8b
export TOTAL_RECALL_OLLAMA_URL=http://localhost:11434

# Single dream cycle
total-recall dream --once --ollama llama3:8b

# Dream for 2 hours
total-recall dream --ollama llama3:8b --duration 2 --mode rem

# Overnight — 8-hour autonomous loop
total-recall dream --ollama llama3:8b --duration 8 --mode deep
```

Both approaches run:
1. **live-sync** — continuous indexing
2. **Memory Explorer** — visualization
3. **Dream daemon** — REM cycles when idle (memory consolidation)
4. **Backlog agent** — analyses and drafts tasks using the LLM

In the morning:

```bash
total-recall morning-report
total-recall dream-log interpret   # AI narrative of what the engine did overnight
```

---

## Python API quick start

```python
from total_recall import MemoryStore

with MemoryStore("agent.db") as mem:
    # Store facts
    mem.remember("Alice is the lead engineer. She prefers async Python.")
    mem.remember("API deadline is Friday June 20th.")

    # Retrieve context for an LLM prompt
    ctx = mem.get_context("working on the billing API", max_chars=800)
    system_prompt = f"You are a helpful assistant.\n\nContext:\n{ctx}"

    # Direct Q&A
    answers = mem.ask("When is the deadline?")
    print(answers[0])  # → 'API deadline is Friday June 20th.'
```
