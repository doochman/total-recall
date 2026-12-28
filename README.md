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
  <a href="#see-how-the-work-moves">Leaderboard</a> ·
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

## See how the work moves

<p align="center">
  <img src="https://raw.githubusercontent.com/doochman/total-recall/main/docs/img/leaderboard.png" width="900" alt="The leaderboard for December, on the demo board: 25 cards finished, 46 created, 1 decision and 8 cards helped, each compared with last month; a bar for every day, stacked by person; four things worth a mention; and a podium with Priya Raman first, Maya Chen second and Sam Okafor third.">
</p>

- **The leaderboard** shows the team's week, month or year: what was finished, created and decided, and who helped whom. People and
  the AIs that worked for them are told apart. Each card counts once; imports and bulk edits stand on their own and lift nobody, and
  every number opens the cards behind it. An admin can switch it off.
- **The roadmap** puts the same cards in four columns, now, next, later and parked, each with who gains and what it waits for.
- **`tr-board news`** says what changed since you looked: answers, merges, closed cards. Agents read it before they ask you anything.
- **The merge queue keeps itself**: every open pull request, the ones ready to merge first, each with what it still needs.
- **Look before you file**: while you type a title, the board shows the cards that read like it, finished ones too. Agents are stopped
  once and shown the card that is already there.
- **Done means proven**: an AI cannot close a card with nothing on it to show for it. Cards whose status stopped being true are listed as
  loose ends, to put right in one press and undo in another.
- **Made for long backlogs**: join two cards that are the same work, change hundreds at once with a dry run and an undo, and let a
  card wait for a pull request.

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

