# Changelog

All notable changes to **total-recall** are documented here.

---

## Unreleased

### A queue that keeps itself, a look before you file, and done means proven
- **An AI now needs proof to close a card (on by default).** Moving a card to done as a named AI is refused (422) unless the card has an
  evidence comment, an attached file or a merged pull request. `X-TR-Anyway: <why>` (`--anyway`) goes round it and is written on the timeline. People
  and callers that do not name an AI are not held to it. Switch it off in **Settings › Loop**.
- **Loose ends** on the board, `tr-board loose` and `GET/POST /api/loose-ends`: merged but still open, in progress with no holder and no open
  pull request, closed by an AI without proof. The first two are put right in one press, with an undo.
- **The merge queue** on the board, `tr-board queue` and `GET /api/prs`: `pr_sync` saves every open pull request on each pass, with a card or
  without. Ready ones first, stacked ones in order, and when GitHub was last asked.
- **Look before you file**: `POST /api/tasks/similar` and `tr-board like` find the cards that read like yours, whatever became of them. The board
  shows them under a title as you type; `tr-board new` and the MCP's `propose` stop once and name a very close one.

### The leaderboard: weeks, months and years, with charts
- **Week, Month or Year** at the top of the Leaderboard. Every number, person, highlight and the copied text follow it; the address keeps
  it (`?view=leaderboard&period=month&at=2026-12`), Back steps out again, and old `?week=` links still work.
- **Charts, drawn on the page**: the chosen measure over time, stacked by person, with the period before behind it (a bar opens the month,
  the week, the cards); the year as a calendar; created against finished, and the open cards; by hand against by AI, and which AI
  delivered. Each has a sentence for a title, its values on hover, focus and tap, and a table. Bulk edits and imports are in none.
- **One person**: a small line of their last whole weeks in the table, and a page with their chart, their AIs and what they finished lately.
- **A podium** when three people scored, a person's best and a team's record week or month, round numbers. Only what the record supports.
- **No record is not zero**: days before the record starts are drawn apart, and nothing is compared with them. Open cards are counted only
  from the day the ledger began to keep every change.
- `GET /api/leaderboard?period=week|month|year&at=`, with `series`, `calendar`, `flow` and `ai` in the answer; `tr-board leaders --month`
  and `--year`, with bars. `last_week` in the answer is now `last`, and a card two people helped counts for each of them, once ever, so
  that the days add up to the months and the months to the year.
- The demo backlog has thirteen weeks of made-up work.
- **The header stays on one row from 1200 px**: on a laptop the settings button no longer drops to a line of its own, and a hint that does not
  fit ends in "…". On a phone, the list of epics in the menu no longer runs off the edge.
- The README and the website show the leaderboard, the roadmap and `tr-board news`, with new pictures and the figures of 28 December 2026.
- The image builds without installing every package again when only the README changed.

### The weekly leaderboard
- **A Leaderboard on the board** (`l`, or the menu on a phone): the team's week first, then who moved it. Four measures, each in distinct
  cards and each opening the cards behind it: **finished** (for whoever delivered it, not who pressed done), **created**, **decided**
  (a person's answers, and the cards they freed; an AI never scores) and **helped** (other people's cards).
- **By hand and by AI are apart**, with the AIs under the person they worked for. Imports, bulk edits (20 or more cards, each within a
  minute of the last, or any `tr-board bulk`), automation and what nobody is named for have lines of their own and lift nobody.
- Weeks are ISO weeks, Monday to Sunday in the reader's time zone; a running week is compared with the same moment of the week
  before. A few highlights, each with its reason, only when the record shows them. **Copy this week as text** for a chat.
- `GET /api/leaderboard`, `tr-board leaders [project] [--week 2026-W53] [--markdown]`. A person sees counts from their boards only, and an admin
  switches it off for the installation in **Settings › Leaderboard**.

### Working on hundreds of cards
- **What changed since you looked** (`tr-board news [project] [--since 2h|<time>|last]`, `GET /api/news`): decisions answered, pull
  requests merged or closed, cards closed, what others changed on the cards you hold. It remembers where each agent stopped reading,
  and the same short list stands at the top of `tr-board next` and of the context pack.
- **The linter looks between cards**: a circle of cards that wait for each other (an error), a card in now that waits for one in later or
  park, an Accept line that five or more open cards of a board share word for word, and a card in progress that nobody holds.
- **Bulk changes** (`tr-board bulk`) also set the title, the epic, what a card waits for and the roadmap fields, and put a block of text
  above or below the description. A change that would make a circle of waiting cards is left out. Undo now puts back every field that
  nobody changed since, and names the ones it left.
