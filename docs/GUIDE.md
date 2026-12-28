# The Total Recall guide

Everything the [README](../README.md) leaves out: how the inbox ranks what reaches you, how people and agents share the work,
the board's settings and roles, the architecture, the agent contract, and how to run and share it.

**Contents:** [The person on the loop](#the-person-on-the-loop) · [How people and agents collaborate](#how-people-and-agents-collaborate) ·
[A board for your team](#a-board-for-your-team) · [Architecture](#architecture) · [For agents](#for-agents) · [Run it](#run-it) ·
[The memory library](#the-memory-library-optional)

---

## The person on the loop

<table><tr>
<td width="34%" valign="top"><img src="img/inbox-phone.png" alt="The inbox on a phone, dark: the count and minutes, then a decision with its options as large buttons"></td>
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

<p align="center"><img src="img/drawer-lenses.png" width="620" alt="A decision card through a lens: why it matters (a 120 MB import fails; three cards wait on it), the UX opinion the grooming agent left (the size is checked only after a two-minute upload; check it before), and the question the agent asked in the timeline."></p>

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
| **Host (admin)** | You, at the desk; anyone you make admin in **Settings › People** | – | ✓ | **✓** | **✓** | prompts |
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

<p align="center"><img src="img/settings-team.png" width="840" alt="Settings, People: Alex, the admin at this computer, sees every board; Maya Chen is a maintainer of web-app, Priya Raman a viewer of api and web-app, Sam Okafor a guest of api. Below, what each role can do."></p>

Everything a person changes about the board lives behind one button: **your name, top right** (on a phone, *Settings* in
the tab bar or the menu). What a role may not use is not shown, and the server refuses it anyway.

| Settings | Who sees it | What it is for |
|---|---|---|
| **You** | everyone | your role and the boards you see, text size, theme, notifications, sign out |
| **People** | admins | Each person, their role and the boards they see; **Edit** changes them. *Invite someone* makes a personal link, shown once |
| **AI model** | maintainers and admins | the model that drafts and grooms your cards: the board's own, or your own key for Claude, OpenAI or OpenRouter, with a *Test* button |
| **Epics** | admins | the board's epics: a short code and what each delivers. The board filters by them and shows their progress |
| **Board links** | admins, and each board's creator for their own board | each board's own places: its architecture page, the running target UI/UX, docs, README, repository and deployed environments. They show under the board's name, in every card and at the top of every agent's context pack |
| **Loop** | admins | what runs now and today's minutes; one run, pause, and *Keep working* (until you stop it, within the daily minutes) |
| **Backups** | admins | the copies kept (the newest five plus a weekly one), the next nightly run, *Back up now* |
| **Links** | everyone | the plan, the host's other tools, the memory explorer and the loop page |

**Each board's links.** A board is one product, and the people and agents working it keep needing the same few places: how
it is built, what it should become, where it runs. **Settings › Board links** gives each board up to 24 of them, each with a
kind (architecture, target UI/UX, docs, README, environment, repository, backlog view or other). They are data on the board, not
part of Total Recall, so a board can point at a design site, a wiki or a deployed app anywhere. Everyone who sees the board
sees them under its name and in every card; agents get them at the top of the context pack, from `tr links <project>` and
from `GET /api/projects/<project>/links`. A link to `/board?project=<name>` opens the board on that project.

**Boards: create your own.** A board is a backlog for one product or stream of work. Open the board switcher and press
**+ New board**: give it a title, and a short name is made from it (`Mobile app` becomes `mobile-app`; lower-case letters,
digits and hyphens, and it cannot change later, because cards, links and agents use it). Add a line about what it is for if
you like. The new board opens straight away, empty, with *Add your first card*, *Add links* and the command an agent uses to
add cards to it. Its title and description show at the top of the board.

- **Who may create one:** maintainers and admins (on your own desk, you). A maintainer who sees only some boards sees the new
  one too, automatically. Viewers and guests do not get the button, and the server refuses them anyway.
- **Who sees it:** at first, you (and everyone who sees every board). An admin may choose people when creating it. Then
  **share it from the board itself** (below), or an admin ticks it in **Settings › People**.
- **Changing it:** the person who created it, or an admin, can edit its title and description, or **archive** it. There is no
  delete: an archived board leaves the switcher (*Show archived* brings it back) and its cards stay where they are.
- **From a shell or an agent:** `tr boards` lists them with their cards, `tr board new <name> --title "..." --description
  "..."` creates one, `tr board archive <name>` and `tr board unarchive <name>`. Over HTTP: `GET/POST /api/boards`,
  `PATCH /api/boards/<name>`, with the same rules for a person's token.

A board that only exists because its cards name it (any `project`) works as before and is listed with the rest.

**Share a board, from the board.** Every board answers *who can see this, and why*: the people it is shared with, the people
who see every board, owners the server names (`TR_BOARD_OWNERS`) and, on a desk, you the host. Each line says why, and a new
board says *Only you can see this board* until you share it.

- **Who shares it:** its creator (while they are a maintainer or an admin) and admins: they add people who are already on the
  People page, or take them off. It works at once: the person's next click sees the board, or no longer does.
- **What stays with admins:** inviting someone new (a personal link), changing anyone's role, and *every board*. Someone who
  sees every board is changed on the People page, not from one board; the board says so instead of failing silently.
- **One role per person.** A role is the same on every board a person sees (there are no per-board roles: see
  [SECURITY-MODEL](SECURITY-MODEL.md#board-access-from-the-board)). The words for each role come from `GET /roles`, so the board
  and the docs never disagree.
- **An admin given some boards** sees only those, on the board and through their agent. It is a view, not a wall: an admin can
  widen their own list on the People page.
- **An invite must say which boards:** a list, or *every board* (`scope: "all"`). It no longer defaults to every board.
- **From a shell:** `tr board access <name>`, `tr board share <name> <login>...`, `tr board unshare <name> <login>...`.
  Over HTTP: `GET`, `PATCH {add, remove}` or `PUT {people}` on `/boards/<name>/access` (the Hive: `/api/boards/<name>/access`).

The four roles:

| | Viewer | Guest | Maintainer | Admin |
|---|:-:|:-:|:-:|:-:|
| Read the cards of their boards | ✓ | ✓ | ✓ | ✓ (usually every board) |
| Comment, attach files | | ✓ | ✓ | ✓ |
| Answer a decision | | a suggestion | ✓ | ✓ |
| Add, edit and move cards; ask a model to draft or groom | | | ✓ | ✓ |
| Create a board; edit, archive, share and set the links of their own | | | ✓ | ✓ (any board) |
| Delete cards, invite people, run the loop and prompts, back up | | | | ✓ |

**Navigating.** The header has one row: *Inbox*, *Board* or *Roadmap*, the **board switcher** (each board with its open cards and
what waits on you there; `p` opens it), search, a box to add a card in one sentence, and your name. In the Board view a
second row filters by sprint, by the model a card needs, and by epic. On a phone the same things are one list in the menu.

<p align="center"><img src="img/settings-ai.png" width="720" alt="Settings, AI model: four choices (the board's model, Claude, OpenAI, OpenRouter); Claude is chosen, with a model list and a field for your API key, a link to make one, and a note that the key stays in this browser."></p>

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
| **Leaderboard** | A week, a month or a year on the boards you may open, with charts: finished, created, decided and helped, in distinct cards, by hand and by AI apart; imports, bulk edits and automation never lift a rank. An admin switches it off in Settings › Leaderboard | `leaders.py` |
| **loopd** | Runs `claude -p` unattended in worktrees, pushes only `tr/` branches, takes prompts from the phone, and stops at its caps | `tools/loopd.py`, `docs/LEAVE-THE-DESK.md` |
| **Runner** | Small local models on `local` cards, judged only by the card's trusted check | `tools/backlog_runner.py` |
| **Night shift and early riser** | Every regression at each repository's real `main`, with no model. Then a capped agent reads the night | `tools/nightshift.py`, `docs/NIGHT-SHIFT.md` |
| **pr_sync** | Links pull requests to cards and writes their state changes as card events. The merge queue is a view of them | `tools/pr_sync.py` |
| **Ledger and trust ladder** | Every state change as one append-only row, written with the change; the level each kind of work has earned | `task_events.py`, `task_trust.py` |
| **Work MCP** | Seven tools for any agent host (inbox, claim, context, evidence, release, done, attach), with no decide tool by design | `work_mcp.py`, `docs/WORK-MCP.md` |
| **Compiled memory** | Answered decisions and lessons, written into each repo's AGENTS.md | `compiled_memory.py` |
| **dispatch** | Hands a card to a cloud agent (Claude via GitHub Actions, or Copilot) through an issue; its PR comes back to the card | `tools/dispatch.py` |
| **tr and skills** | The same contract from a shell. `tr-harness` is the work loop, `tr-groom` is the agent on the loop | `scripts/tr`, `skills/` |

The vision, the evidence behind it and the roadmap are on the page `/vision` of a running board
([`tools/vision.html`](../tools/vision.html)). The agent contract is [docs/HARNESS.md](HARNESS.md).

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
tr done <card> "evidence"                  # in review until a person accepts it or its PR merges; or: tr release <card> "why"
tr link <card> https://github.com/o/r/pull/12   # pr_sync keeps its state; tr prs prints the merge queue
tr inbox · tr groom · tr opinion <card> ux "…" · tr shelf · tr trust <card> · tr ladder · tr events <card> · tr compile-memory <project>
tr timer my-loop 50 · tr report my-loop    # work for 50 minutes on the Hive's clock; read what the loop did
```

Or as an MCP server for Claude Code and other hosts: `claude mcp add total-recall-work -- total-recall mcp --work`.
It has ten tools, and no decide tool, because agents never answer decisions ([docs/WORK-MCP.md](WORK-MCP.md)).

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
| The week, month or year | `GET /api/leaderboard?period=month&at=2026-12&project=&tz=Europe/Dublin&by=finished`: `period` is `week` (ISO, Monday to Sunday), `month` or `year` in `tz` (UTC when not given), `at` is `2026-W53`, `2026-12` or `2026`; the running week and every board you may open by default. `series` is the period bar by bar and by person, `calendar` the year day by day (`null`: no record, or not yet), `flow` created against finished with the open cards, `ai` which AI delivered, `text` the period in Markdown. From a shell: `tr leaders [project] [--week 2026-W53] [--month [2026-12]] [--year [2026]] [--markdown]` |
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
([docs/NIGHT-SHIFT.md](NIGHT-SHIFT.md)).

| Who can reach what | |
|---|---|
| The Explorer | This machine only. `EXPLORER_TOKEN` adds a token |
| The Hive | `HIVE_SECRET` makes every route need a token, and MCP writes need a write token. Keep it off shared networks |
| Other people | Each with a role and their projects, from **Settings › People** on the board; over a private network |

**Sharing the board.** You are the host. Open **Settings › People** on the board, invite someone with a role (viewer, guest,
maintainer or admin) and the projects they see, and send them the personal link it makes. Until you add someone, the board
is yours alone. They reach it over a private network, for example:

```bash
tailscale serve --bg --https=8443 http://127.0.0.1:7331          # the board, to your private network only
```

What a role may not do answers 403 from the server, not only a hidden button. Full steps are in
[docs/SHARING-THE-BOARD.md](SHARING-THE-BOARD.md).

---

## The memory library (optional)

Total Recall began as a memory layer for agents: one SQLite file with hybrid search (embeddings plus SQLite FTS5 BM25),
tiers, and an MCP server. It is still here and still tested (`from total_recall import MemoryStore`). The card-replay
benchmark above found nothing in it that beats plain search for this job, so the tower does not use it, and the engine
moves behind an optional extra.
