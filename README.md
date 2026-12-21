<p align="center">
  <img src="https://raw.githubusercontent.com/doochman/total-recall/main/docs/img/logo.png" width="220" alt="Total Recall">
</p>

<h1 align="center">You decide. Agents do the work.<br>The record proves it.</h1>

<p align="center">
  <b>Total Recall</b> is the backlog where coding agents do the work and you make the calls.<br>
  Everything that needs you lands in one inbox. Nothing counts as done until it is proven.
</p>

<p align="center">
  <a href="https://github.com/doochman/total-recall/actions/workflows/ci.yml"><img src="https://github.com/doochman/total-recall/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://pypi.org/project/total-recall-board/"><img src="https://img.shields.io/pypi/v/total-recall-board?color=5a5aff" alt="PyPI"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-5a5aff" alt="Python 3.10 or newer">
  <img src="https://img.shields.io/badge/runs-on_your_machine-a78bfa" alt="Runs on your machine">
  <img src="https://img.shields.io/badge/storage-one_SQLite_file-5a5aff" alt="One SQLite file">
  <a href="https://github.com/doochman/total-recall/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-Apache_2.0-5a5aff" alt="Apache 2.0 licence"></a>
</p>

<p align="center">
  <a href="#try-it-in-a-minute"><b>Try it in a minute</b></a> ·
  <a href="#the-loop">The loop</a> ·
  <a href="#the-backlog">The backlog</a> ·
  <a href="#use-it-on-your-own-project">Use it on your project</a> ·
  <a href="#how-it-fits-together">Architecture</a> ·
  <a href="#roadmap">Roadmap</a> ·
  <a href="https://github.com/doochman/total-recall/blob/main/docs/GUIDE.md">The guide</a> ·
  <a href="https://doochman.github.io/total-recall/"><b>The website</b></a>
</p>

<p align="center">
  <b>New in 0.5:</b> host one board for your whole squad. Each teammate joins in one line and works with their own Claude Code,
  <a href="https://github.com/doochman/total-recall/blob/main/docs/TEAMS.md">on a $4 server</a>.
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/doochman/total-recall/main/docs/img/inbox.png" width="900" alt="The inbox: nine things need you, three decisions and three to review. The top decision, free tier limits for launch, frees three cards; its options are a plain list with the recommended one already picked, and one Decide button. On the right, the agents at work and the agent on the loop.">
</p>

Coding agents can work all day and all night. What runs out is **you**: your attention, your decisions, and your confidence
that "done" really means done.

So Total Recall turns the work around. Agents take cards from a shared backlog, work on branches and post their evidence.
Whatever genuinely needs a person (a decision, a review, a question an agent got stuck on) comes to **one inbox**, ranked
by how much work your answer frees. Most answers take one tap, because every decision arrives with its options and a
recommendation already picked. The freed cards go straight back to the agents, and you merge.

<table>
<tr>
<td width="33%" valign="top"><b>🎯 Minutes, not hours</b><br>A day of agent work becomes a few decisions, each with a recommendation. Nothing else interrupts you.</td>
<td width="33%" valign="top"><b>✅ Proven, not claimed</b><br>Cards close on a passing check, pull requests report CI back, and your tests run again every night with no AI involved.</td>
<td width="33%" valign="top"><b>🏠 Yours</b><br>One SQLite file on your own machine. Agents never merge, deploy or spend money. You merge, always.</td>
</tr>
</table>

## Try it in a minute

```bash
uvx total-recall-board demo        # nothing to install first (needs uv), then open http://localhost:7331/board
```

<details><summary>Without uv, or from a clone</summary>

```bash
pipx run total-recall-board demo                                    # with pipx
git clone https://github.com/doochman/total-recall && cd total-recall
pip install ".[hive]" && total-recall demo                         # from a clone (Python 3.10 or newer)
```
</details>

The demo is a made-up startup with two products, agents at work and decisions waiting, so none of your files are touched.

<p align="center">
  <img src="https://raw.githubusercontent.com/doochman/total-recall/main/docs/img/demo.gif" width="860" alt="The first minute of the demo: the inbox with nine things waiting, the top decision answered with its recommended option in one press, the count dropping, then the board view with every card, and one card opened.">
