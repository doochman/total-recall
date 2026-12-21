<p align="center">
  <img src="https://raw.githubusercontent.com/doochman/total-recall/main/docs/img/logo.png" width="200" alt="Total Recall">
</p>

<h1 align="center">Agents do the work. You make the calls.</h1>

<p align="center">
  <b>Total Recall</b> is a shared backlog for people and coding agents.<br>
  Agents claim the cards and prove their work. Everything that needs you arrives in one inbox, as a choice.
</p>

<p align="center">
  <a href="https://github.com/doochman/total-recall/actions/workflows/ci.yml"><img src="https://github.com/doochman/total-recall/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://pypi.org/project/total-recall-board/"><img src="https://img.shields.io/pypi/v/total-recall-board?color=5a5aff" alt="PyPI"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-5a5aff" alt="Python 3.10 or newer">
  <img src="https://img.shields.io/badge/API-REST_·_MCP_·_webhooks-a78bfa" alt="REST, MCP and webhooks">
  <a href="https://github.com/doochman/total-recall/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache_2.0-5a5aff" alt="Apache 2.0 licence"></a>
</p>

<p align="center">
  <a href="#try-it-in-a-minute"><b>Try it</b></a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#use-it-on-your-project">Use it</a> ·
  <a href="#build-on-it"><b>Build on it</b></a> ·
  <a href="#for-a-team">For a team</a> ·
  <a href="#learn-more">Docs</a> ·
  <a href="https://doochman.github.io/total-recall/">Website</a> ·
  <a href="https://doochman.github.io/total-recall/docs/reference.html">API reference</a>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/doochman/total-recall/main/docs/img/inbox.png" width="900" alt="The inbox: nine things need you, three of them decisions. The top one, from an agent mid-work: imports over 50 MB fail, stream them or raise the limit? Three options, each with its trade-off in one line, the recommended one already picked, and one Decide button. Beside it, the agents at work.">
</p>

Coding agents can work all day and all night. What runs out is **you**: your attention, and your confidence that "done"
really means done. Total Recall makes three promises:

<table>
<tr>
<td width="33%" valign="top"><b>One inbox</b><br>Decisions, reviews and stuck work come to one list, ranked by how much work each answer frees. Nothing else interrupts you.</td>
<td width="33%" valign="top"><b>Every call is a choice</b><br>Each item arrives with its options and a recommendation already picked, plus "something else" and Trash. The server refuses a question that brings no options, so no agent can forget.</td>
<td width="33%" valign="top"><b>Done means proven</b><br>A card says how to tell it is done. Agents post evidence, pull requests report CI back, and agents never merge, deploy or decide.</td>
</tr>
</table>

## Try it in a minute

```bash
uvx total-recall-board demo        # then open http://localhost:7331/board
```

A made-up product with agents at work and decisions waiting; nothing of yours is touched. Answer the top decision (the
recommended option is already picked), press `b` for the board and `?` for every key. No uv? `pipx run total-recall-board demo`.

<p align="center">
  <img src="https://raw.githubusercontent.com/doochman/total-recall/main/docs/img/demo.gif" width="820" alt="The demo: the top decision answered with its recommended option in one press, Undo offered, the count dropping, then the board with every card, the decided one now in Done.">
</p>

## How it works

<p align="center">
  <img src="https://raw.githubusercontent.com/doochman/total-recall/main/docs/img/loop.svg" width="860" alt="The loop: intake, a backlog of cards with an Accept line, agents claiming cards on a lease and working on branches, proof from checks and CI, you in the inbox, and what you decide remembered for the next agent.">
</p>

- **A card is a contract**: what is wrong, what to do, and an **Accept line** saying how anyone can tell it is done. It can
  name a check, a command that passes only when the work does.
- **Agents claim cards on a lease**, read what they need first, work on a branch, and post evidence that says what is proven
  and what is not. Each card names the model strong enough for it, from a small local model to a frontier one.
- **What needs a person becomes a decision.** A stuck agent asks with options and a recommendation; the card waits for your
  answer, then goes back to the agents with it.
- **You merge.** A green pull request lands in your inbox, and merging closes the card. Autonomy is earned per kind of work
  from first-try passes, and lost again when a card reopens.
- **What you decide is remembered.** Your answers are written into each repository's `AGENTS.md`, so last week's call steers
  this week's agents.

## Use it on your project

```bash
total-recall hive start --db ~/team.db &     # the backlog and its API on :8000
total-recall explore --db ~/team.db          # the board and inbox on http://localhost:7331/board
claude mcp add -s user total-recall-work -- total-recall mcp --work     # give Claude Code the work tools
```

Type one sentence into *Add a card* and a model drafts it, Accept line included, for you to check. From then on any Claude
Code session can see the inbox, claim the next card, post evidence and hand back a question, and `tr-board start <card>`
gives a card its own branch and worktree and opens Claude Code there. The Claude Code plugin brings the tools and the skills
in one step: `/plugin marketplace add doochman/total-recall`.

