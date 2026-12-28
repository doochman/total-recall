# AGENTS.md: working on Total Recall

Read this first in every session. It says what this repository is, how to run it, the rules the product lives by, and the
traps that cost earlier sessions hours.

## What this repository is

Total Recall is **the control tower for a small team that works with coding agents**. Its job is short: **people decide,
agents do the work, the record proves it.** It keeps one backlog for every repository and agent, an inbox of what needs a
person ranked by what each answer frees, cards that are done only when their check passes, and a record of every decision.

It is a board for a team: the host invites people with a role (viewer, guest, maintainer, admin) and the boards each may
open (a "board" in the interface is a `project` in the data). Every call to the Explorer is checked against that.

It began as a memory library for agents. That library is still here (`store/`, `server.py`, the five interfaces), but it is
optional. Nothing in the tower depends on it, and its future is being decided (see `docs/research/MEMORY-ENGINE-SALVAGE.md`).

The vision, the evidence behind it, the target architecture and the roadmap are in **`tools/vision.html`** (served at `/vision`
by the Explorer). The agent contract is **`docs/HARNESS.md`**.

## Start every session with this

1. Work comes from the Total Recall backlog itself: project `total-recall` on the Hive (`http://127.0.0.1:8000`), board at
   `http://127.0.0.1:7331/board`. Use the `tr-harness` skill, or `scripts/tr next total-recall --tier <yours>`. Do not keep a
   list anywhere else.
2. Start with `tr start <card>` (its own worktree and branch, claimed, the context pack in `.tr/context.md`), or at least read
   `tr context <card>`: the card, the decisions it depends on, what its blockers handed in, related cards. Then its `vision` links. The pack opens with the board's own links (`tr links <project>`): its
   architecture page, target UI/UX, docs, README and deployed environments. Read the architecture before you change its shape.
3. Work in a git worktree on a branch (`tr/<card>` or `feat/...`), never in a checkout a service runs from: on the desk
   machine, `loopd` runs from the main checkout.
4. Run the checks below before you push. Never merge: a person merges, with **a merge commit, never a squash**.
5. Put evidence on the card (`tr note <card> --kind evidence "..."`) and say what is not proven.

## Layout

```
src/total_recall/
  hive_server.py        the Hive: REST API (cards, comments, attachments, decisions, inbox, groom, shelf, timers) and MCP
  task_ops.py           the one implementation of the task table: add, list, get, update (metadata merged key by key), clean_metadata
  task_inbox.py         the person on the loop: inbox ranking, the later shelf, the grooming queue, lens opinions
  task_schema.py        the card schema and the linter (Accept line, tiers, statuses)
  task_notes.py         the timeline: comments by kind (note, evidence, question, decision, handover, event, opinion)
  task_decisions.py     answering a decision card (options, recommended, "other" with text)
  task_files.py         attachments            task_clock.py  clock and named timers     task_report.py  the loop report
  task_draft.py         a card drafted from a sentence by a local model
  task_context.py       the context pack an agent reads before it starts a card (GET /api/tasks/{id}/context)
  task_prs.py           pull requests on cards and the merge queue; tools/pr_sync.py keeps them current from GitHub
  task_insights.py      decision wait, lead and cycle time, per agent (GET /api/insights)
  leaders.py            the leaderboard of a week, month or year: four measures in distinct cards, counted once and cut into charts (GET /api/leaderboard,
                        /leaderboard, tr leaders). RULES are the words the page shows: change the counting and the sentence together
  nightshift_state.py   reads the night shift's state folder for /nightshift and /api/nightshift
  people.py             who is calling the Explorer and what they may do: roles (CAPS), personal links (hash kept), the boards
                        each sees (sees), and _RULES, the capability every route needs (anything unlisted is admin-only)
  who.py                who is behind a write: person and AI from the token and headers (never from the body), the side table card_who,
                        who holds a card, and the refusal when another agent changes a held one
  bulk.py               many cards in one go: dry run, reason on each timeline, undo; saying whose cards an import brought in
  news.py               what changed on a board since a caller looked, from the ledger (table news_seen: where each caller stopped reading)
  similar.py            the cards that read like this text, on every board the caller sees (POST /api/tasks/similar). It shows; callers decide to stop
  proof.py              an AI closes a card only with proof on it, and the loose ends: cards whose status is probably not true any more
  merge_queue.py        every open pull request, from the snapshot pr_sync saves (GET /api/prs); the order is task_prs.queue
  task_join.py          joining a card into another that is the same work: what moves, what is refused, the undo (table task_joins)
  signin.py, signin_web.py   sign-in with a verified email (Google, GitHub, an emailed link): sessions, moving link-only people, the
                        sign-in pages. Off until configured (docs/HOSTING.md)
  board_settings.py     the board's own settings (its epics), in table board_settings next to the cards
  boards.py             boards a person creates (key board:<name> in board_settings): list, create, archive; who may
  llm.py                one way to ask a model: Ollama, OpenAI-compatible, Claude. PROVIDERS + for_person: a person's own key,
                        to fixed addresses only. Card drafting and grooming (task_draft.py) take an `ask` from either
  prompt_sign.py        HMAC on prompt cards: the Explorer signs, loopd runs only what verifies
  store/ server.py interfaces/ embedders.py live_sync.py repo_map.py ...   the optional memory library (below)
  __main__.py           the `total-recall` command (hive start, explore, serve, ...)
tools/
  memory_explorer.py    the Explorer (Starlette): serves board.html and vision.html (read on every request) and the routes the board
                        uses: /tasks, /inbox, /groom, /shelf, /people, /settings, /prompts, /ai/test, /loop, /backups.
                        BoardAccess works out who is calling, refuses what their role may not do and writes from other sites
  board.html            the board: Inbox (home), Board and Leaderboard views, the board switcher, the filter row, the drawer, Settings
                        (You, Team & access, AI model, Epics, Leaderboard, Loop, Backups, Links), phone layout. One file, no build step
  vision.html           the vision and architecture page
  loopd.py, loopd_page.html   the loop service and the phone page (unattended runs, prompts, limits)
  backlog_runner.py     small local models on `local` cards, done only when the card's accept_cmd passes
  seed_demo_board.py    a made-up backlog for demos and screenshots
  pr_sync.py            links PRs to cards (tr/<card> branch or "card <id>" in the text) and writes their state changes as events
  nightshift.py         the night shift: each repo's suites at its real main (nightshift.toml), the tower regress in rotation, red rerun once,
                        summary.json; nightshift_post.py files cards for new reds and closes them when green (docs/NIGHT-SHIFT.md)
  early_riser.py/.md    the capped agent at 04:00 that reads the night and writes the morning brief on the NIGHT SHIFT card
  dispatch.py           hands a card to the Copilot cloud agent through a GitHub issue (dry run unless --yes); pr_sync brings the PR back
  proposals/            decision proposals served at /proposals/<name>
scripts/tr              the backlog from a shell (stdlib only); `tr-board` on the desk machine links here
scripts/test.sh         tests in the Hive image          scripts/tr-backup   dated backups and a check
scripts/leave-desk      doctor and installer for the loop and remote-control services
skills/                 tr-harness (the work loop) and tr-groom (the agent on the loop); copy them to ~/.claude/skills/
docs/                   HARNESS.md, LEAVE-THE-DESK.md, SHARING-THE-BOARD.md, research/ (night shift, unattended work, memory salvage)
docker/Dockerfile       one image for the Hive and the Explorer. .dockerignore lets in only named files from tools/
```

