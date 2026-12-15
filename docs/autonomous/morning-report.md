# Morning Report

View what the background dream daemon did while your machine was idle.

```bash
total-recall morning-report [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--hours HOURS` | `8` | Look back this many hours |
| `--db PATH` | `~/.total_recall.db` | Database path |

Shows:
- Memory consolidation stats (memories promoted, duplicates removed, memories decayed)
- Backlog items processed
- Dream branches waiting for review

**Examples:**

```bash
total-recall morning-report
total-recall morning-report --hours 24
```

If a dream branch is waiting, you will see its name:

```
dream/20260601-0300 — 3 tasks drafted
  → total-recall approve dream/20260601-0300
  → total-recall reject dream/20260601-0300
```