For when you sleep: the [night shift](https://github.com/doochman/total-recall/blob/main/docs/NIGHT-SHIFT.md) reruns every
test suite with no AI involved and has a brief ready by morning, and the
[loop service](https://github.com/doochman/total-recall/blob/main/docs/LEAVE-THE-DESK.md) runs agents unattended within daily
limits while you decide from your phone.

## Build on it

Total Recall is an open platform. The board, the command line and every agent use one API, and so can your tools: file a card
when a build breaks, post new decisions to a chat, chart the backlog, mirror another tracker, or plug in another agent host.

| You want to | Use | Guide |
|---|---|---|
| Read or write cards from a script, CI or an app | **REST**: 73 operations, [every one on the website](https://doochman.github.io/total-recall/docs/reference.html) with its parameters | [API.md](https://github.com/doochman/total-recall/blob/main/docs/API.md) |
| Let any AI agent work the backlog | **MCP**: nine tools, over stdio or Streamable HTTP at `/mcp/work` | [WORK-MCP.md](https://github.com/doochman/total-recall/blob/main/docs/WORK-MCP.md) |
| React the moment something changes | **Webhooks**: a signed POST for every change | [WEBHOOKS.md](https://github.com/doochman/total-recall/blob/main/docs/WEBHOOKS.md) |
| Catch up on what changed since you last looked | **The ledger**: `GET /api/events?since=<id>`, every state change in order | [API.md](https://github.com/doochman/total-recall/blob/main/docs/API.md#follow-changes) |

**Give your app its own identity.** Add it on the board as a person ("CI bot") with the smallest role and only the boards it
needs, and use its token. Everything it writes carries its name, and you can remove it on its own.

```bash
# File a card when CI goes red (X-TR-Agent names the tool in the record)
curl -X POST "$HIVE/api/tasks" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -H "X-TR-Agent: ci-bot" \
  -d '{"title": "main is red: test_export fails", "project": "web",
       "description": "**What.** The nightly run failed.\n\n**Accept.** The suite passes on main."}'

# Ask a person to choose: it lands in their inbox with your recommendation picked
curl -X POST "$HIVE/api/tasks" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"title": "DECIDE: export format", "project": "web", "metadata": {"kind": "decide", "recommended": "csv",
       "options": [{"key": "csv", "label": "CSV", "detail": "opens in a spreadsheet"}, {"key": "json", "label": "JSON"}]}}'

# Any MCP host: the same work tools over HTTP, scoped to the token's role and boards
claude mcp add --transport http total-recall "$HIVE/mcp/work" --header "Authorization: Bearer $TOKEN"
```

The rules travel with the API, so an integration cannot get round them: a person's token sees only that person's boards and
cannot answer a decision, and anything that would reach a person without a choice is refused with a 422 that says what to
send. What is stable, and how errors read, is in [API.md](https://github.com/doochman/total-recall/blob/main/docs/API.md#what-is-stable).
Built something? Show it in [Discussions](https://github.com/doochman/total-recall/discussions).

## For a team

<table><tr>
<td width="28%" valign="top"><img src="https://raw.githubusercontent.com/doochman/total-recall/main/docs/img/inbox-phone.png" alt="The inbox on a phone, dark: a decision with its options as large buttons"></td>
<td valign="top">

- **Invite with a link and a role** (viewer, guest, maintainer or admin) and tick the boards each person may open. The server
  checks every request, not only the buttons.
- **Everyone works on their own machine.** A teammate runs one line from their invitation,
  `uvx total-recall-board join '<link>'`, which finds their clones and connects their own Claude Code; their agent works as them.
- **Decide from anywhere.** On a phone the board opens on the inbox, over a private network such as Tailscale.
- **Bring your own AI key** for drafting and splitting cards; it stays in your browser.
- **Host it for a squad** on one small server, with backups, company sign-in, decisions in Slack, Teams or Trello, and
  `total-recall server-check` to prove it is set up right: [docs/TEAMS.md](https://github.com/doochman/total-recall/blob/main/docs/TEAMS.md).

</td></tr></table>

## Safe by design

- **Agents never merge, deploy, spend money or message anyone.** They work on branches and open pull requests.
- **Agents never answer a decision.** The work tools have no decide tool, and a person's token cannot answer one.
- **No command on a card runs until a person has read it**, and changing one character asks again.
- **Your code and data stay with you**: one SQLite file on your machine, and nothing is uploaded or reported
  ([telemetry](https://github.com/doochman/total-recall/blob/main/docs/telemetry.md)). The
  [threat model](https://github.com/doochman/total-recall/blob/main/docs/SECURITY-MODEL.md) says what is defended and what is not.

## Measured, not guessed

Each big design choice followed a measurement on real work. Plain search proved as good as a vector engine for starting a
card ([study](https://github.com/doochman/total-recall/blob/main/docs/research/CARD-REPLAY-RESULT.md)). A 7B local model makes
exact edits and one-file fixes reliably and little more: a tool, not a worker
([study](https://github.com/doochman/total-recall/blob/main/docs/research/UNATTENDED-WORK-TESTED.md)). One small server carries
50 agents at a p95 of 73 ms, and a board of 52,000 cards at 29 ms
([results](https://github.com/doochman/total-recall/blob/main/docs/ARCHITECTURE.md#data-and-scale)).

## Status

Young, and in daily use: 0.5 is the first public release, run by its author as a squad server on several real projects.
Nearly 1,500 tests run in CI on Python 3.10 to 3.13, with CodeQL and OpenSSF Scorecard on every change. Next: two people on
one squad server daily, decisions from Slack and Trello, and an outside squad joining in under ten minutes. The roadmap and
its gates are on [the website](https://doochman.github.io/total-recall/#roadmap).

<details><summary><b>Do I need Claude? Can I use local models?</b></summary>

Any agent that can make HTTP calls, speak MCP or run a shell command can work the backlog. Claude Code fits best, because the
work tools, `tr-board start` and the loop service are built around it. Local models (through Ollama) suit small, checkable
edits, and the backlog routes only those cards to them.
</details>

<details><summary><b>Does it replace GitHub, Jira or Linear?</b></summary>

It works beside GitHub: pull requests, CI and reviews stay there and report back to the card. It replaces the tracker for work
agents do, because a card here is a contract an agent can be held to: an Accept line, a check, a lease and evidence.
</details>

<details><summary><b>What does it cost?</b></summary>

Nothing: it is open source (Apache 2.0) and runs on your machine. You pay for the agents you use. The night shift spends no
tokens, and the morning brief is capped at $3.
</details>

<details><summary><b>Why is it called Total Recall?</b></summary>

It began as a memory layer for agents (`from total_recall import MemoryStore`, still here and tested). Measurement showed the
backlog does not need it, but the name stayed: the record of every decision and hand-back is the memory that matters.
</details>

## Learn more

| Start here | Then |
|---|---|
| [The guide](https://github.com/doochman/total-recall/blob/main/docs/GUIDE.md): the inbox, roles, the trust ladder, settings | [The agent contract](https://github.com/doochman/total-recall/blob/main/docs/HARNESS.md): claiming, context, evidence, handing back |
| [Running it for a team](https://github.com/doochman/total-recall/blob/main/docs/TEAMS.md) and [joining one](https://github.com/doochman/total-recall/blob/main/docs/JOINING.md) | [The API](https://github.com/doochman/total-recall/blob/main/docs/API.md), [the work MCP](https://github.com/doochman/total-recall/blob/main/docs/WORK-MCP.md) and [webhooks](https://github.com/doochman/total-recall/blob/main/docs/WEBHOOKS.md) |
| [Sharing the board](https://github.com/doochman/total-recall/blob/main/docs/SHARING-THE-BOARD.md) and [hosting it](https://github.com/doochman/total-recall/blob/main/docs/HOSTING.md) | [The architecture](https://github.com/doochman/total-recall/blob/main/docs/ARCHITECTURE.md) and [the threat model](https://github.com/doochman/total-recall/blob/main/docs/SECURITY-MODEL.md) |
| [The night shift](https://github.com/doochman/total-recall/blob/main/docs/NIGHT-SHIFT.md) and [leaving the desk](https://github.com/doochman/total-recall/blob/main/docs/LEAVE-THE-DESK.md) | [Notifications](https://github.com/doochman/total-recall/blob/main/docs/NOTIFY.md), [Trello](https://github.com/doochman/total-recall/blob/main/docs/TRELLO.md) and [every page](https://github.com/doochman/total-recall/blob/main/docs/README.md) |

## Contributing

Welcome. [CONTRIBUTING.md](https://github.com/doochman/total-recall/blob/main/CONTRIBUTING.md) covers setup; sign off each commit
with `git commit -s` ([DCO](https://github.com/doochman/total-recall/blob/main/DCO.md)). Report security issues privately
([SECURITY.md](https://github.com/doochman/total-recall/blob/main/SECURITY.md)); ideas go in
[Discussions](https://github.com/doochman/total-recall/discussions) and bugs in [Issues](https://github.com/doochman/total-recall/issues).

```bash
pip install -e ".[dev,hive]"
pytest tests/ && ruff check src/ tests/ tools/ benchmarks/     # what CI runs
```

[Apache 2.0](https://github.com/doochman/total-recall/blob/main/LICENSE) (releases up to 0.5.0 were MIT).