## Run things

```bash
scripts/test.sh                       # board, Hive, sharing and runner suites in the Hive image (no Python setup)
scripts/test.sh tests/test_inbox.py   # one file
scripts/test.sh --host                # the runner's git tests in .venv-test on this machine

# exactly what CI runs (Python 3.12 shown; CI also runs 3.10, 3.11, 3.13):
docker run --rm -v "$PWD":/src:ro python:3.12-slim sh -c 'apt-get update -qq && apt-get install -y -qq git >/dev/null;
  cp -r /src /w && cd /w && pip install -q -e ".[dev,hive]" ruff && ruff check src/ tests/ tools/ benchmarks/ && pytest tests/ -q' | cat

# a board to look at, without touching the real one:
python tools/seed_demo_board.py /tmp/demo.db && total-recall explore --db /tmp/demo.db --port 7399
```

The real desk stack (Hive :8000, Explorer :7331, vision :5210) is a compose file in the host's platform folder, outside this
repository; its `.env` holds the board's secrets (`TR_PROMPT_KEY`, `TR_LOOPD_TOKEN`) and `BOARD_PUBLIC_URL`. After a merge to main: `docker compose build hive && docker compose up -d hive explorer`.
A board-only change can be tried live in seconds: `docker cp tools/board.html <board container>:/usr/local/lib/python3.15/tools/board.html`
(the file is read on every request; the container user cannot write there, so use `docker cp`, not `docker exec ... cat >`).

## Rules the product lives by

- **People decide.** Agents never take a `decide` card or a person step (`kind: you`), never answer a decision, never merge,
  deploy, spend money or message outsiders. A guest's "answer" is only a suggestion.
- **A decision is a choice.** Every decision is a card with `options` (key, label, detail), a `recommended` key and room for
  "something else". Never raise a decision as prose only.
- **Done is proven.** A card has an Accept line. Evidence goes on the timeline: what changed, the commit, the check output,
  and what is not proven. A local model's work is done only when `accept_cmd` passes.
- **The person's time is the scarce thing.** Anything that reaches the inbox must be worth a person's minutes. The inbox ranks
  by what an answer frees; do not add kinds of item to it without a reason on a card.
- **Grooming changes words, not work.** The agent on the loop (`skills/tr-groom`) refines text, priorities, lenses and opinions.
  It never changes code, status, decisions or another agent's claim, and every change says why on the timeline.
- **Nothing is lost.** The later shelf is reversible and never takes decisions, person steps or this sprint's cards; deletions
  of cards are a person's. Backups are dated and checked (`scripts/tr-backup`).
