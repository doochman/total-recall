# The work MCP

Ten tools over the Hive API, so Claude Code, other agent hosts and local models do the backlog loop (look around, claim, read, work, put evidence, file what they find, release or hand in for review) without shell rules, curl or the `tr` script. It is a stdio MCP server in `src/total_recall/work_mcp.py`, and the Hive serves the same tools over HTTP at `/mcp/work`. It is separate from the 31-tool memory MCP (`total-recall serve`), which stays optional.

## Add it to Claude Code

```
claude mcp add total-recall-work -- total-recall mcp --work
```

With the Hive elsewhere, a token and your own agent name:

```
claude mcp add total-recall-work -e HIVE=http://127.0.0.1:8000 -e HIVE_TOKEN=... -e TR_AGENT=claude-code -- total-recall mcp --work
```

Any host that runs a stdio MCP command takes the same command. `total-recall mcp --work --list` prints the tool names and exits.

| Variable | Meaning |
|---|---|
| `HIVE` | The Hive URL. Default `http://127.0.0.1:8000`. |
| `HIVE_TOKEN` | Sent as `Authorization: Bearer ...` when set (the Hive's `HIVE_SECRET`). |
| `TR_AGENT` | The agent name on claims and comments. Every writing tool also takes an `agent` argument that wins for that call. |
| `TR_AI` | The AI, when the agent name does not say it (`Opus 5.6`). |
| `TR_PERSON` | Whose AI this is, for the shared operator token only; the card then says "stated", not "signed in". With a personal token the Hive knows the person and ignores this. |

## The tools

| Tool | Does | Hive route |
|---|---|---|
| `inbox(project?)` | Read only: what waits on a person, most freeing first. | `GET /api/inbox` |
| `claim(project?, card?, tier?, budget?)` | Claims the next workable card of `project`, or the one named `card`, and returns it with its context pack in one result: the card in brief (id, title, who holds it, `lease_until` in words such as "2026-12-21 18:44 UTC (in 2h 0m)", open blockers), its text once, in the pack. `{"task": null}` when nothing is workable. A card someone else holds on a live lease is refused, with who holds it. | `POST /api/tasks/next` or `POST /api/tasks/{id}/claim`, `GET /api/tasks/{id}/context` |
| `context(card, budget?)` | The context pack for a card. | `GET /api/tasks/{id}/context` |
| `evidence(card, text, kind?)` | Posts to the timeline. `kind` is `evidence` (default), `note`, `question`, `handover` or `opinion`. On a card you hold it also renews your two-hour lease, so progress notes keep a long card yours. | `POST /api/tasks/{id}/comments`, `POST /api/tasks/{id}/heartbeat` |
| `release(card, reason)` | Gives a held card back to `todo`; the reason is posted as a question. A card you do not hold is refused with why: whose it is, or that it was handed in. | `POST /api/tasks/{id}/release` |
| `done(card, evidence?)` | Posts the evidence if given, then hands the card in for review (`needs-review`): a person accepts it in their inbox, or it closes when its pull request merges. Done means proven: with no evidence given and none on the card, it is refused. A second `done` on a card already handed in adds the evidence and nothing else (no second hand-in note). A decision or a person step is refused by name. The result carries `closed_with_open_blockers`. | `PATCH /api/tasks/{id}` |
| `find(project?, text?, status?, epic?, badge?, limit?)` | Read only. Without `project`, the boards you can see. With it, the open cards of a backlog (or `status` all, todo, ...), filtered by words in the title and text (the Hive searches, so a big board is not read whole), most urgent first, one short row each. A board name that does not exist says so, with the likely one meant. Look before you `propose`. | `GET /api/tasks?q=` |
| `propose(project, title, what, accept, do?, badge?, priority?, blocked_by?, options?, recommended?, new_board?, not_a_duplicate?)` | Files what the agent found as a new `todo` card with What, Do and Accept, at priority 200 unless it says otherwise (a person ranks it). With `options` and `recommended` it raises a decision instead: a decision card in a person's inbox, which the agent still cannot answer. A board name close to one that exists (`wbe` for `web`) is refused as a likely typo unless `new_board` is true. When an existing card reads very much like it, nothing is filed and the card is named; add to that one, or call again with `not_a_duplicate` true. A decision skips this. | `POST /api/tasks` |
| `ask_team(card, board?, title?, what?, accept?)` | Your card needs another team's work. Without `board`, the boards you may ask (every open board that belongs to a team). With it, files a request on their board (a person there accepts or declines it) and your card waits on it; you can read the request and comment, not work it. A decline comes back to your card as a question; a delivery is noted on it. Waiting on a bare id from a board you cannot open is refused: this is the way. | `GET /api/request-boards`, `POST /api/tasks/{id}/ask` |
| `attach(card, path or name+data, caption?)` | Attaches a file (a screenshot, a log) to the card's timeline, up to 15 MB: `path` reads a file on the machine that runs the tools (stdio), `name` and `data` (base64) work everywhere, HTTP included. Returns markdown to put the picture in your evidence. | `POST /api/tasks/{id}/attachments` |

Answers leave out empty fields below the top level, and `inbox` leaves out the buttons meant for the person, so a model reads less (the inbox of a busy board is under half the size). A card may be named by its 8-character short form; the Hive resolves prefixes of six or more characters. Errors (a refusal, a card not held by you, an unreachable Hive) come back as a tool result with `isError`, in words, and never take the server down.

## Over HTTP

For an agent host that cannot run a local command (a hosted assistant, a cloud agent), the Hive answers MCP's Streamable HTTP at
`POST /mcp/work`, with `Authorization: Bearer <token>`. It is stateless and answers every message (or batch) on its POST; it
offers no server-to-client stream (`GET` is 405). Every tool calls the Hive's own routes with the caller's token, so the tiers,
the board scope of a person's token and the refusals are exactly those of the REST API: a teammate's agent sees only their boards,
and a viewer can read but not write. Send `X-TR-Agent: <name>` once with each POST and every tool call is signed with it (`X-TR-AI` and, on the shared token, `X-TR-Person` work the same way). Over
HTTP `attach` takes `name` and `data` (base64) and refuses a `path`, because that would read a file on the server.

## The rules are in the tool descriptions

Every description says: never take a decision; work to the card's Accept line and no further; evidence says what is not proven; never merge; anything you ask a person is a choice. The model reads the descriptions, so the rules travel with the tools.

## Asking a person

`release` and `evidence` (kind `question`) take `options` and `recommended`. The Hive refuses a question for a person without
them, so it reaches the person as a decision, never as prose. The card you asked about waits for that decision and comes back to
the agents once it is answered. A give-back that does not ask (a blocker, a budget run out) needs no options: the person gets
"back to the agents", "tell them something" or "later".

## Why there is no decide tool

The card that asked for this said "inbox, claim, context, evidence, decide, release". The product rule (`AGENTS.md`) is that people decide and agents never answer decisions. A `decide` tool would make that rule depend on the model behaving. So `done` hands work in, the Hive refuses to close a decision by moving its status (403, for every token), and a decision stays a thing only a person answers on the board. An agent that hits one calls `release` (or `evidence` with kind `question`) and says what it needs. `inbox` lets it see what is already waiting on people.

## What is not built

No editing of a card's text (an agent says what it would change in `evidence`), and no server-to-client stream over HTTP. The server speaks MCP protocol versions 2025-06-18, 2025-03-26 and 2024-11-05 by hand over newline-delimited JSON, because the official `mcp` package changed its server API between 1.x and 2.x; the older `server.py` does not run on `mcp` 2.x.
