# Task Backlog

The task backlog is a lightweight todo list stored in the memory database. Tasks progress through a simple state machine and the dream engine picks them up automatically.

## States

```
todo → in-progress → needs-review → done
                   ↘ rejected
```

- **todo** — waiting to be picked up
- **in-progress** — dream cycle is working on it
- **needs-review** — code has been drafted on a git branch; awaits your approval
- **done** — merged and closed
- **rejected** — discarded

---

## task add

Add a new task to the backlog.

```bash
total-recall task add "TITLE" [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `"TITLE"` | required | Short task title |
| `--priority N` | `5` | Priority (1 = highest) |
| `--description TEXT` | — | Extended description / context |
| `--db PATH` | `~/.total_recall.db` | Database path |

```bash
total-recall task add "Draft connection pool"
total-recall task add "Refactor auth" --priority 1 --description "Use v2 API"
```

---

## task list

List tasks from the backlog.

```bash
total-recall task list [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--status STATUS` | all | Filter by status: `todo`, `in-progress`, `needs-review`, `done`, `rejected` |
| `--db PATH` | `~/.total_recall.db` | Database path |

```bash
total-recall task list
total-recall task list --status needs-review
total-recall task list --status todo
```

---

## task done

Mark a task as done.

```bash
total-recall task done TASK_ID [--db PATH]
```

---

## task reject

Mark a task as rejected.

```bash
total-recall task reject TASK_ID [--reason TEXT] [--db PATH]
```

---

## task update

Update a task's fields.

```bash
total-recall task update TASK_ID [OPTIONS]
```

| Flag | Description |
|---|---|
| `--priority N` | New priority |
| `--description TEXT` | New description |
| `--status STATUS` | New status |

```bash
total-recall task update abc123 --priority 3
total-recall task update abc123 --description "Updated scope"
```

---

## task rm

Permanently delete a task from the backlog.

```bash
total-recall task rm TASK_ID [--db PATH]
```

---

## backlog-run

Work through the open backlog autonomously using Claude. Requires `ANTHROPIC_API_KEY` or `GITHUB_TOKEN`.

```bash
total-recall backlog-run [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--model MODEL` | `claude-sonnet-4-5` | Claude model ID |
| `--max N` | `0` (all) | Maximum items to process |
| `--pause SECONDS` | `1` | Pause between items |
| `--mark-done` | off | Mark each item done after Claude analyses it |
| `--dry-run` | off | Preview items without calling the API |
| `--stop-on-error` | off | Halt on first API error instead of skipping |
| `--key API_KEY` | env | Anthropic API key (overrides `ANTHROPIC_API_KEY`) |
| `--db PATH` | `~/.total_recall.db` | Database path |

**Examples:**

```bash
total-recall backlog-run --dry-run          # preview items
total-recall backlog-run --max 3            # process 3 items
total-recall backlog-run --mark-done --pause 2
```

---

## log-prompt

Save a prompt to the vault for nightly synthesis. The dream engine incorporates these prompts into its next cycle.

```bash
total-recall log-prompt "PROMPT TEXT" [--db PATH]
```
