# Approve / Reject Dream Branches

When the dream engine finishes working on backlog tasks it creates a git branch named `dream/YYYYMMDD-HHMM`. Use `approve` or `reject` to act on it after reviewing the code.

## approve

Merge a dream branch into the current branch after manual review. The dream branch is deleted after merge.

```bash
total-recall approve BRANCH [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `BRANCH` | required | Dream branch name, e.g. `dream/20260601-0300` |
| `--repo PATH` | `.` | Path to the git repository |
| `--db PATH` | `~/.total_recall.db` | Database path |

**Example:**

```bash
total-recall approve dream/20260601-0300
total-recall approve dream/20260601-0300 --repo /path/to/repo
```

## reject

Discard a dream branch without merging. Marks the associated tasks as `rejected`.

```bash
total-recall reject BRANCH [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `BRANCH` | required | Dream branch name |
| `--reason TEXT` | — | Reason for rejection (stored in task metadata) |
| `--repo PATH` | `.` | Path to the git repository |
| `--db PATH` | `~/.total_recall.db` | Database path |

**Example:**

```bash
total-recall reject dream/20260601-0300
total-recall reject dream/20260601-0300 --reason "out of scope"
```

## Workflow

```bash
# 1. Check morning report
total-recall morning-report

# 2. Look at the branch
git log dream/20260601-0300 --oneline
git diff main...dream/20260601-0300

# 3. Approve or reject
total-recall approve dream/20260601-0300
# or
total-recall reject dream/20260601-0300 --reason "needs rework"

# 4. Optionally re-queue with updated description
total-recall task update TASK_ID --description "new context"
```