- **A command from the board runs only once a person has trusted it** (`tr trust`, a TTY and a typed yes). Never add a path
  that runs card text without that check.
- **Local first, closed by default.** One SQLite file. The board is the host's alone until the host invites someone. Nothing
  leaves the machine unless a person set it up.
- **The server decides who may do what.** Hiding a button is a courtesy; the refusal is in `people._RULES` and BoardAccess.
  A new Explorer route needs a rule there (else only admins reach it), and a test of each role in `tests/test_people.py`.
  A route about one card is checked against the boards the caller sees.
- **A person's AI key is theirs.** It lives in their browser and comes with the request that needs it (`X-TR-AI-*` headers).
  Never store it, log it, put it in an error message, or send it anywhere but `llm.PROVIDERS`' fixed addresses. Never let a
  caller choose an endpoint: that would point the server at the host's network.
- **Agents bring their own AI.** The board's model features are the only place a person's key is used. The loop and prompts
  run the host's Claude and are admin-only; a prompt runs only when its card's signature verifies.

## How code is written here

- **One implementation per concern.** Card logic lives in `task_*.py` modules that take a database path and use plain sqlite.
  The Hive and the Explorer both call them, so the board, the agents and `tr` see the same answer.
- **Writes in the Hive go through `wq.submit`** (one database thread). Reads use `wq.run_read`. Concurrent writes once broke the
  connection; do not open a second writer.
- **Refuse with a sentence, never a 500.** Bad input answers 422 (or 404, 409) with a message a person can act on.
- **Lists stay lists.** `task_ops.clean_metadata` normalises `blocked_by`, `vision` and `lenses`; add any new list field there.
  One card with a string where a list belongs once took the whole board down.
- **The board is one HTML file** with no build step and nothing from the network. After a change: check the script parses
  (`node -e` over the `<script>`), and look at it at 390 px and 1360 px, light and dark (Playwright against the demo board).
  A page error blanks the board, so every render path must survive an odd card. The phone menu is the header laid out as one
  list (`.top__row` and `.filters` become `display: contents`, items ordered by `order`): a new header item needs an order there.
  Nothing personal is written into the board: epics, links and providers come from the server.
- **Tests with every change.** The Hive test pattern is a `TestClient(make_hive_app(tmp_path/"hive.db"))` fixture (see
  `tests/test_inbox.py`). A bug fix comes with the test that would have caught it. The test count must not fall.
- **Every file the Dockerfile copies from `tools/` must be allowed in `.dockerignore`.** `tests/test_image_files.py` checks it.

## Commits and pull requests

```
feat: what a person can now do         fix: what was broken, and how it is fixed
docs: / test: / refactor: / bench:     a body that says why, and what was checked
```

Commit identity in this repository is set locally (`git config user.name/user.email`); do not change it. Every pull request
says what is in it, what was checked (commands and results), and what is not proven. Several open pull requests are landed
as one release branch that merges each with `--no-ff`. The merge queue is a card on the board, kept current by the
`merge-queue` skill.

## The memory library (optional)

Still tested, still importable, no longer the product. A pipeline of five protocols in `src/total_recall/interfaces/`
(Segmenter, Embedder, Codec, Index, Scorer + Selector) around `store/_impl.py` (hybrid search: embeddings plus FTS5 BM25,
fused by reciprocal rank; tiers; `sleep`). If you work on it:

- The schema changes only through `migrations/` (run by `migrate.py`).
- Do not remove `_code_tokenize()` from the FTS5 paths; it breaks cross-case code search silently.
- Guard third-party imports in the library modules with `try/except ImportError`; torch is an extra, never a default.
- Do not weaken the rule that a dream branch needs a person's approval.
- Read `docs/research/MEMORY-ENGINE-SALVAGE.md` before investing here: it lists what is worth keeping and what is dead weight.

## Traps on the desk machine

- Docker is a snap: pipe its output through `| cat`; `docker exec` needs `-i` to read a heredoc; it cannot mount `/tmp`
  (use a folder under `$HOME`); `docker cp` out to `/tmp` fails.
- A plain `docker compose build hive` reinstalls torch when `src/` changes and can take many minutes. Run it in the background.
- The Hive's `docker logs` start when its container was last recreated. Do not read them as all-time numbers.
- `scripts/test.sh` runs only the named suites by default; an older test in the folder starts a live-sync process that never ends.
- Claude remote control's `--spawn worktree` needs a git repository as its folder; `scripts/leave-desk` picks the mode.
- `loopd` runs from the main checkout and `systemctl --user restart` kills a running agent: check `pgrep -af "claude -p"` first.

<!-- total-recall:decisions:start -->
## Decisions taken (from Total Recall)

Generated by `tr compile-memory total-recall`; do not edit between the markers. Each line ends with the card id (`tr show <id>`).
Empty in a fresh clone: run `tr compile-memory total-recall` against your own Hive to fill it.

<!-- total-recall:decisions:end -->
