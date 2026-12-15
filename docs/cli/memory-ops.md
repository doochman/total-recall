# Memory Operations

## warmup

Surface the top-k most-accessed memories without running an embedding search. Use this at the start of a session to orient the agent before it knows what to search for. No model load required.

```bash
total-recall warmup [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--k N` | `20` | Number of memories to return |
| `--tier` | all | Filter to a specific tier |
| `--min-accessed N` | `0` | Skip memories accessed fewer than N times |
| `--include-system` | off | Include dream-log and auto-indexed FILE: entries (hidden by default) |
| `--db PATH` | `~/.total_recall.db` | Database path |

**Examples:**

```bash
total-recall warmup
total-recall warmup --k 30
total-recall warmup --tier semantic --min-accessed 3
```

---

## recent

List the N most recently stored memories, newest first. Pure SQL — no embedding required.

```bash
total-recall recent [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--k / --limit / -n N` | `20` | Number of memories to show |
| `--tier` | all | Filter to a specific tier |
| `--since SPEC` | — | Show only memories from the last N hours/days, e.g. `2h`, `1d`, `30m` |
| `--tag TAG` | — | Filter by tag |
| `--db PATH` | `~/.total_recall.db` | Database path |

**Examples:**

```bash
total-recall recent
total-recall recent --k 50
total-recall recent --tier working
total-recall recent --since 2h
total-recall recent --since 1d --tag decision
```

---

## recall

Look up a single memory by its UUID and display full detail: text, tier, score metadata, access_count, timestamps. Increments `access_count`.

```bash
total-recall recall MEMORY_ID [--db PATH]
```

Get memory IDs from `search` or `recent` output.

**Example:**

```bash
total-recall recall abc123-def456
```

---

## update

Replace the text of an existing memory and regenerate its embedding.

```bash
total-recall update MEMORY_ID NEW_TEXT [--db PATH]
```

**Examples:**

```bash
total-recall update abc123 'corrected text here'
total-recall update abc123 'new text' --db ~/.myproject.db
```

---

## delete

Permanently remove one memory by UUID or by fuzzy search query.

```bash
total-recall delete [MEMORY_ID | --query TEXT] [--yes] [--db PATH]
```

| Flag | Description |
|---|---|
| `MEMORY_ID` | UUID of the memory to delete |
| `--query TEXT` | Find and delete the top-matching memory for this search query |
| `--yes` | Skip confirmation prompt |

**Examples:**

```bash
total-recall delete abc123
total-recall delete abc123 --yes
total-recall delete --query 'JWT refresh token decision'
total-recall delete --query 'old postgres note' --yes
```

---

## pin

Protect a memory from `decay` eviction and dream-cycle pruning. Pinned memories are marked with ★.

```bash
total-recall pin MEMORY_ID [--db PATH]
```

---

## unpin

Remove decay protection from a pinned memory.

```bash
total-recall unpin MEMORY_ID [--db PATH]
```

---

## tags

List all tags and their memory counts.

```bash
total-recall tags [--db PATH]
```

---

## forget

Find and delete all memories semantically similar to a topic. Useful for pruning stale information. Shows a preview and asks for confirmation unless `--yes` is passed.

```bash
total-recall forget QUERY [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `QUERY` | required | Topic or phrase to find and remove |
| `--threshold FLOAT` | `0.80` | Minimum cosine similarity to include in deletion |
| `--yes` | off | Skip confirmation prompt |
| `--db PATH` | `~/.total_recall.db` | Database path |

**Examples:**

```bash
total-recall forget 'old authentication logic'
total-recall forget 'deprecated v1 endpoints' --threshold 0.75
total-recall forget 'test fixtures' --yes
```

---

## export

Export every memory to a portable JSON file.

```bash
total-recall export [--output FILE] [--db PATH]
```

Output is a JSON array with keys: `id`, `tier`, `text`, `metadata`, `created_at`, `access_count`.

```bash
total-recall export                            # print to stdout
total-recall export --output backup.json
total-recall export --db ~/.myproject.db -o backup.json
```

---

## import

Bulk-load memories from a JSON file produced by `export`. Near-duplicates (cosine similarity > 0.90) are silently skipped, so re-importing is always safe.

```bash
total-recall import FILE [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `FILE` | required | Path to the JSON export file |
| `--tier` | from file | Override tier for all imported memories |
| `--db PATH` | `~/.total_recall.db` | Target database |

**Examples:**

```bash
total-recall import backup.json
total-recall import backup.json --db ~/.newproject.db
total-recall import backup.json --tier semantic
```

---

## clear

Delete memories from the database. **IRREVERSIBLE.**

```bash
total-recall clear [--tier TIER] [--yes] [--db PATH]
```

Without `--tier`, deletes everything. With `--tier`, deletes only that tier. Asks for confirmation unless `--yes` is passed.

```bash
total-recall clear --tier working         # clear scratchpad
total-recall clear --tier episodic --yes  # clear episodic without prompt
total-recall clear --yes                  # nuke everything
```