- **A Roadmap on the board** (**Roadmap** beside Inbox and Board, key `r`, `?view=roadmap`): open cards in now, next, later and parked, from
  their own fields `horizon`, `value` (1 to 5), `value_line` (who gains, in one sentence), `audience` and `epic`, in priority order.
  Each card says whether it is ready, in progress, waits for something (and what) or needs a person; filter by that, group by epic.
  The linter knows the fields. The epic filter shows epics that cards use, also when Settings does not name them.
- Fixed: saving a card in the drawer cleared an epic or sprint the lists did not know, and pressing Save straight after typing a title could
  say that someone else had changed the card.
- **A card can wait for a pull request** (`waits_for_pr`; `tr-board block <id> <link>`, **Wait for it** in the card). It is not offered
  by `next` and says so on the board. `pr_sync` takes the wait away with a note when the pull request is merged, and with another note
  when it is closed without merging; several cards can wait for one.
- **Join a card into another that is the same work** (`tr-board join <id>... --into <id>`, **Join into another card…** on the board,
  `POST /api/tasks/{id}/join`). The text, open blockers, pull requests and files move to the card that stays; what waited for the
  first waits for the other; both timelines say so; undo puts it back and names what somebody changed since. Refused when the card
  that stays is closed, when it would make a circle, when somebody else holds either card, and for decisions.

### Who made it, who holds it
- **Every card says whose AI made it**, as two facts: the person and the AI ("Ada's AI (Opus 5.6)"). The person comes from the token,
  never from what the caller claims; on the shared operator token a person can be named (`X-TR-Person`, `TR_PERSON`) and is
  marked as stated, not signed in. Comments and events carry the same. Old cards show only what their record proves, else "not recorded".
- **Every card says who holds it**, since when and until when, on the row, in the card and in `tr-board`. A lease that ran out reads as
  free to take, and a card in progress with nobody on it says so. **Let go** frees it (the holder or an admin).
- **An agent cannot change a card another agent holds** (409 with who and until when), unless it says why (`--anyway`, `X-TR-Anyway`); the
  reason goes on the timeline. Comments and evidence stay open to everyone, and people on the board are never stopped.
- **Filters under Who:** held now, holds to check, mine, by person, by AI, kept in the link. `tr-board list` has the same, and
  `tr-board who` and `GET /api/who` count them.
- **Bulk changes** with a dry run, a reason on each card's timeline and undo (`tr-board bulk`, `POST /api/bulk`), and **whose cards an import
  brought in** (`tr-board attribute`, `POST /api/attributions`), said by an admin up to a date.
- **`/whoami/name` refuses a name another person already has.**

### Many teams on one server
- **Teams.** An admin makes a team (its boards, members and leads); a lead adds and removes members. Joining gives the team's
  boards, leaving takes away those no other team gives. `tr-board teams`, `/api/teams`.
- **Requests between teams.** A card that needs another team's work asks them, from the board (**Ask another team…**), the work
  MCP's new `ask_team` tool, `tr-board ask` or `POST /api/tasks/{id}/ask`. The request goes on their board for a person to accept
  or decline with a reason; agents leave it alone until then. The asking board reads it and comments on it, and is told when it
  is accepted, declined (as a question) or delivered, with the hand-in in its card's context.
- **The portfolio** (`/portfolio`, `tr-board portfolio`, `/api/portfolio`): every team and board you see, side by side, and who
  waits on whom.
- **A card can wait only on cards you can open.** `blocked_by` with a personal token refuses a card on a board you cannot see,
  and says to ask that team; a hidden blocker shows its board and status, never its title.
- **A board's own webhooks.** Its creator, an admin or its team's lead adds them on **Settings › Webhooks** (or
  `/api/boards/{name}/webhooks`): only that board's changes, signed with the hook's own secret, delivered by the Hive itself, with
  the last 20 deliveries, test, pause and remove. Private addresses are refused unless the host allows them.
- **Settings › Teams** on the board: your teams and who is on them; leads add and remove members, admins make and change teams,
  a board's creator opens or closes it to requests.
- **The portfolio lists the requests between teams**, each with where it stands and, when declined, why.
- `PATCH /api/boards/{name}` takes `requests` (open or closed), as the board already did.
- `scripts/team-rehearsal` runs two teams through all of it on a real Hive and board in server mode, in CI (55 checks).

### For agents and the tools you build
- **The work MCP signs with your `X-TR-Agent` header**, says when a board name is misspelt (and refuses to file a card on a
  likely typo), refuses `done` without evidence and never hands in twice, explains a refused `release` in words, sends a claimed
  card once with its lease in words, and attaches files over HTTP as base64.
- **`GET /api/tasks` searches and pages on the server:** `q=` (every word, in the title or text), `offset=` with `next_offset`,
  and `status=open` or `all`. A wrong URL is a 404 that points at `/api/tasks`, not a role refusal.
