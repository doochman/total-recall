# The work MCP

Six tools over the Hive API, so Claude Code, other agent hosts and local models do the backlog loop (claim, read, work, put evidence, release or finish) without shell rules or the `tr` script. It is a stdio MCP server in `src/total_recall/work_mcp.py`. It is separate from the 31-tool memory MCP (`total-recall serve`), which stays optional.

## Add it to Claude Code

```
claude mcp add total-recall-work -- total-recall mcp --work
```

With the Hive elsewhere, a token and your own agent name:

```
claude mcp add total-recall-work -e HIVE=http://127.0.0.1:8000 -e HIVE_TOKEN=... -e TR_AGENT=claude-code -- total-recall mcp --work
```

Any host that runs a stdio MCP command takes the same command. `total-recall mcp --work --list` prints the six tool names and exits.

| Variable | Meaning |
|---|---|
| `HIVE` | The Hive URL. Default `http://127.0.0.1:8000`. |
| `HIVE_TOKEN` | Sent as `Authorization: Bearer ...` when set (the Hive's `HIVE_SECRET`). |
| `TR_AGENT` | The agent name on claims and comments. Every writing tool also takes an `agent` argument that wins for that call. |

## The six tools

| Tool | Does | Hive route |
|---|---|---|
| `inbox(project?)` | Read only: what waits on a person, most freeing first. | `GET /api/inbox` |
| `claim(project, tier?, budget?)` | Claims the next workable card and returns it with its context pack in one result. `{"task": null}` when nothing is workable. | `POST /api/tasks/next`, `GET /api/tasks/{id}/context` |
| `context(card, budget?)` | The context pack for a card. | `GET /api/tasks/{id}/context` |
| `evidence(card, text, kind?)` | Posts to the timeline. `kind` is `evidence` (default), `note`, `question`, `handover` or `opinion`. | `POST /api/tasks/{id}/comments` |
| `release(card, reason)` | Gives a held card back to `todo`; the reason is posted as a question. | `POST /api/tasks/{id}/release` |
| `done(card, evidence?)` | Posts the evidence if given, then marks the card done. The result carries `closed_with_open_blockers`. | `PATCH /api/tasks/{id}` |

A card may be named by its 8-character short form; the Hive resolves prefixes of six or more characters. Errors (a refusal, a card not held by you, an unreachable Hive) come back as a tool result with `isError`, in words, and never take the server down.

## The rules are in the tool descriptions

Every description says: never take a decision; work to the card's Accept line and no further; evidence says what is not proven; never merge. The model reads the descriptions, so the rules travel with the tools.

## Why there is no decide tool

The card that asked for this said "inbox, claim, context, evidence, decide, release". The product rule (`AGENTS.md`) is that people decide and agents never answer decisions. A `decide` tool would make that rule depend on the model behaving. So the sixth tool is `done`, and a decision stays a thing only a person answers on the board. An agent that hits one calls `release` (or `evidence` with kind `question`) and says what it needs. `inbox` lets it see what is already waiting on people.

## What is not built

No heartbeat tool (leases are as the Hive sets them), no attachments, no card creation or editing, and no SSE transport. The server speaks MCP protocol versions 2025-06-18, 2025-03-26 and 2024-11-05 by hand over newline-delimited JSON, because the official `mcp` package changed its server API between 1.x and 2.x; the older `server.py` does not run on `mcp` 2.x.
