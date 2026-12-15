<p align="center">
  <img src="docs/img/logo.png" width="300" alt="Total Recall">
</p>

<h3 align="center">You decide. Agents do the work. The record proves it.</h3>

<p align="center">
  Total Recall is the control tower for a small team that builds software with coding agents.<br>
  It turns a day of agent work into a few minutes of decisions.
</p>

<p align="center">
  <a href="https://github.com/doochman/total-recall/actions/workflows/ci.yml"><img src="https://github.com/doochman/total-recall/actions/workflows/ci.yml/badge.svg" alt="CI: tests on Python 3.10 to 3.13"></a>
  <img src="https://img.shields.io/badge/runs_on-your_machine-a78bfa" alt="local-first">
  <img src="https://img.shields.io/badge/storage-one_SQLite_file-5a5aff" alt="one SQLite file">
  <img src="https://img.shields.io/badge/night_shift-zero_tokens-16213a" alt="night shift">
  <img src="https://img.shields.io/badge/license-MIT-5a5aff" alt="MIT">
</p>

<p align="center">
  <img src="docs/img/inbox.png" width="840" alt="The inbox: nine things need you, three decisions and three to review. The top decision, free tier limits for launch, frees three cards; its three options are a plain list with the recommended one already picked, and one Decide button. On the right, the agents at work and the agent on the loop.">
  <br><sub>Decisions first, their options as a plain list, the recommended one already picked. One click, and the cards it was blocking go back to the agents.</sub>
</p>

## Try it in a minute

```bash
git clone https://github.com/doochman/total-recall && cd total-recall
pip install ".[hive]"            # Python 3.10 or newer; a virtual environment is a good idea
total-recall demo                # then open http://localhost:7331/board
```

The demo backlog belongs to an invented two-product startup, so everything in it is made up and none of your files are
touched. Three things to try:

1. **Answer a decision.** The recommended option is already picked: press **Decide**. The count drops and the cards it
   was blocking go back to the agents.
2. **Press `b`** for the whole backlog as a board, **`p`** to switch board, and **`?`** for every key.
3. **Press your name** (top right) for Settings: invite a teammate to one board, or choose your own AI model.
4. **Open a decision card** and tick the *UX* lens: that asks for a second opinion. One is already there to read.

When you are done, `Ctrl-C` stops it. `total-recall demo --fresh` starts the demo over.

---

## Why this exists

Coding agents can now work all day and all night. What runs out is **you**: your attention, your decisions, and your
confidence that "done" really is done. Most tools give agents more to do. Total Recall makes your few minutes go
furthest:

- **Everything that needs you is in one inbox,** ranked by how much work each answer frees. The rest never interrupts you.
- **A decision arrives as options with a recommendation,** so most take two taps and a few seconds.
- **Nothing is "done" on an agent's word.** A card closes when its check passes. Pull requests report their CI back to
  the card. Every night, the whole estate is re-tested with no AI in the loop.
- **Agents earn autonomy from their record,** one kind of work at a time, and **you merge, always.**

All of it runs on your own machine: one SQLite file, nothing uploaded.

