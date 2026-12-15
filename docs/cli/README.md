# CLI Reference — Overview

Total Recall has ~30 CLI commands organized into four groups.

```bash
total-recall COMMAND [OPTIONS]
```

Global flags:

| Flag | Description |
|---|---|
| `--version` | Show version and exit |
| `--help` | Show help for any command |

Most commands accept `--db PATH` to point at a specific database. Default: `TOTAL_RECALL_DB` env var or `~/.total_recall.db`.

---

## Command groups

### [Core commands →](./core.md)

Start the engine, search, store, and serve.

`boot` · `live-sync` · `explore` · `search` · `store` · `ask` · `store-file` · `stats` · `status` · `serve`

### [Memory operations →](./memory-ops.md)

Inspect and manage individual memories.

`warmup` · `recent` · `recall` · `update` · `delete` · `pin` · `unpin` · `tags` · `forget` · `export` · `import` · `clear`

### [Maintenance →](./maintenance.md)

Clean up, deduplicate, and promote memories.

`sleep` · `find-dupes` · `consolidate` · `consolidate-llm` · `decay` · `reset-counts`

### [Autonomous agent →](/autonomous/)

Task backlog, dream engine, and overnight results.

`task` · `dream` · `backlog-run` · `morning-report` · `approve` · `reject` · `log-prompt`

### [Hive Mind →](/hive/)

Shared memory server for teams and multi-agent workflows.

`hive-server` · `hive-status`