- **The context pack names the other cards changing the same files now**, and whom to coordinate with.
- **`tr start --dry-run` changes nothing**; `--no-open` does what it used to (a worktree, a branch, a claim, no Claude). `tr
  start` finds `master` when a repository has no `main`.

### The board
- **Undo after Decide**, for ten minutes, by the person who decided; the answer written on the card that asked is withdrawn too.
- Moves and uploads are credited to the person, not "board"; a drop in a card's own column that misses a card moves nothing.
- The header no longer pushes the page sideways between 1100 and 1200 px wide; the toast's Undo is readable.

### Docs and site
- **Maturity, measured**, in the README and on the site (`#roadmap`): beta; 1,528 tests; coverage 75% of lines and 69% of
  branches overall, 88% and 83% in the backlog itself; the 55-check team rehearsal; real use; and each roadmap step's gate with
  where it stands now. A new step, "Many teams on one server", is built and not yet used by two real teams.
- **Worked API examples, proven on every build.** The 22 routes you use most show a call in curl, Python and JavaScript and the
  answer a real Hive gave to it (`docs/api-examples.json`, run against the demo board). A test runs each one again and the Python
  tab as written, so an example cannot rot. Put your Hive's address in once and every example on the site uses it.
- **Search the docs** from any page (`/` or Ctrl-K): every section of every guide and every route. Copy on every block of code,
  one language for every tab, a link to each route, previous and next at the foot of each page, a 404 page, a sitemap.
- **Docs links go to the website, not GitHub**: the README, the package's links on PyPI, the Hive's own `/docs` page, the hints
  the CLI and the bridges print, the 422 for a card without options, and the board (Settings › You › Connect your agent). The
  night shift and the telemetry note are published too.
- **The docs are on the website now**, beside the landing page: the guide, joining, teams, hosting, sharing, Slack and Trello,
  the API guide, the work MCP, webhooks, the work loop, architecture and the security model, each with a sidebar and a "On this
  page" list, on a phone as well as a desk.
- **Every route, on one page**: all 73 operations of the Hive's API, grouped (cards, working a card, people's choices, MCP,
  boards and people, following changes, runs, server, memory), each with its parameters and a curl line, and a filter.
  It is drawn from `docs/openapi.json`, which `scripts/build_site_docs.py openapi` writes from the code and a test keeps true;
  every route now has a docstring, and `PUT /api/boards/{name}/access` no longer duplicates its operation id.