**Read on:** [How it works](#how-it-works) · [The ideas in two minutes](#the-ideas-in-two-minutes) · [Your first real backlog](#your-first-real-backlog) · [The person on the loop](#the-person-on-the-loop) · [How people and agents collaborate](#how-people-and-agents-collaborate) · [Architecture](#architecture) · [For agents](#for-agents) · [Questions](#questions-people-ask-first) · [Roadmap](#roadmap)

---

## How it works

Work goes round one loop. Every arrow writes to the Hive, so "who did what, and why" is never a guess.

```mermaid
flowchart LR
    I["<b>Intake</b><br/>a sentence, the phone,<br/>a red night, a routine"] --> B["<b>Backlog</b><br/>card = contract:<br/>Accept line + check"]
    B -->|"lease + context pack"| A["<b>Agents</b><br/>Claude, loopd, local models,<br/>cloud agents"]
    A -->|"branch, PR, evidence"| P["<b>Proof</b><br/>card check, CI,<br/>the night shift"]
    P -->|"only what needs a person"| Y(["<b>You: the inbox</b><br/>decide · review · unblock"])
    Y -->|"answers unblock cards"| B
    Y -->|"decisions become precedent"| M["<b>Memory</b><br/>decisions, hand-ins,<br/>AGENTS.md, skills"]
    M -->|"read at the start"| A
    style Y fill:#ffe600,stroke:#111,color:#111
```

The only place a person is *required* is the yellow box. Everything else runs, proves itself, or comes back to you as a
single item with a recommendation.

---

## The ideas in two minutes

| Word | What it means |
|---|---|
| **Card** | One piece of work. It says what is wrong, what to do, and its **Accept line**: how anyone can tell it is done. It may name a **check**, a command that passes only when it is done |
| **Decision** | A card only a person answers. It comes with options and a recommendation, and agents never take it. Answering it frees whatever was waiting on it |
| **Inbox** | Everything that needs a person: decisions, work to review, questions, cards an agent gave back. It is ranked by how many cards each answer frees |
| **Claim and lease** | An agent takes the next card its model is strong enough for, and holds it on a lease. If it goes quiet, the card comes back to you as *stalled* |
| **Evidence** | What an agent posts on the card: what changed, the commit, the check's output, and what is not proven |
| **Ledger** | The record of every claim, give-back, decision and merge, one row each. Nothing in it is rewritten |
| **Trust level** | How much freedom a kind of work has earned from that record. Every kind starts at a branch and a pull request, and a person merges at every level |
| **Night shift** | At 01:30, every repository's full tests run with no AI involved. At 04:00 a capped agent reads the results and writes your morning brief |
| **Hive and board** | The Hive is the API that holds all of this, on port 8000. The board is where you work, on port 7331 |

---

## Your first real backlog

```bash
total-recall hive start --db ~/team.db &          # the Hive: your backlog, its API on :8000
total-recall explore --db ~/team.db               # the board on :7331
```

1. **Add a card.** Type a sentence in *Add a card* at the top of the board ("The export button is missing on the project
   page"). A local model drafts the card, with what, do, an Accept line and a size, for you to check and save. With no
   local model, a plain template is used.
2. **Let an agent work it.** Either from a shell, `scripts/tr start <card>` makes the card its own branch and worktree,
   claims it, and opens Claude Code there with everything it should read first. Or register the six-tool MCP server once:
   `claude mcp add total-recall-work -- total-recall mcp --work`. Then any session can claim, post evidence and hand back.
3. **Answer what comes back.** Questions and decisions land in your inbox. Answer them there; the freed work goes back to the
   agents.
4. **Merge.** When the agent's pull request is green, it appears in the inbox and the merge queue. You merge; the card closes
   by itself (`tools/pr_sync.py` keeps pull requests and cards in step).
5. **Keep going while you sleep (optional).** `scripts/leave-desk install-nightshift` sets up the night shift, and
   `scripts/leave-desk install` sets up the loop service that runs agents unattended within daily limits. Both are
   described in [docs/NIGHT-SHIFT.md](docs/NIGHT-SHIFT.md) and [docs/LEAVE-THE-DESK.md](docs/LEAVE-THE-DESK.md).

---

## The person on the loop

<table><tr>
<td width="34%" valign="top"><img src="docs/img/inbox-phone.png" alt="The inbox on a phone, dark: the count and minutes, then a decision with its options as large buttons"></td>
<td valign="top">

**What reaches you.** You see six kinds of item, and nothing else:

| In the inbox | Because |
|---|---|
| **Decide** | A fork only a person should take. It comes with options and a recommendation |
| **Review** | Work is finished, or a pull request is green: merge it or send it back |
| **Fix** | A pull request is red or has a conflict |
| **Answer / Unblock** | An agent asked a question, or gave a card back with its reason |
| **Stalled** | An agent stopped renewing its lease |
| **Do** | A step only a person can do, such as a password or a signature |

Items are ranked by **how many open cards your answer frees**, counted through chains of blockers and across projects.
After that come kind, priority and age. The headline says how many things need you and about how long they will take.

**Decide in one click.** Each decision shows its question and up to five options as a plain list, with the recommended
one already picked. Press **Decide**, or pick another first. *Something else* opens a box for your own answer. Pull
requests to review come next; everything else waits, folded, under *Also waiting on you*.

**From anywhere.** The phone opens on the inbox. The tab shows the count and, if you allow it, sends one notification
per new decision. Claude remote control opens a session on your computer from the Claude app.

</td></tr></table>

**A day on the loop**

| When | Who | What happens |
|---|---|---|
| 01:30 | Night shift (no model) | Each repository's full regression runs at its real `main`. A red result is rerun once. The results land in `summary.json`, and a card is filed for each new red |
| 04:00 | Early riser (Claude, capped) | Reads the night, names suspect commits, re-ranks what a red blocks, and writes the morning brief |
| 07:00 | **You, 5 minutes** | The inbox: answer the decisions at the top, and each answer frees named cards |
| 07:05 | **You, 5 minutes** | The merge queue: green PRs in stack order. Merge with a merge commit, and their cards close themselves |
| day | Agents | They claim the next card their model may take, work on `tr/<card>` branches, post evidence and open PRs |
| any time | Grooming agent | Refines cards with no Accept line, re-ranks cards whose blockers closed, and gives second opinions through lenses |
| evening | **You, 2 minutes** | *The last 14 days* panel: how long decisions waited for you, what landed, what each agent finished and gave back |

<p align="center"><img src="docs/img/drawer-lenses.png" width="620" alt="A decision card: second opinions through lenses, UX and Cost asked for; a UX opinion from the grooming agent says what it sees, the risk and what it would do"></p>

**Second opinions through lenses.** On any card, ask for a second look through a lens: *fork* (is there a cheaper or
reversible path?), *UX*, *security*, *data* or *cost*. The grooming agent answers on the card in three parts: what it sees,
the risk or the better path, and what it would do. You still decide.

**A backlog you can read.** Cards untouched for 30 days move to a *later shelf*. They leave the board, the inbox and agent
claims, but nothing is deleted and one click brings a card back. Decisions, person steps and this sprint's cards are never
shelved.

---

## How people and agents collaborate

Everyone works the same cards through the same contract. What differs is what each role may do.

| Role | Who | Claims work | Writes evidence | Decides | Merges | Spends tokens |
|---|---|:-:|:-:|:-:|:-:|:-:|
| **Host (admin)** | You, at the desk; anyone you make admin in **Settings › Team & access** | – | ✓ | **✓** | **✓** | prompts |
| **Maintainer** | Someone you trust with the cards of their projects | – | ✓ | ✓ | – | – |
| **Guest** | A colleague you invite with a link | – | comments | suggests only | – | – |
| **Viewer** | Someone who only reads their projects | – | – | – | – | – |
| **Agent at the desk** | Claude Code in `tr start <card>` | ✓ | ✓ | – | – | ✓ |
| **Agent away** | `loopd` running `claude -p` on `tr/` branches | ✓ | ✓ | – | – | ✓, under daily and per-run caps |
| **Agent on the loop** | `tr-groom`: refine, re-rank, lens opinions | – | ✓ | – | – | ✓, timed |
| **Local model** | `backlog_runner.py`: exact edits, one-file fixes | ✓, `local` cards only | ✓ | – | – | – |
| **Night shift** | `nightshift.py` on a timer | – | ✓, cards for new reds | – | – | **none** |
| **Early riser** | Claude, at 04:00 | – | ✓, the brief | – | – | ✓, capped at $3 |
| **Cloud agent** | e.g. GitHub Copilot, through its PR | via an issue | via `pr_sync` | – | – | its own plan |

How work passes between them:

```mermaid
sequenceDiagram
    autonumber
    actor You
    participant Hive as Hive (backlog + record)
    participant Agent as Agent (desk, loopd or cloud)
    participant GH as GitHub
    participant Night as Night shift
    You->>Hive: a sentence becomes a card (Accept line, tier)
    Agent->>Hive: next: claim on a lease
    Hive-->>Agent: the context pack: card, decisions, blockers' hand-ins
    Agent->>GH: branch tr/card-id, pull request
    GH-->>Hive: pr_sync: checks, review, merge, as card events
    Agent->>Hive: evidence, or a hand-back with the question
    Hive-->>You: inbox: Review / Unblock / Decide, ranked by what it frees
    You->>Hive: decide (two taps) or merge
    Hive-->>Agent: the cards your answer freed become workable
    Night->>Hive: 01:30 every regression, cards for new reds
    Hive-->>You: 07:00 the morning brief
```

**The contract on a card.** *What* is wrong, *Do*, and an **Accept** line that a check or a person can verify. A `model_tier`
(`local`, `capable` or `frontier`) says what strength of model may take the card. `blocked_by` sets the order of work. A
*lease* stops two agents from taking one card. The timeline holds evidence, questions, decisions, hand-ins, opinions and
the Hive's own events.

**Rules that hold everywhere.**
- Agents never take a decision or a person step, never answer a decision, and never merge, deploy, spend money or message
  outsiders.
- A command written on a card (`accept_cmd`) runs only after a person at this machine has read it and typed *yes*
  (`tr trust`). One changed character asks again, and an agent cannot grant it.
- Done is proven. A local model's work counts only when the check passes. A night-shift card closes only on a green night.
- Every grooming change and every re-rank says why, on the card.

**Autonomy is earned, from the record.** Every state change is one row in the ledger: who claimed, who gave back, what was
reopened. The **trust ladder** reads it per kind of work (project, work kind, model tier):

| Level | What an agent may do | How a kind gets there |
|---|---|---|
| 0 · propose | Draft; a person reads every step | Two escapes, or three failures in the last five |
| 1 · branch + PR | Work on a branch and open a pull request | Where every kind starts |
| 2 · done on a passing check | The card closes when its check passes | Docs, tests and generated work, after three first-try passes in a row |
| 3 · on a schedule | A routine may make and run the work | Six more first-try passes at level 2 |

An *escape*, meaning a card reopened after it was done, drops a kind one level at once. **A person merges at every level.**
Each open card shows its level, and `tr ladder` shows the evidence.

**Decisions become memory.** Your answered decisions are compiled into each repository's `AGENTS.md` (`tr compile-memory
<project>`). Agents read that file before they start, so a choice you made last week steers the work this week, and
`--check` flags drift. Lines starting `Lesson:` in hand-in notes join them.

---

## A board for your team

<p align="center"><img src="docs/img/settings-team.png" width="840" alt="Settings, Team and access: a grid with a row per person and a column per board. Maya Chen is a maintainer of web-app, Priya Raman a viewer of api and web-app, Sam Okafor a guest of api. Below it, Invite someone: a name, a role, the boards they can open."></p>

Everything a person changes about the board lives behind one button: **your name, top right** (on a phone, *Settings* in
the tab bar or the menu). What a role may not use is not shown, and the server refuses it anyway.

| Settings | Who sees it | What it is for |
|---|---|---|
| **You** | everyone | your role and the boards you see, text size, theme, notifications, sign out |
| **Team & access** | admins | *Who can open which board*: tick a box or change a role and it is saved. *Invite someone* makes a personal link, shown once |
| **AI model** | maintainers and admins | the model that drafts and grooms your cards: the board's own, or your own key for Claude, OpenAI or OpenRouter, with a *Test* button |
| **Epics** | admins | the board's epics: a short code and what each delivers. The board filters by them and shows their progress |
| **Board links** | admins | each board's own places: its architecture page, the running target UI/UX, docs, README, repository and deployed environments. They show under the board's name, in every card and at the top of every agent's context pack |
| **Loop** | admins | what runs now and today's minutes; one run, pause, and *Keep working* (until you stop it, within the daily minutes) |
| **Backups** | admins | the copies kept (the newest five plus a weekly one), the next nightly run, *Back up now* |
| **Links** | everyone | the plan, the host's other tools, the memory explorer and the loop page |

**Each board's links.** A board is one product, and the people and agents working it keep needing the same few places: how
it is built, what it should become, where it runs. **Settings › Board links** gives each board up to 24 of them, each with a
kind (architecture, target UI/UX, docs, README, environment, repository, backlog view or other). They are data on the board, not
part of Total Recall, so a board can point at a design site, a wiki or a deployed app anywhere. Everyone who sees the board
sees them under its name and in every card; agents get them at the top of the context pack, from `tr links <project>` and
from `GET /api/projects/<project>/links`. A link to `/board?project=<name>` opens the board on that project.

The four roles:

| | Viewer | Guest | Maintainer | Admin |
|---|:-:|:-:|:-:|:-:|
| Read the cards of their boards | ✓ | ✓ | ✓ | every board |
| Comment, attach files | | ✓ | ✓ | ✓ |
| Answer a decision | | a suggestion | ✓ | ✓ |
| Add, edit and move cards; ask a model to draft or groom | | | ✓ | ✓ |
| Delete cards, invite people, run the loop and prompts, back up | | | | ✓ |

**Navigating.** The header has one row: *Inbox* or *Board*, the **board switcher** (each board with its open cards and
what waits on you there; `p` opens it), search, a box to add a card in one sentence, and your name. In the Board view a
second row filters by sprint, by the model a card needs, and by epic. On a phone the same things are one list in the menu.

<p align="center"><img src="docs/img/settings-ai.png" width="720" alt="Settings, AI model: four choices (the board's model, Claude, OpenAI, OpenRouter); Claude is chosen, with a model list and a field for your API key, a link to make one, and a note that the key stays in this browser."></p>

**Your own AI key.** The board asks a model for three things: a card drafted from a sentence, a suggested Accept line,
and a split into smaller cards. By default that is the board's own model (`TOTAL_RECALL_LLM_*`, for example a local
Ollama); with none, you get a plain template. In **Settings › AI model** anyone who may edit cards can use their own key
instead:

- **Claude** (Anthropic): `claude-opus-5-5` by default, or `claude-sonnet-5-5` or `claude-haiku-5-5`.
- **OpenAI**, or **OpenRouter** for many models with one key: name the model as the provider lists it.
- The key stays in your browser (remembered on this device, or only for this tab). It is sent only with the requests that
  ask a model, used for that one request, and never stored or logged by the server. The server sends it only to the
  provider's fixed address. **Save and test** proves the key and the model in one click, and a failing model says why.

---

## Architecture

```mermaid
flowchart TB
    subgraph you["You"]
        phone["Phone · board · tab badge"]
    end
    subgraph machine["Your machine"]
        direction TB
        explorer["<b>Explorer</b> :7331<br/>board · inbox · /vision · /proposals"]
        hive[("<b>Hive</b> :8000<br/>REST + MCP<br/>one SQLite file")]
        loopd["<b>loopd</b> :7340<br/>unattended runs · phone prompts<br/>daily + per-run caps"]
        runner["<b>backlog_runner</b><br/>local models (Ollama)"]
        night["<b>nightshift.py</b><br/>systemd timer 01:30"]
        riser["<b>early riser</b><br/>timer 04:00"]
        tr["<b>tr</b> CLI · skills<br/>tr-harness · tr-groom"]
        prs["<b>pr_sync</b><br/>your gh"]
        repos[["git worktrees<br/>~/tr-work/&lt;project&gt;/&lt;card&gt;"]]
    end
    gh["GitHub<br/>PRs · CI · Copilot agent"]
    phone -->|"tailscale serve"| explorer
    explorer --> hive
    tr --> hive
    loopd --> hive
    runner --> hive
    night -->|"summary.json, cards"| hive
    riser --> hive
    prs <--> gh
    prs --> hive
    loopd --> repos
    tr --> repos
    runner --> repos
    night --> repos
    repos <--> gh
```

| Part | What it is | Where |
|---|---|---|
| **Hive** | The backlog and its record: cards, comments, attachments, decisions, leases, timers. REST and MCP, one SQLite file, one writer thread | `src/total_recall/hive_server.py`, `task_*.py` |
| **Explorer** | The board, the inbox, Settings, the vision page and decision proposals. Every call is checked against the caller's role and boards | `tools/memory_explorer.py`, `tools/board.html` |
| **People and access** | Roles, personal links (only a hash is kept), the boards each person sees, the rule each route needs | `people.py` |
| **Board settings** | The board's epics, kept with the cards | `board_settings.py` |
| **Models** | One way to ask Ollama, an OpenAI-compatible server or Claude; a person's own key for Claude, OpenAI or OpenRouter | `llm.py` |
| **Signed prompts** | The board signs a prompt card; the loop service runs only signed ones | `prompt_sign.py` |
| **The person-on-the-loop logic** | Inbox ranking, the later shelf, the grooming queue, lens opinions, the context pack, pull requests, insights | `task_inbox.py`, `task_context.py`, `task_prs.py`, `task_insights.py` |
| **loopd** | Runs `claude -p` unattended in worktrees, pushes only `tr/` branches, takes prompts from the phone, and stops at its caps | `tools/loopd.py`, `docs/LEAVE-THE-DESK.md` |
| **Runner** | Small local models on `local` cards, judged only by the card's trusted check | `tools/backlog_runner.py` |
| **Night shift and early riser** | Every regression at each repository's real `main`, with no model. Then a capped agent reads the night | `tools/nightshift.py`, `docs/NIGHT-SHIFT.md` |
| **pr_sync** | Links pull requests to cards and writes their state changes as card events. The merge queue is a view of them | `tools/pr_sync.py` |
| **Ledger and trust ladder** | Every state change as one append-only row, written with the change; the level each kind of work has earned | `task_events.py`, `task_trust.py` |
| **Work MCP** | Six tools for any agent host (inbox, claim, context, evidence, release, done), with no decide tool by design | `work_mcp.py`, `docs/WORK-MCP.md` |
| **Compiled memory** | Answered decisions and lessons, written into each repo's AGENTS.md | `compiled_memory.py` |
| **dispatch** | Hands a card to a cloud agent (Claude via GitHub Actions, or Copilot) through an issue; its PR comes back to the card | `tools/dispatch.py` |
| **tr and skills** | The same contract from a shell. `tr-harness` is the work loop, `tr-groom` is the agent on the loop | `scripts/tr`, `skills/` |

The vision, the evidence behind it and the roadmap are on the page `/vision` of a running board
([`tools/vision.html`](tools/vision.html)). The agent contract is [docs/HARNESS.md](docs/HARNESS.md).

---

## For agents

The contract is plain HTTP, so a frontier model, a small local model and a person with `curl` all follow the same rules.
`scripts/tr` is the same contract as a command line:

```bash
tr start <card>                            # its own worktree and branch from the real main, claimed, Claude opened with the context pack
tr context <card>                          # what to read first: the board's links, the card, its decisions, its blockers' hand-ins, related work
tr links total-recall                      # the board's architecture, target UI/UX, docs, README, repository and environments
tr next total-recall --tier capable        # claim the next card this model may take: never blocked, never a decision
tr note <card> --kind evidence "what changed, the commit, the test output"
tr done <card> "evidence"                  # or: tr release <card> "the question or the blocker"
tr link <card> https://github.com/o/r/pull/12   # pr_sync keeps its state; tr prs prints the merge queue
tr inbox · tr groom · tr opinion <card> ux "…" · tr shelf · tr trust <card> · tr ladder · tr events <card> · tr compile-memory <project>
tr timer my-loop 50 · tr report my-loop    # work for 50 minutes on the Hive's clock; read what the loop did
```

Or as an MCP server for Claude Code and other hosts: `claude mcp add total-recall-work -- total-recall mcp --work`.
It has six tools, and no decide tool, because agents never answer decisions ([docs/WORK-MCP.md](docs/WORK-MCP.md)).

| What | How |
|---|---|
| The card schema | `GET /api/schema`, `GET /api/lint`. A priority sits in its sprint's band (S1 1–99, S2 100–199, later 200 and up) |
| Claiming | `POST /api/tasks/next?project=&agent=&tier=`: a lease; `heartbeat` extends it; `release` gives the card back with a reason |
| Before starting | `GET /api/tasks/{id}/context?budget=16000`: the card fenced as information, decisions, blockers' hand-ins, related cards, and what did not fit |
| What needs a person | `GET /api/inbox`: ranked items, agents at work, closed today, minutes |
| Grooming | `GET /api/groom`; opinions are comments of kind `opinion` whose first line is `Lens: <name>` |
| Pull requests | `metadata.prs`; `GET /api/prs` is the merge queue in stack order |
| Decisions | `POST /api/tasks/{id}/decide {choice, text}` |
| Flow | `GET /api/insights?project=&days=14` |
| Ids | Every `/api/tasks/{id}` route takes the 8 characters people read |

---

## Run it

```bash
total-recall hive start --db ./team.db     # the Hive (API), on :8000
total-recall explore --db ./team.db        # the Explorer, on :7331: /board, /vision
python tools/pr_sync.py --every 300        # pull request state onto cards (uses your gh); or scripts/leave-desk install-prsync
scripts/leave-desk install                 # the loop service; scripts/leave-desk doctor says what is missing
```

With Docker, one image (`docker/Dockerfile`) serves both the Hive and the Explorer. `scripts/tr-backup` writes a dated
backup every night, checks it, and keeps the newest five plus weekly copies, so one is always about a week old (the board's
**Settings › Backups** shows them and backs up on demand). The night shift is installed with `scripts/leave-desk install-nightshift`
([docs/NIGHT-SHIFT.md](docs/NIGHT-SHIFT.md)).

| Who can reach what | |
|---|---|
| The Explorer | This machine only. `EXPLORER_TOKEN` adds a token |
| The Hive | `HIVE_SECRET` makes every route need a token, and MCP writes need a write token. Keep it off shared networks |
| Other people | Each with a role and their projects, from **Settings › Team & access** on the board; over a private network |

**Sharing the board.** You are the host. Open **Settings › Team & access** on the board, invite someone with a role (viewer, guest,
maintainer or admin) and the projects they see, and send them the personal link it makes. Until you add someone, the board
is yours alone. They reach it over a private network, for example:

```bash
tailscale serve --bg --https=8443 http://127.0.0.1:7331          # the board, to your private network only
```

What a role may not do answers 403 from the server, not only a hidden button. Full steps are in
[docs/SHARING-THE-BOARD.md](docs/SHARING-THE-BOARD.md).

---

## Measured, not guessed

Each big choice was made after a measurement on real data, and each study is in the repository:

| Question | What was measured | Result |
|---|---|---|
| Does a vector memory engine help agents start a card? | 33 real cards replayed at their claim time, six context strategies | "The project's newest cards" found 55% of what was later needed; the best search 57%; the old selector 11 points worse. **Plain search, no engine.** [CARD-REPLAY-RESULT](docs/research/CARD-REPLAY-RESULT.md) |
| What can local models do unattended? | 10 tasks × 3 models, judged only by checks | 7B: every exact edit and one-file fix, half the two-file changes, no unguided renames. **A tool, not a worker.** [UNATTENDED-WORK-TESTED](docs/research/UNATTENDED-WORK-TESTED.md) |
| Does a full regression fit in a night? | A prototype run, plus each suite's history | Everything fits except the full tower regress (about 3.8 h), which **runs in rotation**. [NIGHT-SHIFT-PROTOTYPE](docs/research/NIGHT-SHIFT-PROTOTYPE.md) |
| How long do decisions wait on the person? | The timeline, over the last 14 days | A median of about an hour. *The last 14 days* panel keeps it visible |

---

## Questions people ask first

<details><summary><b>Does my code or data leave my machine?</b></summary>

No. The backlog is one SQLite file, and nothing is uploaded or reported ([docs/telemetry.md](docs/telemetry.md)). Network
calls go only where you point them: your local model, GitHub through your own `gh`, Claude through your own `claude`, and
any notification channel you configure.
</details>

<details><summary><b>Will an agent ever merge, deploy or spend money?</b></summary>

No. Agents work on branches and open pull requests; a person merges, at every trust level. Agents never answer decisions.
A command written on a card runs only after a person at this machine has read it and typed *yes*.
</details>

<details><summary><b>Do I need Claude? Can I use local models?</b></summary>

Any agent that can make HTTP calls, speak MCP, or run the `tr` command can work the backlog. Claude Code fits best: `tr
start`, the work MCP and the unattended loop are built around it. Small local models (Ollama) handle exact, small edits
with a check. We measured this: a 7B model made every exact edit and every one-file bug fix, and half the two-file changes
([the study](docs/research/UNATTENDED-WORK-TESTED.md)).
</details>

<details><summary><b>Does it replace GitHub, Jira or Linear?</b></summary>

It works beside GitHub: pull requests, CI and reviews stay there and report back to the card. It replaces the tracker for
work agents do. A card here is a contract an agent can be held to, with an Accept line, a check, a lease and evidence. Most
tracker tickets aren't written that way.
</details>

<details><summary><b>What does it cost to run?</b></summary>

Total Recall itself is free (MIT) and runs on one machine. You pay for the agents you use: your Claude plan or API, and
nothing for local models. The night shift spends no tokens. Its early riser is capped at 20 minutes and $3 a morning.
</details>

<details><summary><b>Is it for a team?</b></summary>

Yes, for a small one. The host invites people in **Settings › Team & access** with a role (viewer, guest, maintainer or
admin) and ticks the boards each may open. The server checks every call; a guest's answer to a decision is a suggestion.
See [A board for your team](#a-board-for-your-team).
</details>

<details><summary><b>Can each person use their own AI key: Claude, OpenAI, or something else?</b></summary>

Yes, for the things the board asks a model to do: draft a card from one sentence, suggest an Accept line, split a card.
In **Settings › AI model** each person picks the board's own model (set up by the host, often a local one) or their own
key for Claude, OpenAI or OpenRouter. The key stays in their browser and goes only with the requests that need it; the
server never stores or logs it, and it can only reach those three providers.

Agents are different: each agent brings its own AI. Claude Code, Codex or Copilot connected through `tr` or the work MCP
use their owner's account. The loop and prompts on the host's computer use the host's Claude, and only admins start them.
</details>

---

## The memory library (optional)

Total Recall began as a memory layer for agents: one SQLite file with hybrid search (embeddings plus SQLite FTS5 BM25),
tiers, and an MCP server. It is still here and still tested (`from total_recall import MemoryStore`). The card-replay
benchmark above found nothing in it that beats plain search for this job, so the tower does not use it, and the engine
moves behind an optional extra.

---

## Roadmap

The roadmap, with a gate for each step, is on `/vision`. Next:

1. **The night shift's first seven nights.** The gate is seven briefs by 07:00, zero tokens before 04:00, and no night lost
   to the disk.
2. **The cloud-agent trial.** About ten well-formed cards from a real backlog go to Claude in GitHub Actions through
   `tools/dispatch.py --to claude` and come back through `pr_sync`, while cost and first-CI pass rate are measured.
3. **Autonomy that acts.** The trust ladder exists. Next, level 2 closes a docs or tests card on its passing check without a
   review step, and the night shift samples one closed card per level each night.
4. **A second person.** Owners with their own inbox, and identity verified by Tailscale.

---

## Tests

```bash
scripts/test.sh                 # the board, the Hive and the runner, inside the Hive image (no Python setup)
pytest tests/ && ruff check src/ tests/     # what CI runs, on Python 3.10 to 3.13
```

---

## Community & support

- **[GitHub Discussions](https://github.com/doochman/total-recall/discussions)** — questions, ideas, use cases
- **[GitHub Issues](https://github.com/doochman/total-recall/issues)** — bugs and feature requests (please use the templates)
- **[SECURITY.md](SECURITY.md)** — responsible disclosure for security issues (GitHub private reporting)

---

## Contributing

Outside contributions are welcome. Please read **[CONTRIBUTING.md](CONTRIBUTING.md)** first — it covers setup, PR expectations, coding conventions, and the CLA (one-click on your first PR).

The one architectural rule: the public API is defined by the five Protocols in [`src/total_recall/interfaces/`](src/total_recall/interfaces/). If you're adding a new embedder, index, or scoring strategy, implement the interface — do not modify `MemoryStore`.

```bash
git clone https://github.com/doochman/total-recall && cd total-recall
pip install -e ".[dev,all]"
pytest                                 # every test, about 30 seconds
ruff check . && mypy src/              # lint + types
```

For contributors going deeper, [AGENTS.md](AGENTS.md) explains the internal architecture.

---

## Telemetry

Total Recall sends **no data anywhere by default**. Opt-in anonymous install & feature-usage counts are available for people who want to help — details, exact schema, and source in [docs/telemetry.md](docs/telemetry.md).

---

## License

MIT. Do what you want with it. If you build something cool on top, tell us — we'll link it here.

<p align="center">
  <sub>Made because our AI agents kept forgetting our architecture. Now they don't.</sub>
</p>