</p>

1. **Answer the top decision.** The recommended option is already picked, so press **Decide**. Watch the count drop and the
   cards it was blocking go back to the agents.
2. **Press `b`** to see the backlog as a board, and **`?`** for every key.
3. **Open a card**: its Accept line, its pull request and CI, the evidence agents posted, and second opinions.
4. **Press your name** (top right) to invite a teammate, or to bring your own AI key.

`Ctrl-C` stops it, and `total-recall demo --fresh` starts again.

## The loop

<p align="center">
  <img src="https://raw.githubusercontent.com/doochman/total-recall/main/docs/img/loop.svg" width="900" alt="The Total Recall loop: 1 Intake, a sentence, your phone, a red night or a routine. 2 Backlog, cards with an Accept line and a check. 3 Agents claim a card on a lease, read its context first and work on a branch. 4 Proof, the card's check, CI and the night shift. 5 You, the inbox: decide, review, unblock, ranked by what it frees. 6 Memory: your decisions and the agents' hand-ins, written to AGENTS.md and read at the next start.">
</p>

Every piece of work goes round the same loop, and every step is written down: who claimed what, what they handed back,
what you decided and why. Four ideas make it work:

- **A card is a contract.** It says what is wrong, what to do, and its **Accept line**: how anyone can tell it is done. It
  can name a **check**, a command that passes only when the work is done.
- **A decision is a card only a person answers.** Agents never take one. It arrives as a few options with a recommendation,
  and answering it frees whatever was waiting.
- **The inbox is the only place you are needed.** Decisions, reviews, questions and stuck cards, ranked by how many open
  cards each answer frees, counted through chains of blockers and across projects.
- **What you decide is remembered.** Your answers are compiled into each repository's `AGENTS.md`, so a choice you made last
  week steers the agents this week.

## The backlog

<p align="center">
  <img src="https://raw.githubusercontent.com/doochman/total-recall/main/docs/img/board.png" width="900" alt="The board: four columns. Waiting on you holds three decisions, each a fork in the road with its options and the lenses asked for. To do and In progress hold cards with the model they need, their epic, their pull request and its CI state (PR #214 green, PR #88 red, PR #219 waiting for review), the agent holding the card, and its trust level. Done holds the finished cards.">
</p>

One board for all your projects, built so a person and an agent read the same thing:

- **Waiting on you** comes first: decisions only a person takes, each a *fork in the road* with its options.
- **Boards of your own.** Anyone who may edit cards starts a board from the switcher (*+ New board*) or with `tr board new`.
  It starts empty, says what it is for, and is archived, never deleted.
- **Each card says which model may take it**: *local* for small, checkable edits, *capable* for clear work, and *frontier*
  for design and judgement. Agents only claim what their model is strong enough for.
- **Pull requests live on the card**, with their CI state (*green*, *red*, *review*), kept in step with GitHub.
- **You can see who holds what.** An agent claims a card on a *lease*. If it goes quiet, the card comes back to you as stalled.
- **Autonomy is earned.** Each kind of work starts at *branch and pull request* (Trust L1) and earns more only from first-try
  passes. A card reopened after it was done drops it a level straight away.

## Use it on your own project

**1. Start your backlog and the board.**

```bash
total-recall hive start --db ~/team.db &     # the backlog and its API, on :8000
total-recall explore --db ~/team.db          # the board and the inbox: open http://localhost:7331/board
```

The board waits for the Hive to create the database, so the two lines can run one straight after the other.

**2. Add a card.** Type one sentence into *Add a card*, such as "The export button is missing on the project page". A model
drafts the card, with the work to do, an Accept line and a size, for you to check and save.

**3. Connect your agent.** For Claude Code, add the work MCP once (for every folder, so it is there in the worktrees too):

```bash
claude mcp add -s user total-recall-work -- total-recall mcp --work
```