- **New pictures from the demo**: a decision through a UX lens (why it matters, the opinion, the agent's question) and
  Settings › People. The old ones still showed a pricing decision. The docs say Settings › People, as the board does.
- The landing page's links go to these pages instead of GitHub, and printing it shows every section.
- **New README and site pictures from a new demo:** the questions an agent really asks mid-work, each with an honest one-line
  trade-off, in place of a pricing example that read like a pitch. `scripts/readme-pictures.cjs` makes them the same way each time.
- The Pages deploy queues instead of cancelling (two quick merges no longer leave a red "cancelled"), and checks the live site
  answers after each deploy.

### Security
- **People sign in with a verified email, not a forwardable link** (off until configured). "Continue with Google", "Continue with
  GitHub" and an emailed one-time link (`src/total_recall/signin.py`, `signin_web.py`): authorization code flow with state bound to
  a cookie and kept server-side, PKCE S256, a nonce for Google, exact redirect URIs from `TR_PUBLIC_URL`; Google's `email_verified`
  and GitHub's verified emails only; server-side sessions (hashed, 14 days, sign out and sign out everywhere; removing a person or
  changing a role applies at once); an unknown verified email is nobody. Link-only people are asked to confirm their email once and
  keep their role, boards and history; `TR_AUTH_REQUIRE_VERIFIED=1` then refuses link cookies (agents' Bearer tokens still work). A
  write that rides on a cookie must now prove it came from the board (Origin, Sec-Fetch-Site or Referer). See docs/HOSTING.md.
- **Secrets never enter the record.** A key, token, private key or password pasted into a card's title or description, a comment
  (including an agent's evidence that echoes tool output) or a decision's words is replaced by `[redacted: <kind>]` before it is
  saved, so it never reaches the revision history, an export, a webhook or a compiled AGENTS.md. The ledger gets a `redacted`
  event with the field and the kind, never the value (`src/total_recall/redact.py`; one write path each: `task_ops`, `task_notes`,
  `task_decisions`). Records written before this change are not rewritten.

### Added
- **Partners' suggestions where the decision is taken.** A guest's answer (on the board or from Trello) was a comment the person
  deciding had to go and find. Now each decision in the inbox carries `suggestions` (newest per person), the board shows
  "Suggested by …" on the option each person picked and "… suggests something else: …" below, on a desk and on a phone, and the
  decision records `suggestions` (who suggested what) when it is taken. One form for the comment, written and read in
  `task_decisions` (`suggestion_body`, `suggestions`).
- **For you.** On a squad board the inbox was everyone's: a guest saw everything that waits on the host and could not tell which of them
  were theirs. An item is now addressed to a person by `metadata.for` (names or logins), by `@name` in its title, or by `@name` in
  the question that brought it to the inbox (an agent asking "@jeff which customer?"). Each inbox item carries `for` and, for the
  caller, `for_me`; the answer counts `for_me`, and `GET /inbox?for=me` keeps only those. The board shows *Everything · For you
  (n)* once anything is addressed by name, a *for you* tag on those rows, and remembers the choice. A person is known by their
  login, its part before the @, their name, the name without spaces and the first name (`task_inbox.addressed`, `aliases`,
  `for_person`). No new kind of inbox item: it only says whose each one is.
- **Links that work for everyone.** Cards written on the host's desk link to `http://localhost:<port>`, which a partner on
  another machine cannot open. The board already rewrote these
  for a viewer away from the desk, but only for ports that viewer had typed into their own browser. The host now sets the map
  once, `TR_BOARD_SERVED` (local port to served port) with `TR_BOARD_PUBLIC_URL`: `GET /settings` returns it as `served`, every
  board uses it (a browser's own `tr-served` still wins), and context packs rewrite those links for a partner's agent. Nothing
  stored changes (`src/total_recall/served.py`).
- **Create your own boards.** *+ New board* in the board switcher (maintainers and admins) makes an empty board with a title,
  a short name and a description; it opens with *Add your first card*, *Add links* and the agent's command. Admins choose who
  sees it. The creator or an admin edits or archives it (no delete: its cards stay). `GET/POST /boards`, `PATCH /boards/<name>`
  on the board and `/api/boards` on the Hive; `tr boards`, `tr board new|archive|unarchive`. Every *Project* select now lists
  empty boards too.
- **Share a board from the board.** `GET /boards/<name>/access` says who sees a board and why (shared, every board, owner, host),
  with *only you* for a new one. Its creator (maintainer or admin) and admins add or remove people already on the People page:
  `PATCH {add, remove}` or `PUT {people}`, at once. The Hive has the same under `/api/boards/<name>/access`; `tr board access`,
  `tr board share`, `tr board unshare`. A board's creator now sets its links too. `GET /roles` (Hive: `/api/roles`) gives each
  role's name and one plain line of what it can do; people, `/whoami` and board lists say `scope: "all" | "some"`, `can_manage`
  and the board's `audience`.

### Security
- An invite (`POST /people`) must say which boards: a list, `scope: "all"` or `projects: null`. A missing field used to mean every board.
- A board list that mixes `"*"` with names is refused (it never meant every board).
- An admin given some boards no longer opens single cards of other boards on the board (404, as the Hive already did).
- In server mode with no `TR_BOARD_OWNERS`, the last admin cannot be demoted or removed (409).
- A maintainer cannot create a board whose name an admin already gave other people, so it never appears to them unasked.

## 0.5.2 — security fixes from the first full code scan _(2026-12-15)_

### Security
- The memory explorer escapes quotes in attributes, drops an unused and badly escaped inline value, and loads Mermaid as an
  exact version with a Subresource Integrity hash and its strict security level.
- The board calls only its own server: a request path must start with a single `/`.
- loopd checks a run id before it names a file, and writes its sign-in cookie from its own token.
- `total-recall secret list` shows names and lengths only, never part of a value.
- The image workflow is read-only at the top; only the job that pushes the image may write packages.

## 0.5.1 — ready for the first visitors _(2026-12-15)_

### Changed
- **Licensed under Apache 2.0** (an explicit patent grant; releases up to 0.5.0 stay MIT). See LICENSE and NOTICE.
- **Contributions are signed off (DCO) instead of a CLA**: `git commit -s`; a read-only check replaces the CLA bot, which needed write
  permissions and stopped starting once the repository was public.
- The website has a mark and a wordmark.

### Fixed
- **`uvx total-recall-board demo` works on a machine that has never seen Total Recall.** The board and the Hive need the web
  framework, which only the `hive` extra installed, so the demo failed on a fresh machine. FastAPI, uvicorn and httpx are now
  core dependencies (the `hive` extra stays, for compatibility). CI installs the built wheel into a new environment with an
  empty home and runs the demo on every change.
- **The board on a first look shows every card.** It opened on "This sprint", which was empty in the demo.
- **A token the Hive does not know gets 401** (sign in again), not 403; `/shelf` refuses `days: 0` instead of reading it as 30.
- The release workflow tests the way CI does; the main-only neural job installs the web framework too.

### Added
- `HIVE_STRICT_CARDS=1`: the Hive lints a card before it writes it and refuses one with errors.
- A demo GIF in the README and on the website; tests for the loop's messages and heartbeat, a person's token through to
  done and its revocation, and the board's privacy.

### Removed
- Technical debt: the `store.py` shim, the old `edge/` front-door design, three unused tools, two broken benchmarks; the
  memory-library roadmap is archived (`docs/archive/`). Private names and patent language are gone from the code. ruff now
  covers `tools/` and `benchmarks/` in CI.

## 0.5.0 — the board, shared _(2026-12-15)_

The first public release, on PyPI as **`total-recall-board`** (`uvx total-recall-board demo`).

### Added: squads (a board for a team, each person with their own agent)
- **Server mode** (`TR_SERVER_MODE`): a caller with no identity is nobody; the Hive refuses to start without a token. A
  **personal token** per person (their link is their agent's token), scoped to their boards, signed with their name;
  links expire (`TR_LINK_DAYS`, default 90) and show when they were last used. Decisions stay with people: an agent's token
  cannot answer one.
- **Join in one line**: `uvx total-recall-board join '<link>'` writes the settings, maps or clones the repositories, installs
  the skills and connects Claude Code; `total-recall doctor` checks it. `tr-board` is the command line. A Claude Code plugin,
  a container image (`ghcr.io/doochman/total-recall`) and a Google Cloud deploy kit (`deploy/gcp`, about $4 a month).
- **Company sign-in** through oauth2-proxy, Cloudflare Access or Google IAP (`TR_TRUST_PROXY_HEADER`, trusted only from
  `TR_TRUSTED_PROXIES`).
- **Windows**: `total-recall notify` (new decisions, a morning brief, down and up, a filling disk) to Slack, Teams, Discord or
  ntfy; `total-recall trello` (decisions as Trello cards, answered by role); `total-recall webhooks` (every change, signed);
  the board as an installable phone app.
- **Proof and safety**: the pilot report (six numbers, `tr pilot`), nightly backups with a create-only bucket copy and a
  monthly restore drill, export of any board as Markdown or JSON, and `total-recall server-check`, the host's doctor.
- **Measured**: `tools/loadtest.py`; 50 agents at p95 29 ms on a board of 52,000 cards on half a CPU. The tests found four slow
  paths (fixed): a claim read the whole backlog, no board index (migration 12), an inbox that read every comment, and a trust
  ladder rebuilt on every write.
- **In the open**: the threat model (`docs/SECURITY-MODEL.md`), the architecture and roadmap (`docs/ARCHITECTURE.md`), the host's
  checklist (`docs/TEAMS.md`), CodeQL, OpenSSF Scorecard, pip-audit and pinned actions, and the website
  (https://doochman.github.io/total-recall/).

### Added: the board
- **Settings** (your name, top right): You, Team & access (a grid of people and boards, saved as you tick), AI model,
  Epics, Loop, Backups, Links. Each role sees only its sections.
- **Your own AI key** (`llm.PROVIDERS`, `llm.for_person`, `POST /ai/test`): drafting and grooming use the board's model or
  the person's own key for Claude, OpenAI or OpenRouter. The key stays in the browser; the server never stores or logs it.
- **Navigation**: one header row with a board switcher (open cards and what waits on you per board, `p`), a filter row only
  in the Board view (sprint, model, an epic picker), the phone menu as one list, `,` for Settings.
- **The board's epics are a setting** (`board_settings.py`, `GET /settings`, `PUT /settings/epics`), no longer written into
  the page; the demo board has its own.
- **The loop and backups on the board** (Settings › Loop, Backups); backups keep the newest five plus weekly copies.
- **People and roles**, personal links, and prompts sent from the board in one step (signed cards).

### Changed
- Pricing page and Team tier removed; version 0.5.0.
- **Sharing the board** (`total_recall.people`, `BoardAccess` in the Explorer, `GET /whoami`): behind `tailscale serve`, the proxy's
  identity headers make a caller an owner or a guest. A guest reads the shared projects, comments, attaches, and suggests an answer
  to a decision; an owner decides. Other projects, the memory store and every change to a card are refused. Off until
  `TR_BOARD_OWNERS` is set. Guide: `docs/SHARING-THE-BOARD.md`. Tests: `tests/test_board_sharing.py`.
- Decisions and comments made through the proxy carry the person's name instead of a fixed one.

### Fixed
- The Hive runs every store call on one thread, so concurrent requests can no longer break its SQLite connection (HTTP 500 under load).

## v0.4.0 — CLI Consolidation  _(2026-06-03)_

> **tl;dr** — 42 flat commands → organized namespaces. `dream`, `prune`, `hive` now group
> all their related subcommands. `store` is smart (auto-detects files). `stats --health`
> replaces the separate `status` command. All old commands still work with deprecation hints.

### New: `dream` namespace

All autonomous-agent workflow commands are now under `dream`:

```bash
total-recall dream backlog               # run the autonomous backlog agent  (was backlog-run)
total-recall dream approve BRANCH        # merge a dream branch              (was approve)
total-recall dream reject  BRANCH        # discard a dream branch            (was reject)
total-recall dream report                # overnight briefing                (was morning-report)
total-recall dream log show              # stream of dream events            (was dream-log show)
total-recall dream log stats             # aggregated cycle stats            (was dream-log stats)
total-recall dream log interpret         # AI narrative                      (was dream-log interpret)
total-recall dream prompt "text"         # log prompt to vault               (was log-prompt)
```

Starting the daemon (`total-recall dream`, `dream --once`) is unchanged.

### New: `prune` namespace

One command for all memory hygiene:

```bash
total-recall prune                         # full sequence: sleep → consolidate → decay
total-recall prune --dry-run               # preview only — nothing written
total-recall prune sleep                   # episodic promotion              (was sleep)
total-recall prune consolidate             # cosine dedup                    (was consolidate)
total-recall prune consolidate --llm MODEL # LLM synthesis                  (was consolidate-llm)
total-recall prune consolidate --dry-run   # preview dupes                  (was find-dupes)
total-recall prune decay                   # evict cold memories             (was decay)
total-recall prune clear [--tier TIER]     # wipe a tier                     (was clear)
total-recall prune reset                   # zero access counts              (was reset-counts)
```

### New: `hive` namespace

```bash
total-recall hive start  [--db PATH] [--port N] [--secret TOKEN]   # was hive-server
total-recall hive status [--url URL]                                # was hive-status
```

### Improved: `store` auto-detects paths

```bash
total-recall store "text"         # unchanged — plain text → single memory
total-recall store ./file.py      # NEW: detected as file → ingests as chunks
total-recall store ./src          # NEW: detected as directory → recursive ingest
```
`store-file` is kept as a deprecated alias pointing to `store PATH`.

### Improved: `stats --health`

```bash
total-recall stats           # unchanged — tier counts and fill
total-recall stats --health  # NEW: also runs the environment health check
total-recall status          # deprecated — prints hint → use stats --health
```

### Backward compatibility

All deprecated commands continue to work. Each prints a one-line migration hint:

| Deprecated | Replacement |
|---|---|
| `status` | `stats --health` |
| `hive-server` | `hive start` |
| `hive-status` | `hive status` |
| `backlog-run` | `dream backlog` |
| `morning-report` | `dream report` |
| `approve` | `dream approve` |
| `reject` | `dream reject` |
| `dream-log` | `dream log` |
| `log-prompt` | `dream prompt` |
| `sleep` | `prune sleep` |
| `consolidate` | `prune consolidate` |
| `consolidate-llm` | `prune consolidate --llm` |
| `find-dupes` | `prune consolidate --dry-run` |
| `decay` | `prune decay` |
| `reset-counts` | `prune reset` |

---

## v0.3.9 — Vision-Driven Development + Latent Intent  _(2026-06-03)_

> **tl;dr** — Write your vision once, let total-recall use it to filter every
> dream task.  A behavioral fingerprint (`__latent_intent__`) now steers the
> dream engine based on what you *actually* prioritize, not just what you wrote.

### New: `vision` command group

```bash
total-recall vision set vision.md          # ingest a vision file into memory
total-recall vision set --text "Build…"   # inline text
total-recall vision show                   # display the active vision
total-recall vision history                # list all vision versions
total-recall vision check "Add OAuth"      # YES/NO: does this task align?
total-recall vision tasks --dry-run        # LLM-generates backlog from vision
total-recall vision tasks --ollama llama3:8b
total-recall vision dream --ollama llama3:8b --duration 8
```

- Vision is stored as `__vision__` tag in the semantic tier — versioned, recoverable
- `vision check` runs `VisionAligner` against the stored vision + latent intent
- `vision tasks` generates and vision-filters a full backlog via LLM
- `vision dream` = `vision tasks` + `dream --backlog` in one command

### New: `intent` command group

```bash
total-recall intent show                   # display behavioral fingerprint
total-recall intent update --ollama llama3:8b   # synthesize from signals
total-recall intent diff --ollama llama3:8b     # vision vs behavior drift report
```

- `intent update` reads 7 behavioral signal sources: memory access frequency,
  dream approvals/rejections, prompt vault clusters, pinned memories, rejected
  tasks, file access patterns, and task edit history
- Stores result as `__latent_intent__` in semantic tier (`PHASE/PRIORITY/AVOID/STEERING` format)
- Auto-synthesizes every 20 deep-dream cycles

### Changed: `VisionAligner` (sandbox.py)

- Accepts `store=` parameter — loads vision from memory as fallback when no file found
- Includes `__latent_intent__` in LLM alignment prompt with behavioral override weighting
  ("if vision and latent intent conflict, weight latent intent more heavily")

### Changed: `get_project_context` (MCP tool)

- Now returns a **Latent Intent** section alongside Vision / Architecture / Roadmap
- Any AI agent calling `get_project_context()` automatically receives the behavioral fingerprint

---

## v0.3.8 — Search Highlighting, Pin/Unpin, Tag Cleanup  _(2026-05-30)_

> **tl;dr** — Query terms now highlight in search/ask output; pinned memories
> survive decay; `tags` is now human-readable; `recent` gets `--tag` filtering.

### New: `pin` / `unpin` — decay-immune memories

```bash
total-recall pin   <memory-id>   # protect from decay + forget
total-recall unpin <memory-id>   # re-enable decay eligibility
```

- `recall` shows a `★ PINNED` badge and a "Protected" row for pinned memories
- `decay` and `forget_stale()` skip memories where `metadata.pinned == true`
- No schema migration — pin state is stored in existing `metadata_json` column

### New: search result highlighting

Query terms (≥ 3 chars) are highlighted **bright yellow** in the text previews
of both `search` and `ask` output — terminal only, degrades gracefully when piped.

### Improved: `tags` — noise-filtered, cleaner output

`store.tags()` now strips auto_context junk (code tokens, LaTeX, symbols, numeric
literals, values < 4 chars) so `tags` shows only human-meaningful labels.

```bash
total-recall tags              # filtered (default — drops code-token noise)
total-recall tags --user-only  # only explicit --tag values (cleanest view)
```

The `Src` column distinguishes user-supplied tags (`usr`) from auto_context (`auto`).

### New: `recent --tag <TAG>`

```bash
total-recall recent --tag decision       # only decision-tagged memories
total-recall recent --since 24h --tag roadmap
```

Previously referenced in `tags` output but not implemented.

### Improved: `morning-report` — full daily briefing

Completely rewritten to show:
1. New memories stored in the window (with tag badges)
2. Key decisions recorded (tag=decision)
3. Open tasks (task_status=open/pending in working tier)
4. Dream daemon activity (Phase 1 consolidation + Phase 2 drafts)
5. Pending dream branches awaiting `approve`/`reject`
6. Memory health snapshot (tier fill %, total count)

### New commands added to help banner

`pin`, `unpin`, `find-dupes` now appear in the `◈` help box.

---

## v0.3.7 — Autonomous Boot + CLI Overhaul  _(current dev)_

> **tl;dr** — One command now starts everything: indexing, the visual explorer,
> and the AI dream daemon.  Two new commands fill long-standing gaps: `live-sync`
> (standalone watcher) and `store` (save a memory from the terminal).

### The one-command autonomous stack

```bash
# Before v0.3.7 — required two separate terminals:
total-recall boot .           # terminal 1
total-recall dream --backlog  # terminal 2

# After v0.3.7 — everything in one command:
export ANTHROPIC_API_KEY=sk-ant-…
total-recall boot . --dream --backlog
```

### New: `boot --dream [--backlog] [--idle MINUTES]`

`boot` now launches the dream daemon as a child alongside the live-sync daemon.
- `--dream` starts the REM scheduler (idle-triggered memory consolidation)
- `--backlog` also invokes Claude to plan each open task (requires `ANTHROPIC_API_KEY`)
- Auto-enables `--backlog` when the API key is present and `--dream` is active
- `--idle 20` controls how many minutes of inactivity trigger a dream cycle
- Ctrl+C cleanly stops all child processes (live-sync + dream)

### New: `total-recall live-sync PATH`

```bash
total-recall live-sync ./src                          # watch + index
total-recall live-sync ./docs --exts .md --quiet      # markdown only
total-recall live-sync . --strategy sentences --tier episodic
```

Previously only accessible as `python -m total_recall.live_sync`.
Now a first-class CLI subcommand with flags: `--db`, `--tier`, `--exts`,
`--strategy`, `--quiet`, `--no-initial`.

### New: `total-recall store "text"`

```bash
total-recall store "Decided to use Postgres — SQLite too slow at 50k rows/day"
total-recall store "Auth uses JWT, refresh every 7 days" --tier episodic
total-recall store "Race condition in pool.acquire() line 284" --tag bug
```

Store a single memory from the terminal.  Defaults to `episodic` tier.
Flags: `--tag`, `--tier`, `--db`.

### Help reorganised by workflow

```
── CORE ──         boot ★, live-sync, explore, search, store, store-file, stats, status, serve
── MEMORY OPS ──   warmup, recent, recall, update, forget, export, import, clear
── MAINTENANCE ──  sleep, consolidate, consolidate-llm, decay, reset-counts
── AUTONOMOUS ──   task, dream ★, backlog-run ★, morning-report, approve/reject, log-prompt
── HIVE MIND ──    hive-server ★, hive-status
```

### Ramanujan scorer promoted to default

Synthetic benchmark shows 1.09× in-phase/anti-phase boost ratio and 100%
prefetch recall.  `TOTAL_RECALL_TEMPORAL` now defaults to `"ramanujan"`.
Use `TOTAL_RECALL_TEMPORAL=frecency` to restore the old exp-decay behaviour.

### Fixed
- `boot --no-explore` now also terminates the dream daemon on Ctrl+C

---

## v0.3.6 — File Ingestion + Export

> **tl;dr** — Ingest an entire codebase into memory with one command.
> Export and reimport the whole database as portable JSON.

### New: `total-recall store-file PATH`

```bash
total-recall store-file README.md                  # single file
total-recall store-file ./src --ext .py .md        # whole directory
total-recall store-file ./docs --chunk-size 800 --overlap 120
```

Chunks any UTF-8 file into overlapping segments with full source provenance
(`source_path`, `source_file`, `chunk_offset`) in each memory's metadata.

### New: export / import

```bash
total-recall export --output backup.json           # full database backup
total-recall import backup.json                    # restore (skips ≥90% cosine duplicates)
total-recall import backup.json --tier semantic    # override tier for all records
```

Add `--include-embeddings` to the export for lossless migration between machines.

### Python API

```python
with MemoryStore("agent.db") as mem:
    ids = mem.store_file("src/auth.py", tier="semantic")       # list[str]
    result = mem.store_directory("./src", extensions=[".py"])  # dict[path → list[id]]
    rows = mem.export_json(tier="semantic")
    mem.import_json("backup.json", skip_duplicates=True)
```

### MCP
`store_file` and `store_directory` added — 18 MCP tools total.

### Tests
18 new tests in `tests/test_store_file.py`.  **231 total, 0 failures.**

---

## v0.3.2 — Repo Map + CLI Polish

> **tl;dr** — `boot` now auto-builds a structured map of your codebase so
> agents orient themselves in ~2k tokens before searching.

```bash
total-recall boot .             # builds repo map automatically on startup
total-recall boot . --pagerank  # most-imported files ranked first (PageRank)
total-recall boot . --no-map    # skip map build
```

The MCP tool `get_repo_map` returns the cached outline; stale maps rebuild
on demand.  `search` gains `--rrf` (Reciprocal Rank Fusion — opt-in; cosine
stays the default after live testing showed rrf MRR=0.537 vs cosine MRR=0.664).

---

## v0.3.0 — Foundations

> **tl;dr** — Five owned interfaces, submodular MMR selector wired into
> `get_context`, Ramanujan temporal scorer, MCP telemetry.
> The architecture everything else builds on.

### Five owned interfaces (no third-party types in the public API)

| Interface | Default | Kill switch |
|---|---|---|
| `Segmenter` | `ParagraphSegmenter` | — |
| `Embedder` | `all-MiniLM-L6-v2` (neural) | `pip install "total-recall[trigram]"` |
| `Codec` | `Float16Codec` (2× compression) | — |
| `Index` | `HNSWIndex` (above 2k docs) | `TOTAL_RECALL_INDEX=bruteforce` |
| `Scorer` | `RamanujanTemporalPrior` _(default since v0.3.7)_ | `TOTAL_RECALL_TEMPORAL=off` |

### Submodular selector in `get_context`

`get_context("auth logic", budget=4000)` uses `LazyGreedySelector` to pick the
most diverse, highest-relevance set of memories that fits in the token budget —
not just the top-k by cosine score.  Decision-tagged memories get a 1.4× boost.

### Ramanujan temporal scorer

Detects integer-period access patterns and boosts in-phase memories.

```bash
TOTAL_RECALL_TEMPORAL=off      # disable — raw cosine only
TOTAL_RECALL_TEMPORAL=frecency # legacy exp-decay × access count
# default (ramanujan): 1.09× in-phase boost, 100% prefetch recall on synthetic data
```

### Bake-off decisions

| Decision | Result |
|---|---|
| Codec | float16 stays (best alt: 78.9% oracle recall@10, gate is ≥95%) |
| Embedder | MiniLM + L2-norm stays (code-corpus CoIR gate pending) |
| RRF | cosine default (BM25 fusion hurts structured queries; Δ=−0.127 MRR) |

**194 tests passing** (144 legacy + 46 interface/selector + 4 kill-switch).

---

## v0.2.x and earlier

_(not tracked in this file)_
