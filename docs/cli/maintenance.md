# Maintenance Commands

## sleep

Run the heuristic sleep cycle on the episodic tier — no LLM required, safe to run at any time.

```bash
total-recall sleep [OPTIONS]
```

**Two-pass algorithm:**

1. **Graduated promotion** — episodic memories accessed ≥ `--min-accessed` times are promoted directly to semantic
2. **Cluster compaction** — near-duplicate episodic memories are clustered by cosine similarity. The highest-access survivor is promoted to semantic; the rest are deleted

| Flag | Default | Description |
|---|---|---|
| `--threshold FLOAT` | `0.88` | Cosine similarity for duplicate detection |
| `--min-accessed N` | `3` | Promote episodic memories accessed ≥ N times |
| `--db PATH` | `~/.total_recall.db` | Database path |

**When to use:**

| Command | When |
|---|---|
| `sleep` | Daily maintenance. Most-accessed episodics → semantic. No LLM needed. |
| `consolidate` | After bulk indexing. Remove exact/near-exact duplicates. |
| `consolidate-llm` | Richer synthesis. Needs Ollama or OpenAI. |
| `decay` | Reclaim space by evicting cold memories. |

**Examples:**

```bash
total-recall sleep
total-recall sleep --threshold 0.92 --min-accessed 5
```

---

## find-dupes

Scan for near-duplicate memory clusters without making any changes. Preview before running `consolidate`.

```bash
total-recall find-dupes [--db PATH]
```

---

## consolidate

Scan the memory store for near-duplicate entries and remove lower-quality copies. Uses stored float16 embeddings — no model re-load. Completes in seconds. Keeps the most-accessed version of each cluster.

```bash
total-recall consolidate [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--threshold FLOAT` | `0.92` | Cosine similarity cutoff. `0.97` = aggressive. |
| `--db PATH` | `~/.total_recall.db` | Database path |

**Examples:**

```bash
total-recall consolidate
total-recall consolidate --threshold 0.97   # aggressive dedup
```

---

## consolidate-llm

Cluster episodic memories by cosine similarity, call an LLM to synthesise each cluster into one canonical semantic memory, then delete the originals. Higher quality than `consolidate` but requires an LLM.

```bash
total-recall consolidate-llm [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--threshold FLOAT` | `0.88` | Cosine similarity threshold for clustering |
| `--min-cluster N` | `2` | Minimum cluster size to consolidate |
| `--tier TIER` | `episodic` | Tier to consolidate |
| `--model MODEL` | — | Ollama model name, e.g. `llama3`, `mistral` |
| `--openai MODEL` | — | OpenAI model name, e.g. `gpt-4o-mini` |
| `--dry-run` | off | Show cluster plan without making any changes |
| `--db PATH` | `~/.total_recall.db` | Database path |

**Examples:**

```bash
total-recall consolidate-llm --dry-run
total-recall consolidate-llm --model llama3
total-recall consolidate-llm --openai gpt-4o-mini
total-recall consolidate-llm --model mistral --threshold 0.85
```

---

## decay

Evict cold, low-access memories by Ebbinghaus importance score. Always use `--dry-run` first.

```bash
total-recall decay [OPTIONS]
```

**Score formula:** `importance = tanh(access_count / 5) × exp(-idle_days / half_life)`

Memories whose score falls below `--threshold` are evicted. The semantic tier is excluded by default.

| Flag | Default | Description |
|---|---|---|
| `--half-life DAYS` | `30` | Recency half-life in days |
| `--threshold FLOAT` | `0.05` | Importance threshold — evict below this |
| `--tiers TIER…` | `working episodic` | Tiers to scan |
| `--dry-run` | off | Preview candidates without deleting |
| `--db PATH` | `~/.total_recall.db` | Database path |

**Examples:**

```bash
total-recall decay --dry-run              # always preview first
total-recall decay --half-life 14         # more aggressive
total-recall decay --tiers working episodic --threshold 0.1
```

---

## reset-counts

Zero all `access_count` values. Use to repair inflation caused by search operations that artificially inflated access counts.

```bash
total-recall reset-counts [--db PATH]
```