Or install the Claude Code plugin, which brings the MCP and the skills: `/plugin marketplace add doochman/total-recall`, then
`/plugin install total-recall@total-recall`. Joining someone else's board? One line from your invitation does all of it:
`uvx total-recall-board join '<your link>'` ([docs/JOINING.md](https://github.com/doochman/total-recall/blob/main/docs/JOINING.md)).

Now any session can see the inbox, claim the next card, read what it needs to know first, post evidence, and hand a card
back with a question. Other agents use the same contract over HTTP, or `scripts/tr` from a shell: `scripts/tr start <card>`
gives a card its own branch and worktree, claims it, and opens Claude Code there.

**4. Answer, review, merge.** Questions and decisions arrive in your inbox. A green pull request appears there too. You
merge, and the card closes itself.

**5. Optional: keep going while you sleep.** The [night shift](https://github.com/doochman/total-recall/blob/main/docs/NIGHT-SHIFT.md) reruns every test suite overnight and
has a short brief ready by morning. The [loop service](https://github.com/doochman/total-recall/blob/main/docs/LEAVE-THE-DESK.md) runs agents unattended within daily limits,
and you can decide from your phone.

## How it fits together

<p align="center">
  <img src="https://raw.githubusercontent.com/doochman/total-recall/main/docs/img/architecture.svg" width="900" alt="How Total Recall fits together. You and your team reach the board over a private network. On your machine, the board on port 7331 and the Hive on port 8000, which holds the backlog in one SQLite file and serves REST and MCP. Agents (Claude Code, the loop service, local models) claim cards from the Hive and work in git worktrees, one branch per card. The night shift runs every test suite at night. pr_sync writes pull requests and their checks back onto the cards. GitHub holds the pull requests and CI, and you merge. Cloud agents work through a pull request.">
</p>

Two small processes and one file. The **Hive** holds the backlog and its record and serves it over REST and MCP. The
**board** is the inbox and the board for people. **Agents** are clients: anything that can make an HTTP call or speak MCP
can claim a card. GitHub stays where your code, pull requests and CI live, and reports back to the card. The
[guide](https://github.com/doochman/total-recall/blob/main/docs/GUIDE.md#architecture) has every part and where it lives in the code.

## Safe by design

- **Agents never merge, deploy, spend money or message anyone.** They work on branches and open pull requests.
- **Agents never answer a decision.** The work MCP has no decide tool, by design.
- **No command on a card runs until you have read it.** You approve it once at the machine, and changing a single character
  asks again.
- **Your code and data stay with you.** Nothing is uploaded or reported. Network calls go only where you point them: your
  model, GitHub through your own `gh`, Claude through your own `claude`.

## For a small team

<table><tr>
<td width="30%" valign="top"><img src="https://raw.githubusercontent.com/doochman/total-recall/main/docs/img/inbox-phone.png" alt="The inbox on a phone, dark: the count and minutes, then a decision with its options as large buttons"></td>
<td valign="top">

**Share the board.** Invite people with a personal link and a role (viewer, guest, maintainer or admin), and tick the boards
each one may open. The server checks every request, not only the buttons, and a guest's answer counts as a suggestion. Once
anyone but you can reach it, run the Hive with a secret and the board in server mode (`HIVE_SECRET=... TR_SERVER_MODE=1`), or
keep both on 127.0.0.1 behind Tailscale or a sign-in proxy: until then the People page warns that anyone who reaches the board
directly is an admin.

**Bring your own AI key.** The board drafts cards, suggests Accept lines and splits big cards with a model. Each person can
use the board's model or their own key for Claude, OpenAI or OpenRouter. The key stays in their browser and is never stored
or logged by the server.

**Give each board its links.** Each board can carry its architecture page, its target design, its docs and its running
environments. They appear on the board, on every card, and at the top of what an agent reads before it starts.

**Join from your own machine.** A teammate runs one line from their invitation (`total-recall join <their link>`): it finds or
clones the repositories their boards work on and connects their own Claude Code, so their agent works on their clones, as them
([docs/JOINING.md](https://github.com/doochman/total-recall/blob/main/docs/JOINING.md)).

**Decide from anywhere.** On a phone the board opens on the inbox, over a private network such as Tailscale
([docs/SHARING-THE-BOARD.md](https://github.com/doochman/total-recall/blob/main/docs/SHARING-THE-BOARD.md)).

**Host it for a squad.** One free-tier VM, backups off the machine, company sign-in if you want it, decisions in Slack or
Trello, webhooks to your own tools, and `total-recall server-check` to prove it is set up right: the host's checklist is
[docs/TEAMS.md](https://github.com/doochman/total-recall/blob/main/docs/TEAMS.md).

</td></tr></table>

## Measured, not guessed

Each big design choice followed a measurement on real work, and each study is in the repository:

| Question | What was measured | What we found |
|---|---|---|
| Does a vector memory engine help an agent start a card? | 33 real cards, replayed at the moment they were claimed, with six ways of choosing context | Plain search did as well as anything else (55 to 57% of what was later needed), so the backlog uses plain search. [Study](https://github.com/doochman/total-recall/blob/main/docs/research/CARD-REPLAY-RESULT.md) |
| What can local models do unattended? | 10 tasks × 3 models, judged only by checks | A 7B model made every exact edit and one-file fix, and half the two-file changes. **A tool, not a worker.** [Study](https://github.com/doochman/total-recall/blob/main/docs/research/UNATTENDED-WORK-TESTED.md) |
| Does a full test run fit in a night? | A prototype night, plus each suite's history | Everything fits except one 3.8-hour regression, which now runs a quarter each night. [Study](https://github.com/doochman/total-recall/blob/main/docs/research/NIGHT-SHIFT-PROTOTYPE.md) |
| Can one small server carry a squad? | 50 agents claiming, heartbeating, posting evidence and closing cards against the server image held to half a CPU and 1 GB (`tools/loadtest.py`) | At a working pace p95 is 73 ms, no errors, and no card ever held by two agents; flat out, the one writer takes about 200 writes a second. On a board of 52,000 cards (50,000 done) p95 is 29 ms, after the test found four slow spots, now fixed. [Results](https://github.com/doochman/total-recall/blob/main/docs/ARCHITECTURE.md#data-and-scale) |

## Roadmap

Each step ends at a gate measured from real use, not a date. The whole plan, with the reasoning, is on
[the website](https://doochman.github.io/total-recall/#roadmap) and in [docs/ARCHITECTURE.md](https://github.com/doochman/total-recall/blob/main/docs/ARCHITECTURE.md#roadmap).

| Step | Built | Next |
|---|---|---|
| **1. Release and use it daily** | squads, server mode, a token per person, join in one line, the PyPI package, the image, the Claude Code plugin, the threat model and security scanning | two people using one squad server daily for two weeks (the repository is public and 0.5.0 is on PyPI) |
| **2. Windows** | decisions and a morning brief in Slack, Teams, Discord and ntfy; decisions answered from Trello; the installable board; the pilot report; signed webhooks | a stakeholder deciding from Trello for a week; Slack buttons; Web Push |
| **3. Hardening** | links that expire; backups, a create-only bucket copy and a monthly restore drill; the load test; a disk warning; `server-check`; export | an outside squad joining in under ten minutes; an hour-long run on a real VM; an incremental trust ladder |
| **4. Organisation** | company sign-in through a proxy | verifying the proxy's signed token; Postgres and two instances; an outside security review, when a written limit is crossed |

## Questions people ask first

<details><summary><b>Do I need Claude? Can I use local models?</b></summary>

Any agent that can make HTTP calls, speak MCP or run a shell command can work the backlog. Claude Code fits best, because
the work MCP, `scripts/tr start` and the unattended loop are built around it. Small local models (through Ollama) are good
for exact, small edits that a check can judge, and the backlog routes only those cards to them.
</details>

<details><summary><b>Does it replace GitHub, Jira or Linear?</b></summary>

It works beside GitHub: pull requests, CI and reviews stay there and report back to the card. It replaces the tracker for
work that agents do. A card here is a contract an agent can be held to, with an Accept line, a check, a lease and evidence,
and most tracker tickets aren't written that way.
</details>

<details><summary><b>What does it cost?</b></summary>

Total Recall is free and open source (Apache 2.0) and runs on one machine. You pay for the agents you use, such as your Claude plan or API, and
nothing for local models. The night shift's test runs spend no tokens, and the morning brief is capped at $3.
</details>

<details><summary><b>How mature is it?</b></summary>

It is young: 0.5 is the first public release, and it is in daily use by its author on several real projects, as a squad
server. Its 1,205 tests run in CI on Python 3.10 to 3.13 (the image runs 3.15), with CodeQL and OpenSSF Scorecard on every
change; the browser tests (`tests/e2e`) run locally with Playwright. It has been load-tested at 50 agents and 52,000 cards.
Expect rough edges, and please report them.
</details>

<details><summary><b>Why is it called Total Recall?</b></summary>

It began as a memory layer for agents: one SQLite file with hybrid search and an MCP server. That library is still here and
still tested (`from total_recall import MemoryStore`), but the measurement above showed the backlog doesn't need it, so it
is optional. The name stayed, because the record of every decision and hand-back is the memory that matters.
</details>

## Learn more

| Page | What it covers |
|---|---|
| [The guide](https://github.com/doochman/total-recall/blob/main/docs/GUIDE.md) | The inbox in depth, roles, the trust ladder, settings, the architecture, and running and sharing it |
| [The agent contract](https://github.com/doochman/total-recall/blob/main/docs/HARNESS.md) | How an agent claims a card, what it reads first, and how it hands work back |
| [The work MCP](https://github.com/doochman/total-recall/blob/main/docs/WORK-MCP.md) | The nine tools any agent host can use, locally or over HTTP |
| [The night shift](https://github.com/doochman/total-recall/blob/main/docs/NIGHT-SHIFT.md) | Test runs at night with no AI, and the morning brief |
| [Leaving the desk](https://github.com/doochman/total-recall/blob/main/docs/LEAVE-THE-DESK.md) | Running agents unattended, and deciding from your phone |
| [Sharing the board](https://github.com/doochman/total-recall/blob/main/docs/SHARING-THE-BOARD.md) | Inviting people, roles, and reaching the board over a private network |
| [Running it for a team](https://github.com/doochman/total-recall/blob/main/docs/TEAMS.md) | The host's checklist: server, backups, the check, invitations, Slack and Trello, the pilot report |
| [Joining a squad](https://github.com/doochman/total-recall/blob/main/docs/JOINING.md) | From your personal link to the backlog on your own clones, in one command |
| [Hosting on a server](https://github.com/doochman/total-recall/blob/main/docs/HOSTING.md) | Server mode, and the board on one free-tier Google Cloud VM behind Tailscale |
| [Notifications](https://github.com/doochman/total-recall/blob/main/docs/NOTIFY.md) · [Trello](https://github.com/doochman/total-recall/blob/main/docs/TRELLO.md) · [Webhooks](https://github.com/doochman/total-recall/blob/main/docs/WEBHOOKS.md) | Decisions in your chat or Trello, and every change to your own tools |
| [The architecture](https://github.com/doochman/total-recall/blob/main/docs/ARCHITECTURE.md) · [The threat model](https://github.com/doochman/total-recall/blob/main/docs/SECURITY-MODEL.md) | The target state, its limits and roadmap, and what is defended and what is not |
| [AGENTS.md](https://github.com/doochman/total-recall/blob/main/AGENTS.md) | For agents and contributors working on Total Recall itself |

## Contributing

Contributions are welcome. [CONTRIBUTING.md](https://github.com/doochman/total-recall/blob/main/CONTRIBUTING.md) covers setup and conventions; sign off each
commit with `git commit -s` ([DCO](https://github.com/doochman/total-recall/blob/main/DCO.md)). Please report security issues privately, as described in [SECURITY.md](https://github.com/doochman/total-recall/blob/main/SECURITY.md).

```bash
pip install -e ".[dev,hive]"
pytest tests/ && ruff check src/ tests/ tools/ benchmarks/     # what CI runs
```

Questions and ideas are welcome in [Discussions](https://github.com/doochman/total-recall/discussions), and bugs in
[Issues](https://github.com/doochman/total-recall/issues).

## License

[Apache 2.0](https://github.com/doochman/total-recall/blob/main/LICENSE) (releases up to 0.5.0 were MIT). Total Recall sends no data anywhere ([docs/telemetry.md](https://github.com/doochman/total-recall/blob/main/docs/telemetry.md)).

<p align="center"><sub>Built by someone who kept running out of attention before the agents ran out of work.</sub></p>