For when you sleep: the [night shift](https://doochman.github.io/total-recall/docs/night-shift.html) reruns every
test suite with no AI involved and has a brief ready by morning, and the
[loop service](https://github.com/doochman/total-recall/blob/main/docs/LEAVE-THE-DESK.md) runs agents unattended within daily
limits while you decide from your phone.

## Build on it

Total Recall is an open platform. The board, the command line and every agent use one API, and so can your tools: file a card
when a build breaks, post new decisions to a chat, chart the backlog, mirror another tracker, or plug in another agent host.

**[The API docs](https://doochman.github.io/total-recall/docs/reference.html)**: every route, and the main ones with a worked example in curl, Python and JavaScript
beside the answer a real Hive gave to it. Put your Hive's address in once and every example on the site uses it.

| You want to | Use | Guide |
|---|---|---|
| Read or write cards from a script, CI or an app | **REST**: 101 operations, [every one on the website](https://doochman.github.io/total-recall/docs/reference.html), the main ones with worked examples | [The API guide](https://doochman.github.io/total-recall/docs/api.html) |
| Let any AI agent work the backlog | **MCP**: ten tools, over stdio or Streamable HTTP at `/mcp/work` | [The work MCP](https://doochman.github.io/total-recall/docs/work-mcp.html) |
| React the moment something changes | **Webhooks**: a signed POST for every change | [Webhooks](https://doochman.github.io/total-recall/docs/webhooks.html) |
| Catch up on what changed since you last looked | **The ledger**: `GET /api/events?since=<id>`, every state change in order | [Following changes](https://doochman.github.io/total-recall/docs/api.html#follow-changes) |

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
send. What is stable, and how errors read, is in [the API guide](https://doochman.github.io/total-recall/docs/api.html#what-is-stable).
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
  `total-recall server-check` to prove it is set up right: [docs/TEAMS.md](https://doochman.github.io/total-recall/docs/teams.html).
- **Many teams on one server.** Each team sees its own boards. A card that needs another team's work asks them: the request
  goes on their board for a person to accept or decline, and the card waits until they deliver. One portfolio shows who waits on
  whom: [docs/MANY-TEAMS.md](https://doochman.github.io/total-recall/docs/many-teams.html).

</td></tr></table>

## Safe by design

- **Agents never merge, deploy, spend money or message anyone.** They work on branches and open pull requests.
- **Agents never answer a decision.** The work tools have no decide tool, and a person's token cannot answer one.
- **No command on a card runs until a person has read it**, and changing one character asks again.
- **Your code and data stay with you**: one SQLite file on your machine, and nothing is uploaded or reported
  ([telemetry](https://doochman.github.io/total-recall/docs/telemetry.html)). The
  [threat model](https://doochman.github.io/total-recall/docs/security.html) says what is defended and what is not.

## Measured, not guessed

Each big design choice followed a measurement on real work. Plain search proved as good as a vector engine for starting a
card ([study](https://github.com/doochman/total-recall/blob/main/docs/research/CARD-REPLAY-RESULT.md)). A 7B local model makes
exact edits and one-file fixes reliably and little more: a tool, not a worker
([study](https://github.com/doochman/total-recall/blob/main/docs/research/UNATTENDED-WORK-TESTED.md)). One small server carries
50 agents at a p95 of 73 ms, and a board of 52,000 cards at 29 ms
([results](https://doochman.github.io/total-recall/docs/architecture.html#data-and-scale)).

## Maturity

**Beta.** 0.5.2 is the first public release. Its author runs it as a squad server every day on several real projects; it is not
yet proven with a second daily user or a second team. Measured on 28 December 2026:

| | |
|---|---|
| Tests | 1,698 pass in CI on Python 3.10 to 3.13, none failing, and the board is tested in a real browser; CodeQL and OpenSSF Scorecard on every change |
| Coverage, everything | 77% of lines, 72% of branches (the package, the board and the scripts; CI fails below 70%) |
| Coverage, the backlog | 90% of lines, 85% of branches (the API, access rules, teams, cards, the inbox, the leaderboard, the board) |
| How tests run | about 260 call functions directly, 850 drive the API or the board with each person's token, 610 are in files that start real processes |
| End to end | a 57-check rehearsal runs two teams on a real server in server mode on every build; every API example on the site is re-run |
| Least covered | the older memory library (4% to 49%) and paths that need outside services (email sign-in, Slack, Trello) |
| Real use | one squad server: 11 boards, 2,669 cards, 1,348 done, 401 decisions answered; opened on 12 of the last 14 days by one person, and on two days each by two others |

Reproduce: `pytest --cov --cov-branch` and `scripts/team-rehearsal`.

**Roadmap.** Each step has a gate from real use ([details and gates](https://doochman.github.io/total-recall/#roadmap)):

1. **Release and use it daily.** Built. Gate not met: it needs two people using it daily for two weeks.
2. **Decide where you already are** (Slack, Teams, Discord, Trello, webhooks, the phone app). Mostly built; a week of a
   stakeholder deciding from Slack or Trello is next.
3. **Safe to rely on** (verified sign-in, secret redaction, expiring links, backups and a restore drill, load tests). Mostly
   built; an outside squad joining in under ten minutes is next.
4. **Many teams on one server** (teams, requests between teams, the portfolio, each board's own webhooks). Built; proven only in
   the rehearsal so far, not yet by two real teams.
5. **Organisation** (Postgres, two Hive instances, an outside security review). Later, when a written limit is crossed.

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

Every guide is on [the docs site](https://doochman.github.io/total-recall/docs/guide.html), with search (press `/`).

| Start here | Then |
|---|---|
| [The guide](https://doochman.github.io/total-recall/docs/guide.html): the inbox, roles, the trust ladder, settings | [The agent contract](https://doochman.github.io/total-recall/docs/harness.html): claiming, context, evidence, handing back |
| [Running it for a team](https://doochman.github.io/total-recall/docs/teams.html) and [joining one](https://doochman.github.io/total-recall/docs/joining.html) | [The API](https://doochman.github.io/total-recall/docs/api.html), [the work MCP](https://doochman.github.io/total-recall/docs/work-mcp.html) and [webhooks](https://doochman.github.io/total-recall/docs/webhooks.html) |
| [Sharing the board](https://doochman.github.io/total-recall/docs/sharing.html) and [hosting it](https://doochman.github.io/total-recall/docs/hosting.html) | [The architecture](https://doochman.github.io/total-recall/docs/architecture.html) and [the threat model](https://doochman.github.io/total-recall/docs/security.html) |
| [The night shift](https://doochman.github.io/total-recall/docs/night-shift.html) and [leaving the desk](https://github.com/doochman/total-recall/blob/main/docs/LEAVE-THE-DESK.md) | [Notifications](https://doochman.github.io/total-recall/docs/notify.html), [Trello](https://doochman.github.io/total-recall/docs/trello.html) and [every page](https://github.com/doochman/total-recall/blob/main/docs/README.md) |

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
