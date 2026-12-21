# Architecture

Where Total Recall is going over the next few months, and what of it exists today. For contributors, and for squads deciding
whether to host it. The threat model is a separate page: [SECURITY-MODEL.md](SECURITY-MODEL.md).

**In one sentence:** one small server holds the record (cards, decisions, leases, evidence, a ledger), agents on everyone's own
machines are clients of it, and the board, phones, Trello, Slack and GitHub are windows onto it.

**The three bets:**

1. The record is the product, not the board.
2. Borrow everything that is not the record: identity, apps, chat, code hosting.
3. One SQLite file until a measured limit says otherwise.

What it is not: a Trello, Jira or Linear for every team. It is the execution layer for work agents do, beside whatever a business
plans in.

Status words used throughout:

| Word | Meaning |
|---|---|
| **built** | on `main`, with tests |
| **squads** | on the `feat/squads` line of work: built and tested, waiting to merge to `main` |
| **to build** | designed here, not in the code |
| **not planned** | deliberately left out (see [Not doing](#deliberately-not-doing)) |

## Principles

| # | Principle | What it means in the design |
|---|---|---|
| 1 | The record is the product. | The Hive's data is the one source of truth. Every screen and integration is a view of it or a request to change it. |
| 2 | One truth, many windows. | Trello, Slack, GitHub, phones and the board show the record and send people's actions back. None owns a card. When they disagree the record wins, except for the human action that came in. |
| 3 | People decide, agents work, proof closes. | Agents do not answer decisions, merge, deploy, spend or message outside. A card closes on evidence and a passing check. |
| 4 | Agents are clients. | Anything that speaks HTTP or MCP can work the backlog. The server never runs an agent. |
| 5 | Everyone is someone. | Every write carries a person, and their agent's name. A person's token carries their role and boards; revoking the person stops their agents. |
| 6 | Local-first; the server is optional. | The same code runs on a desk with no account, or on a small server for a squad. Server mode removes desk assumptions; it adds no second product. |
| 7 | Borrow, do not build. | Identity (Tailscale, later a sign-in proxy), mobile (a web app, Trello), chat (Slack), code and CI (GitHub), packaging (PyPI, GHCR, the Claude Code plugin). |
| 8 | Small until measured. | Two processes and one SQLite file. Postgres, queues and more instances arrive only when a written limit is crossed. |
| 9 | Proven, then trusted. | Every claim has a test, a rehearsal or a measurement behind it, or says it does not. |

Principle 3 has one gap today: the work MCP has no decide tool, but the HTTP API cannot tell a person from their agent, since both
use the person's token. See [SECURITY-MODEL.md](SECURITY-MODEL.md#what-is-not-defended).

## Who works here

| Who | Needs | Status |
|---|---|---|
| The host | a server in minutes, nothing open to the internet, restores that work; owns the operator token, the night shift and backups | built |
| The person on the loop (maintainer) | one inbox ranked by what an answer frees; decisions as options with a recommendation; any device | built |
| A teammate with their own agent | one-line join, a doctor, a worktree per card, their agent limited to their boards and signed with their name | squads |
| A stakeholder | decisions in Trello or Slack, on their phone, with enough context to decide in a minute | Trello built (`total-recall trello`), Slack to build |
| Agents | the next card their model tier may take, its context pack, a lease, a clear way to hand back | built |
| The night shift and the agent on the loop | every test suite overnight with no model; an agent that grooms and writes the morning brief within a cap | built |

## The parts

```mermaid
flowchart LR
  subgraph machines["Each person's machine"]
    P[Person<br/>browser, phone]
    K[Client kit<br/>join, doctor, tr-board,<br/>work MCP, skills]
    A[Their agent<br/>Claude Code in a worktree]
  end
  subgraph desk["The host's desk"]
    O[Operator tools<br/>loopd, night shift,<br/>local runner]
  end
  subgraph server["The squad's server (a small VM, or a desk)"]
    E[Edge<br/>tailscale serve]
    B[Board<br/>inbox, board, people]
    H[Hive<br/>REST + MCP, leases,<br/>decisions, ledger, PersonScope]
    S[(Store<br/>SQLite WAL<br/>+ attachments)]
    BR[Bridges<br/>pr_sync, trello_sync*, notify*]
  end
  subgraph others["Others' services"]
    GH[GitHub]
    TR[Trello*]
    SL[Slack / ntfy]
  end
  P --> E
  A --> K --> E
  O -->|operator token| E
  E --> B
  E --> H
  B --> S
  H --> S
  BR --> H
  BR --> GH
  BR -.-> TR
  BR -.-> SL
```

`*` to build. Trust runs in one direction: machines reach the server through the edge with a token; the server reaches others'
services through bridges. The server never runs an agent and never needs a model key.

| Part | Responsibility | Runs | State it owns | Status |
|---|---|---|---|---|
| Edge | TLS, naming the caller, nothing else reachable | server | none | Tailscale: squads · a sign-in proxy (oauth2-proxy, Cloudflare Access, IAP): built, the header trusted only from the proxy's address; JWT checks to build |
| Board | People's UI: inbox, board, settings, people, invites, links, connect your agent (`tools/memory_explorer.py`, `tools/board.html`) | server | none of its own (reads the store) | built · server mode: squads |
| Hive | The API, REST and MCP: claims, leases, decisions, evidence, ledger, scoping by person (`src/total_recall/hive_server.py`, `hive_scope.py`) | server | writes the store through one writer | built · PersonScope: squads |
| Store | The record: SQLite and attachments | server volume | everything | built · a bucket copy: built (`deploy.sh bucket`, create-only) |
| Bridges | Keep windows and the record in step, each with a cursor | server or the host's desk | a cursor each | `pr_sync`, `notify` and `trello` built |
| Client kit | `total-recall join`, `doctor`, `tr-board`, the work MCP, skills, the plugin (`src/total_recall/squad.py`) | each person's machine | squad settings and a token (mode 600) | squads |
| Operator tools | Unattended runs (`tools/loopd.py`), the night shift, the early riser, local models | the host's desk | their own state folders | built |

## The core model

| Thing | What it holds | Rules it keeps |
|---|---|---|
| Card | title, what and why, Accept line, optional check (`accept_cmd`), board, repo, model tier, sprint, blockers, links | Belongs to exactly one board. Done needs evidence; with a check, the check must pass. A check runs only after a person trusted its exact text. |
| Decision | a card of kind `decide`: 2 to 5 options, the recommended one, the reasoning, the cards it blocks | Answered by a person (no agent tool). Answering frees its blocked cards at once. A guest's answer is a suggestion. |
| Lease | who holds a card (agent and person), until when | One live lease per card; a claim over it is refused (409). A silent lease runs out and the card comes back as stalled. |
| Evidence | comments of kind evidence: what changed, the commit, the output, what is not proven; attachments | Append-only on the card's timeline, signed by the author. |
| Ledger event | every state change: claim, release, decide, done, reopen, merge | Append-only. The trust ladder and the pilot report are computed from it. |
| Person | name, role (viewer, guest, maintainer, admin), boards, a hashed link token, optional tailnet login | Their token is their agent's token. Removing them or making a new link stops the old token. |
| Board | a project: its epics, links (repos, architecture, target design, environments), people | Everything a person or their agent sees is limited to their boards. |
| Window binding (to build) | card to Trello card, GitHub issue or Slack thread, with the last synced version | A projection: deleting a window never deletes a card. |

The schema is served at `/api/schema` and linted at `/api/lint`. Cards keep extra facts in their metadata, so a new field needs no
migration until it needs an index.

## Five flows

**A. A teammate joins** (squads)

1. The host invites them in Settings › People and copies the invite (a link and one line).
2. The teammate runs `uvx total-recall-board join '<link>'`.
3. `join` reads `/whoami`, `/whoami/agent` and the boards' repository links; finds or clones each repository.
4. `join` writes the squad (token mode 600, never inside a repository), installs itself as a tool, registers the work MCP and the skills.
5. `doctor` checks the board, the Hive, the clones, their origin and base branch, no token in a repository, Claude's MCP and `gh`:
   all green, or each fix stated.

**B. An agent works a card** (built)

1. The agent claims the next card its tier allows; the lease is signed `claude (<name>)`.
2. `tr-board start` makes branch `tr/<card>` in a worktree of the person's clone and writes the context pack.
3. The agent works to the Accept line under the repository's own rules, posts evidence and opens a pull request.
4. `pr_sync` writes CI and review state onto the card; a green pull request reaches the inbox as Review.
5. A person merges; the card closes; the ledger counts a first-try pass for its kind of work.

**C. A decision answered from Trello** (built: `total-recall trello`, docs/TRELLO.md)

1. An agent raises a decision card: options, recommendation, the cards it blocks.
2. `total-recall trello` puts it in the squad's Trello list Decide: options as a checklist, the recommended one starred, a link back.
3. A stakeholder ticks an option in the Trello app, or comments "something else: ...".
4. Within a minute the bridge maps the Trello member to a person and calls decide on the Hive as them; their role decides
   whether it is a decision or a suggestion.
5. The Hive frees the blocked cards; the Trello card moves to Done.

**D. The night and the morning** (built)

1. The night shift (no model) runs every repository's suites at their real `main`; a new red becomes a card.
2. The early riser (capped) reads the night, names suspect commits, re-ranks what a red blocks.
3. The morning brief goes to Slack, Teams, Discord or a phone (`total-recall notify`, [NOTIFY.md](NOTIFY.md)).
4. A person spends five minutes on the inbox; each answer frees named cards.

**E. A person leaves** (squads)

1. The host removes them in Settings › People.
2. The Hive refuses their token at once, and so their agents; their live leases run out and come back as stalled.
3. The ledger keeps everything they did, signed.

## Deployment: three sizes, one code base

| | Desk | Squad server | Organisation |
|---|---|---|---|
| Status | built | squads (`deploy/gcp`, [HOSTING.md](HOSTING.md)) | to build |
| For | one person; the phone over Tailscale | 2 to 30 people, several boards | many squads, company sign-in, audits |
| Who is who | the desk is the host | personal links; tailnet logins for admins | the company's identity provider through a proxy; links for agents only |
| Agents' tokens | none needed | each person's link token (expires after 90 days by default) | a person-scoped token with an expiry, minted after sign-in |
| Store | SQLite | SQLite on a persistent disk | Postgres (managed), attachments in a bucket |
| Backups | `tr-backup` on the desk | disk snapshots, `tr-backup`, a bucket copy (`deploy.sh bucket`) | managed backups, point-in-time restore |
| Reaching it | localhost, Tailscale | Tailscale only, no public port | HTTPS behind the proxy, or private networking |
| Cost | $0 | about $4 a month (a US free-tier e2-micro) or about $20 in-region | tens of dollars a month plus operations |
| Move up when | someone else must reach it while the desk is off | a limit in [Scale](#data-and-scale) is crossed, or sign-in must be the company's | - |

The squad server runs the slim image from GHCR with `TR_SERVER_MODE=1`; the board and the Hive listen on `127.0.0.1`, and
`tailscale serve` is the only way in (:443 the board, :8443 the Hive).

## Integrations: windows, not copies

Every integration is a **bridge**: it reads the record, projects a view into another service, and sends people's actions back as
ordinary API calls made as that person. A bridge keeps a cursor, is idempotent, polls on a timer (no public webhook needed behind
Tailscale) and can be switched off without losing anything. Bridges are per board and off by default.

| Window | Shows | What comes back | Never | Status |
|---|---|---|---|---|
| GitHub pull requests | a card's pull requests and their CI | PR state as card events; merged closes the card | writes code or merges | built (`tools/pr_sync.py`) |
| Cloud agents | a card as an issue for Claude in Actions or Copilot | their pull request, through `pr_sync` | a lease with no person behind it | built (`tools/dispatch.py`) |
| Trello (optional per board) | the inbox only: Decide, Review, Answer, Do, Done | a ticked option, a comment, a move to Done | the agents' working cards, leases, evidence | decisions built (Decide and Done lists); the other inbox kinds to build after the spike |
| Slack, Teams, Discord, ntfy | each new decision with its recommendation and a link; the morning brief; down and back | nothing yet: answer on the board (buttons need a public endpoint) | the whole backlog | built (`total-recall notify`) · buttons to build |
| GitHub Issues | a card as an issue, for people who live there | new issues become cards; comments both ways | replace the card | to build |
| The phone | the board as an installable web app (manifest, a service worker that never caches cards) | everything the board does | a native app | built · Web Push to build (notify covers phones through ntfy) |

Conflict rule: the record wins, except a human action in a window that is newer than the last sync, which is applied as that
person's call and then shown everywhere.

## Data and scale

**Now: SQLite.** WAL mode; one writer in the Hive; the board reads the same file. Attachments are content-addressed files beside
it. Measured on a real backlog: 824 cards in 14 MB, about 120 MB of memory for both processes, a 379 MB slim image.

**Later: Postgres**, when one of these is true:

- more than one Hive instance is needed (high availability, a second region);
- sustained writes above about 50 a second, or p95 write latency above 200 ms;
- more than about 200,000 cards, or a database above 5 GB;
- the company requires a managed database.

| Measure | Today (measured) | Squad server target | Limit that moves us to Postgres |
|---|---|---|---|
| People | 1 | up to 30 | several squads on one Hive with company sign-in |
| Agents at once | 50 in a load test (below) | up to 50 | writes above about 50 a second |
| Cards | about 52,000 in a load test, 50,000 of them done (above) | up to 50,000 | about 200,000, or 5 GB; or more than a few thousand open at once |
| Memory | about 120 MB | under 512 MB | - |

**Measured** with `tools/loadtest.py` (15 December 2026): the server image in server mode, in a container held to half a CPU and
1 GB (an e2-micro's sustained share), 600 cards, five minutes each run. Each agent claims a card with a lease, heartbeats, posts
evidence, then closes it or gives it back with a question.

| Run | What it models | Calls | p95, all calls | Write p95 | Errors | A card held twice |
|---|---|---|---|---|---|---|
| A squad | 50 agents, 20 s a card on average; 10 people with the board open (inbox every 30 s) | 3,177 | 73 ms | under 10 ms | 0 | 0 |
| Back to back | 50 agents with no work between calls: the most the Hive can take | 4,478 | 395 ms | 478 ms (heartbeat) | 0 | 0 |
| Stress | as above, and idle agents poll every second | 30,270 | 276 ms | 617 ms (heartbeat) | 0 | 0 |
| A big board | a squad's pace on a board of about 52,000 cards, 50,000 of them done | 3,276 | 29 ms | 33 ms (close) | 0 | 0 |
| The worst big board | 20 agents and 10 people on 50,000 cards that are all open | 1,020 | 9.4 s | 12.6 s (heartbeat) | 0 | 0 |

A write alone takes about 2 ms. Back to back, 50 writers wait about 250 ms each in the one writer's queue, which by Little's law
is about 200 writes a second on half a CPU: four times the 50 a second that moves us to Postgres. At a squad's pace the queue is
empty. The tests found four costs, all fixed:

- a claim read the whole backlog; it now reads the first 50 cards in priority order;
- the board filter had no index; migration 12 adds one on board, status and priority;
- the inbox read every card and every comment ever written; it now reads its board's open cards and each one's newest comment;
- every write made the next inbox read rebuild the trust ladder from the whole ledger; that now happens at most once a minute.

What remains is that rebuild itself: 1.4 s on 50,000 cards, once a minute, when the inbox's p95 and a few writes wait for it
(an incremental ladder is to build). A board whose 50,000 cards are all open is not served well: each inbox read parses every
open card, and ten people reading it saturate half a CPU. Not yet measured: an hour-long run, and a real e2-micro rather than
a capped container.

| Concern | Design | Status |
|---|---|---|
| Backups | `tr-backup`: online SQLite backup, newest five and weekly copies, each night on the server; daily disk snapshots kept 14 days; a copy outside the cloud project | built (the bucket copy: `TR_BACKUP_COPY_TO`, `deploy.sh bucket`) |
| Restore | `restore.sh` from any backup; `scripts/restore-drill` proves the newest backup restores, each month on the server | built |
| Export | the whole record as JSON, a board as Markdown (`GET /api/export`, the board's Settings › Links, `tr export`) | built |
| Retention | nothing deleted by age; the later shelf hides idle cards | built |
| Moving between sizes | desk to server is a backup and a restore; server to Postgres is an exporter and importer kept in CI | restore squads · Postgres when needed |

## Operations

| When | What people see | What keeps working | Recovery |
|---|---|---|---|
| The host's desk is off | Settings › Loop says so | the board, the inbox, teammates' agents, bridges | none needed |
| The server is down | the board does not load; agents' calls fail clearly | agents keep their worktrees and branches | the VM restarts the stack; restore from a snapshot if the disk is lost |
| GitHub is down | PR state is stale on cards | everything else | `pr_sync` catches up from its cursor |
| A token leaks | `doctor` flags it if it is in a repository | everyone else | the host makes a new link: the old token stops at once |
| The disk fills | writes fail with a message | reads | grow the disk; `notify` warns when free space falls under 10% (`TR_NOTIFY_DISK`) |

Upgrades: pull the new image tag; the stack restarts; migrations run on start. Roll back with the previous tag and the backup the
deploy script takes first. Signals: `/health` on both processes, structured logs, OpenTelemetry when an endpoint is set.

## Extending it

- **Agents**: any MCP client (the work MCP's nine tools, over stdio or `/mcp/work`) or plain HTTP ([API.md](API.md)). The contract is [HARNESS.md](HARNESS.md) and `/api/schema`.
- **Skills and the plugin**: `tr-harness` and `tr-groom` ship in the package and as a Claude Code plugin (`.claude-plugin/`); a squad can add its own.
- **Bridges**: one small loop per service with a cursor, using only the public API and an operator token.
- **Board links**: each board points to its repositories, architecture, target design and environments; agents read them first.
- **Checks**: a card's Accept line can name a command; the trust ladder decides how much an agent may do on its own result.
- **Webhooks out** (built: `total-recall webhooks`, docs/WEBHOOKS.md): every ledger event as a signed POST, one cursor per URL.

## Distribution

One version tag, four channels:

| Channel | For | Status |
|---|---|---|
| PyPI `total-recall-board` | everyone: `uvx total-recall-board demo` and `join` (Trusted Publishing, `.github/workflows/publish.yml`) | squads; needs the PyPI publisher and a public repository |
| GHCR `ghcr.io/<owner>/total-recall` | hosts: the slim server image, amd64 and arm64 (`.github/workflows/image.yml`) | squads |
| Claude Code plugin marketplace | Claude users: the MCP and the skills in one install | squads |
| MCP registry | discovery (`mcp-registry.json`) | squads |

Semantic versions; a changelog entry per release; a migration never breaks the previous minor's data.

## Roadmap

| Step | Built | Still to do | Gate |
|---|---|---|---|
| 1. Release and dogfood (weeks 1-2) | squads (server mode, a token per person, `join`, the doctor, `tr-board`); the PyPI package, the image and the plugin; this threat model; CodeQL, Scorecard, pip-audit, pinned actions | the squad server in use by more than one person (public and on PyPI since 0.5.0) | two weeks of daily use by at least two people, no data loss, the doctor green on both machines |
| 2. Windows (weeks 2-4) | `notify` (Slack, Teams, Discord, ntfy: decisions, the morning brief, down and up, the disk); the Trello window; the installable board; the pilot report; signed webhooks | a week of a stakeholder deciding from Trello; Slack buttons; Web Push | a stakeholder answers decisions from Trello or Slack for a week, and decisions wait less than before |
| 3. Hardening (weeks 4-6) | link expiry and last use; nightly backups, a create-only bucket copy, a monthly restore drill; the load test (50 agents; a 50,000-card board); the disk warning; `server-check`; export | one outside squad; an hour-long run on a real e2-micro; an incremental trust ladder | the outside squad joins in under 10 minutes and keeps using it for two weeks |
| 4. Organisation (when the numbers say so) | company sign-in through a proxy (the header, trusted only from the proxy's address) | verifying the proxy's signed JWT; Postgres and two Hive instances; an outside security review | a written limit is crossed, or a paying team asks |

How we will know it works, from the ledger: the median time decisions wait for a person (good: under 4 working hours), cards closed
per day, first-try passes (above 60%), cards reopened or given back, minutes a day each person spends in the inbox (under 15), and
the time from invitation to first claimed card (under 10 minutes). The report is computed by `pilot.py` (`GET /api/pilot`,
`tr-board pilot`).

## Deliberately not doing

| No | Why |
|---|---|
| Running agents on the server | Agents need the code, the credentials and the person; on a server they become an attack surface and a cost line. |
| Two-way sync of the whole backlog | Two places claiming the truth means conflicts and lost leases; windows show the inbox only. |
| Our own login system | Passwords, resets and two-factor are solved by Tailscale, Google and Cloudflare. |
| Native mobile apps | An installable web app with push, and Trello or Slack for those who live there. |
| Microservices, queues, Kubernetes | Two processes and one file serve a squad; complexity arrives only at a written limit. |
| Replacing the company's planning tool | Total Recall is the execution layer for agent work, beside Trello, Jira or Linear. |
