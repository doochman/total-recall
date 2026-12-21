# The board's API: connect your own tools

Everything the board, the `tr-board` command and the agents do goes through one HTTP API on the Hive. Your own tools can use it
too: a CI job that files a card when a build breaks, a chat bot that posts new decisions, a dashboard, a bridge to another
tracker. This page is the guide. The full list of routes is [on the website](https://doochman.github.io/total-recall/docs/reference.html), and live on your Hive at **`/docs`** with every field; the
machine-readable spec is at **`/openapi.json`**.

There are four ways in. Pick the first one that fits:

| You want to | Use | Page |
|---|---|---|
| React when something changes (a card claimed, a decision taken) | **Webhooks out**: a signed POST to your URL for every change | [WEBHOOKS.md](WEBHOOKS.md) |
| Let an AI agent work the backlog | **The work MCP**: nine tools, over stdio or HTTP | [WORK-MCP.md](WORK-MCP.md) |
| Read or write cards from a script, CI or another app | **The REST API**, below | this page |
| Mirror a Trello board | **The Trello bridge** | [TRELLO.md](TRELLO.md) |

## Tokens

Every call except `GET /health` needs `Authorization: Bearer <token>`. There are two kinds of token.

| Token | Where it comes from | What it can do |
|---|---|---|
| **A person's token** | The board: Settings › People › add someone, or their own Settings › You › Connect your agent. It is the `t=` part of their personal link. | What their role allows (a viewer or guest reads; a maintainer claims, edits and comments), on **their boards only**. A card on another board answers 404. It never answers a decision. Everything it writes carries the person's name. |
| **The operator's token** | The server's environment: `HIVE_SECRET` (read and write), `HIVE_READ_TOKEN` (read only), `HIVE_ADMIN_TOKEN` (everything). | Every board. Keep it on the server and for the server's own jobs (backups, webhooks). |

**Say who is calling.** Send `X-TR-Agent: <name>` with a write (`ci-bot`, `claude`): the record and `created_by` then read
"ci-bot (CI bot)" with a person's token, or "ci-bot" with the operator's, instead of "api". The header works on `/mcp/work`
too: every tool call is signed with it unless the call names an `agent` itself.

**For an app, make it a person.** Add a person named after the app ("CI bot", "Grafana") with the smallest role that works and
only the boards it needs, and use its token. You can see when it was last used and remove it on its own, and the ledger names it.
In server mode a person's link works for 90 days (`TR_LINK_DAYS`; `0` means no limit), so plan to renew an app's token, or set
the limit for your server.

## Cards

A card is the unit of work. What you get back from `GET /api/tasks/{id}`:

```json
{
  "id": "6c5d8cb2-4f84-4522-a123-789b1b835e22",
  "title": "Export the board as CSV",
  "description": "**What.** ...\n\n**Do.** ...\n\n**Accept.** a test that round-trips a card passes",
  "status": "todo",
  "priority": 20,
  "metadata": {"project": "web", "epic": "R", "badge": "bug", "claimed_by": null, "blocked_by": []},
  "open_blockers": [],
  "blocks": []
}
```

- **`status`** is one of `todo`, `in-progress`, `needs-review`, `done`, `rejected`.
- **`priority`**: a lower number comes first. The board's drag-to-reorder sets it.
- **`metadata.project`** is the board the card is on. Other common keys are `epic`, `badge`, `kind` (`decide` for a decision,
  `you` for a step only a person can do), `options` and `recommended` (on a decision), `blocked_by` (card ids), and `claimed_by`
  with `lease_expires` (who holds it). `PATCH` merges `metadata` key by key; a `null` value removes the key.
- **Anything for a person is a choice.** The Hive refuses (422) what would reach a person without one:
  - a decision (`kind: decide`, or a title written `DECIDE`) without two to four `options`, each `{key, label, detail}`, and a
    `recommended` key among them;
  - a give-back whose `reason` ends in a question mark, unless the body brings `{options, recommended, question?, for?}`;
  - a comment of `kind: question` on a card that is not a decision, unless it brings the same.

  A question that brings a choice opens a decision (`DECIDE: <the question>`, `metadata.asked_on` the card) and the card waits
  for it (`blocked_by`): answering the decision frees the card for the agents again, rather than closing it. The board adds
  "something else" in words and Trash to every choice. A person's step (`kind: you`) comes with its own choice, Done or Not now.
  Decisions written before the rule still answer; give them options with `PATCH`.
- **Short ids**: anywhere a card id goes in a path, its first 8 characters work (6 at least).
- **The Accept line**: a card says how a person checks it is done. `GET /api/schema` describes a good card and `GET /api/lint`
  lists cards that break the rules.

## Recipes

The examples use `HIVE=https://your-hive` and `TOKEN=<a token>`.

```bash
auth=(-H "Authorization: Bearer $TOKEN")

# The open cards of a board, most urgent first (status: open, all, or one status; limit up to 10000;
# "truncated" and "next_offset" say when there are more)
curl -s "${auth[@]}" "$HIVE/api/tasks?project=web&status=open&limit=200"

# Search on the server: cards whose title or text holds every word, a page at a time
curl -s "${auth[@]}" "$HIVE/api/tasks?project=web&q=export%20windows&limit=20&offset=0"

# One card, by its short id, and its timeline
curl -s "${auth[@]}" "$HIVE/api/tasks/6c5d8cb2"
curl -s "${auth[@]}" "$HIVE/api/tasks/6c5d8cb2/comments"

# File a card (a build broke, a customer asked)
curl -s "${auth[@]}" -H 'Content-Type: application/json' -X POST "$HIVE/api/tasks" -d '{
  "title": "The nightly build fails on Windows",
  "project": "web", "priority": 50,
  "description": "**What.** Job 4127 failed in test_export.\n\n**Accept.** The nightly build is green on Windows.",
  "metadata": {"badge": "bug", "source": "ci"}}'

# Ask a person to choose: a decision card with options lands in their inbox
curl -s "${auth[@]}" -H 'Content-Type: application/json' -X POST "$HIVE/api/tasks" -d '{
  "title": "Decide: which export format first", "project": "web", "priority": 2,
  "description": "**Why.** Two customers asked.\n\n**Accept.** One option chosen.",
  "metadata": {"kind": "decide", "badge": "decision", "recommended": "a",
               "options": [{"key": "a", "label": "CSV", "detail": "opens in a spreadsheet"}, {"key": "b", "label": "JSON"}]}}'

# Comment on a card (kind: evidence, note, question, handover or opinion)
curl -s "${auth[@]}" -H 'Content-Type: application/json' -X POST "$HIVE/api/tasks/6c5d8cb2/comments" \
  -d '{"body": "Seen again in job 4131", "author": "ci", "kind": "note"}'

# Move a card, or change its fields
curl -s "${auth[@]}" -H 'Content-Type: application/json' -X PATCH "$HIVE/api/tasks/6c5d8cb2" -d '{"priority": 5}'

# Work like an agent: take the next card (a lease of two hours), keep it, give it back or hand it in
curl -s "${auth[@]}" -X POST "$HIVE/api/tasks/next?project=web&agent=ci"
curl -s "${auth[@]}" -X POST "$HIVE/api/tasks/6c5d8cb2/heartbeat?agent=ci"
curl -s "${auth[@]}" -X POST "$HIVE/api/tasks/6c5d8cb2/release?agent=ci&reason=needs%20a%20secret"

# What waits on people: decisions, questions, reviews
curl -s "${auth[@]}" "$HIVE/api/inbox?project=web"

# A person's choice on a card, for a bridge (Slack, Trello) with the operator's token: back, later, done, trash, restore,
# other (with text), or undecide (the person who decided takes it back, within ten minutes)
curl -s "${auth[@]}" -H 'Content-Type: application/json' -X POST "$HIVE/api/tasks/6c5d8cb2/act" -d '{"action": "later"}'

# The whole board as JSON or Markdown
curl -s "${auth[@]}" "$HIVE/api/export?project=web"
```

## Follow changes

**The ledger** is the reliable way to keep another system in step. `GET /api/events?since=<id>` returns every state change in
order (`created`, `claimed`, `status`, `released`, `decided`, `comment`, ...), each with an increasing `id`. Keep the last `id`
you handled and ask again from it: you miss nothing and see nothing twice. Filter with `card=` or `kind=`. Webhooks out
([WEBHOOKS.md](WEBHOOKS.md)) do exactly this for you and POST each event, signed.

`GET /api/stream` is a Server-Sent Events stream that says *something changed* the moment it does (use it to refresh a screen,
then read the ledger for what). It does not replay what you missed.

## Agents

An AI agent should use the **work MCP** rather than the routes above: it carries the rules (an agent never takes a decision, works
to the Accept line, says what is not proven, never merges) in its tool descriptions.

- **On the agent's machine:** `claude mcp add total-recall-work -e HIVE=$HIVE -e HIVE_TOKEN=$TOKEN -- total-recall mcp --work`.
- **Over HTTP**, for hosts that cannot run a local command: point an MCP client that speaks Streamable HTTP at **`$HIVE/mcp/work`**
  with the same Bearer token and an `X-TR-Agent` header. Every tool calls the routes above with that token, so a person's agent
  keeps to their boards. Over HTTP, `attach` takes the file's bytes (base64) and never reads a path on the server.

See [WORK-MCP.md](WORK-MCP.md).

## When a call is refused

Errors are JSON, `{"detail": "..."}`, in words meant to be read.

| Code | Means |
|---|---|
| 401 | No token, or one this Hive does not know (wrong, expired, or the person was removed). Sign in again or get a new link. |
| 403 | The token's role may not do this, or the board is not one of theirs (for a write). A decision answered with a token is 403. |
| 404 | No such card, or not on one of your boards. |
| 409 | The card is held by someone else on a live lease, or a short id matches more than one card. |
| 422 | The request is malformed: an unknown field (the server refuses rather than drops it), a bad status or limit, or something meant for a person that offers no choice (see Cards). |

## What is stable

The routes the board, `tr-board` and the work MCP depend on are the ones on this page: `/api/tasks` and its sub-routes,
`/api/events`, `/api/inbox`, `/api/export`, `/api/boards`, `/api/stream` and `/mcp/work`. Changes to them are written in
CHANGELOG.md. Other routes serve the board's own screens and the older memory library, and may change. There is no version
prefix yet.

**Sizes.** One writer serialises every write: about 2 ms a write, some 200 writes a second back to back on half a CPU. A list
is capped at 10,000 cards a call.
