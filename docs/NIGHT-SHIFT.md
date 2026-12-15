# The night shift

A timer starts a small runner at 01:30. The runner tests each repository at its real `main`, reruns anything red once, and writes
the results as files. It files a card for each new red and closes the card when the thing is green again. At 04:00 an agent reads
the files, adds a suspect commit to each card, and writes one morning brief. Everything before the early riser uses no model and no
tokens.

Why, the measurements and the options considered: `docs/research/NIGHT-SHIFT.md` (the study) and `NIGHT-SHIFT-PROTOTYPE.md` (the
prototype's numbers). The proposal that was approved is `tools/proposals/night-shift.html`.

| Part | File |
|---|---|
| The runner | `tools/nightshift.py` (standard library only) |
| What it runs | your `~/.config/total-recall/nightshift.toml` (or `$TR_NIGHTSHIFT_CONFIG`); the repo's `nightshift.toml` is the example to copy |
| Cards and notes in the Hive | `tools/nightshift_post.py` |
| The early riser | `tools/early_riser.md` (the prompt), `tools/early_riser.py` (starts it) |
| Units and the doctor | `scripts/leave-desk` (`install-nightshift`, `doctor`) |
| Data for the board | `src/total_recall/nightshift_state.py`; `GET /nightshift` (Explorer), `GET /api/nightshift` (Hive) |

## What one night does

1. **Preflight.** Free disk (refuses the whole night below `min_free_gb`, 15), Docker answers, the Hive answers. Docker down blocks
   only the suites that need it.
2. **Each suite**, in the order of the file (cheapest first): a throwaway `git worktree add --detach` of the suite's `ref` after a
   non-prompting `git fetch`; the optional `setup`; the `command` under a timeout, in its own process group, its log written through a
   pipe (the snap docker client exits 1 when its stdout is a file); the result read by the suite's parser. A red suite is run once
   more. Red then green is **flaky** (reported, not carded); red then red is **red**.
3. **Files.** `<state>/<night>/summary.json` (schema `nightshift/1`), one `.log` per suite and attempt, the suite's `results.tsv` or
   `verify.json`, and `resources.json`.
4. **With `--post`**: cards, closes and one note in the Hive (below). A Hive that is down does not fail the night: the files are the
   record and `--post-only` can post them later.

State folder: `~/.local/state/total-recall/nightshift` (or `$TR_NIGHTSHIFT_DIR`; `--state-dir`). Night label: today's date.

### The suites, in order

The example file lists three, in the order a real night runs them, cheapest first:

| id | Repo and ref | Command | Parser | Notes |
|---|---|---|---|---|
| `tr-tests` | this repository, `origin/main` | `scripts/test.sh -rfE` | `pytest-summary` | Total Recall's own suite |
| `app-tests` | your application | `make test` | `exit-code` | any command whose exit code is the verdict |
| `app-regress` | your application | `bin/regress.sh` | `regress-tsv` | a long list run a part each night (rotation, below) |

Add a suite by adding a `[[suite]]` to your `nightshift.toml` (keys are listed in its header). `--only a,b` runs just those; `--dry-run`
prints the plan and runs nothing.

## Rotation of a long regress

A full regress of a line of 153 data products takes about 3.8 hours, a whole night on its own. So a suite with `rotate = { parts = 4 }` runs a
part of the product list each night: the `PRODUCTS` list of the Makefile (in its order) is cut into four consecutive chunks, and
chunk number `(night number mod 4)` runs, where the night number is the date's ordinal. Every product runs once every four nights.
On top of the slice, a product runs out of turn when:

- it **changed**: its last record is green at some SHA, and `git diff` between that SHA and tonight's shows a change under
  `products/<p>/` or `releases/<env>/<p>.json`; or
- it was **not green last time**: red, or started and never finished (a timeout).

The list goes to `bin/regress.sh` as `ONLY="..."`. A product with no record yet is covered by the slice. Each product's result and
SHA is kept in the suite's `products` field of `summary.json`; the rotation's reasoning is in `rotation` (`slice`, `changed` with a
reason each, `run`). The rerun of a red night runs only the products that failed. Changes outside a product (`bin/`, the Makefile,
the forge version) do **not** make every product run: they are caught by the slice within four nights, and by `make selftest` the same
night. If that is not enough, run `ONLY=` by hand or set `parts = 1` for a week.

The regress is not read-only. It starts a source container (its own, `fabric-source-pg-night`), seals releases into the write-once
store, and publishes into the running Aquifer. That is why it runs at night and only there (`NIGHT-SHIFT-PROTOTYPE.md`, section 4).

## Cards in the Hive

`--post` (or `--post-only [--night N]`; add `--dry-run` to print instead of write) does three things, in this order:

1. **Close.** An open card that carries `metadata.nightshift` is closed, with an event on its timeline, when every fingerprint on it
   is green tonight. "Green" means the thing ran and passed: a product that was not in tonight's rotation, a CC stage that did not run,
   or a suite that timed out or was blocked leaves the card open. **Only the runner closes these cards.** The agent that fixed the
   bug cannot, so the record is not the agent's word.
2. **Open.** For each red fingerprint without an open card: one card, from a template, no model. Title `Night red: <suite> <test>`,
   priority 5, badge `bug`, `model_tier: capable`, project from the suite, and
   `metadata.nightshift = {fingerprint, first_seen_night, nights_failing, sha, last_green}`. The description has What is wrong /
   Do / Accept / Not proven, the commits since the last green night, and a repro command (the suite's `repro`). A fingerprint that
   already has an open card gets a "Still red [night]" event instead, once a night. Five or fewer new reds are five cards; **more than
   five become one grouped card**. A blocked suite is one card (`<suite>|blocked`); a night the preflight refused is one card
   (`night|blocked`).
3. **Note.** One event on the standing **NIGHT SHIFT** card (kind `map`, project `total-recall`, created once if missing):
   `NIGHT <date>: <STATUS>`, a line per suite, the cards made, still red and closed, and how many known failures were not carded. Run
   twice in a night, it adds nothing the second time.

A fingerprint is `suite|stage-or-product|file|test`, never a line number or a timestamp, with parametrize ids stripped.
A person who closes a night card by hand while the thing is still red gets a new card the next night (the old one is closed, so
there is no open card for the fingerprint); `nights_failing` says how long it has been red.

## How to read a night

- **The board / the Explorer**: `GET /nightshift` (latest `summary.json`, the last 14 nights' status and totals, the early riser's
  record). The Hive answers the same at `GET /api/nightshift`.
- **The NIGHT SHIFT card** on the board: one event per night, and the morning brief under it.
- **`summary.json`**: night `status` is `green` (all suites green or flaky only), `red` (anything red, timed out or blocked),
  `blocked` (the preflight refused, or every suite was blocked) or `partial` (the window of `max_night_minutes`, 225, ran out and a
  suite was skipped). Each suite has a `status` (`green red flaky blocked timeout skipped`), `counts`, `sha`, `log`,
  `compared_to_last_green` (sha, night, new / still failing / fixed, and the commits in between) and `failures`, each with its
  `fingerprint`, `first_seen_night` and `nights_failing`. `flaky` lists what failed once and passed on the rerun. `tokens_used` is
  always 0 from the runner.
- **Exit code** of `tools/nightshift.py`: 0 green, 1 red, 3 blocked, 4 partial, 2 a bad config.
- **`scripts/leave-desk doctor`**: the two timers (installed, enabled) and the last night as green / red / blocked / missing. Red
  there means the shift is not running (no summary for last night) or was blocked; a red *night* is only amber, because that is a
  finding, not a fault.

## Known failures: host-only and quarantine

Both are reported and never carded, and they do not turn the night red. A suite whose only failures are known is `green` with a note,
and `counts.quarantined` carries the number.

- **Host-only** (`[[host_only]]` in `nightshift.toml`): failures that happen only on this machine. Each entry names the suite, a
  `match` (a substring of the failure id) and a **reason**. The file holds the 14 FLUX worker tests that fail under snap docker (the
  Command Center's run of 2026-12-12 shows them in `backend-tests` and `rls-flip`). A test that is not listed is carded as usual.
  Remove an entry when its cause is fixed.
- **Quarantine** (`<state>/quarantine.json`, schema `quarantine/1`): `{"entries": [{"fingerprint", "added", "expires", "card",
  "reason", "owner"}]}`. A quarantined test still runs and is reported. An entry **expires** on its `expires` date (14 days after
  `added` if none is given) and then counts again, so a quarantine cannot hide a bug for ever. **Nothing adds an entry by itself**:
  quarantine is a person's decision (the study suggests a card "quarantine this?" after three flaky nights in seven; that card is not
  built yet).

## The early riser

At 04:00 `tools/early_riser.py` waits (up to 90 minutes) for the night's `summary.json`, then starts an agent with the prompt in
`tools/early_riser.md`, **through loopd** as a prompt on project `total-recall` (capable tier). loopd owns the limits: 20 minutes and
3 USD (`LOOPD_PROMPT_MINUTES`, `LOOPD_PROMPT_BUDGET`; keep both at or under those), one run at a time, counted in the day's minutes.
If loopd is not answering, has no token file, or has a longer limit, it runs `claude -p` itself in `~/tr-ns-scratch/early-riser`
with `--max-budget-usd 3`, a 20-minute `timeout`, and a settings file that allows only Read, Glob, Grep, `tr-board` and read-only
`git -C ... log/show/diff/status`. Edit, Write, push, `gh`, `curl` and `docker` are refused.

The agent reads `summary.json` and only the logs it names, adds one "Suspect commit" event to each night card, re-ranks the card
whose branch carried the suspect commit to priority 5, and writes **one** comment `Morning brief <date>` (kind `handover`) on the
NIGHT SHIFT card: needs you, I re-ranked, what ran, changed since last green, known not new, not proven. At most 5 card changes. It
never pushes, merges, edits code, closes a night card or raises a decision. Its cost is loopd's run report, not the agent's claim.

It **refuses to start** with no `summary.json` for the night, or one whose schema is not `nightshift/1`. With `--alarm` (the timer
passes it), no summary after the wait files one top-priority card, `Night shift did not run <date>`, once per night.

`python3 tools/early_riser.py --print-prompt` shows the exact prompt; `--dry-run` says how it would start; `--via loopd|direct`.

## Install

```bash
scripts/leave-desk install-nightshift      # writes four units into ~/.config/systemd/user, enables nothing, prints the enable line
# try it by hand first (about 70 seconds, no tokens, nothing posted):
python3 tools/nightshift.py --only tr-tests tp-selftest --state-dir ~/tr-ns-scratch/state
python3 tools/nightshift.py --post-only --dry-run --state-dir ~/tr-ns-scratch/state     # what a post would do (the Hive is only read)
python3 tools/early_riser.py --night <night> --state-dir ~/tr-ns-scratch/state --print-prompt
# then, yourself:
systemctl --user enable --now total-recall-nightshift.timer total-recall-early-riser.timer
systemctl --user list-timers 'total-recall-*'
```

- The night service is `Type=oneshot` under `systemd-inhibit` (no idle sleep while it runs); exit 1 (red) and 4 (partial) count as
  results, 3 (blocked) as a failure. `Persistent=true` means a night missed because the machine was off runs at the next boot: if
  that is during the day, the regress will run while you work. Stop it with `systemctl --user stop total-recall-nightshift.service`.
- The first real night needs: `git fetch` to work from a systemd user service (SSH keys: if it cannot, the run uses the local ref and
  records `fetched: false`); `claude` signed in for the early riser; loopd's token file readable.
- **Show it on the board's container.** The Explorer (and the Hive) run in Docker and cannot see the state folder. In the platform
  compose file (`~/00-plenary/dustlabs/total-recall/platform/docker-compose.yml`), add to the `explorer` service (and `hive`, if
  `/api/nightshift` should answer):

  ```yaml
      volumes:
        - hive-data:/data
        - ${HOME}/.local/state/total-recall/nightshift:/data/nightshift:ro
      environment:
        TR_NIGHTSHIFT_DIR: /data/nightshift
  ```

  then `docker compose up -d explorer hive`. The folder must be under `$HOME` (snap docker cannot mount `/tmp`) and must exist
  (`scripts/leave-desk install-nightshift` creates it). Without the volume, `/nightshift` answers `available: false`, not an error.

## Traps

- `scripts/test.sh -rfE` is the right call: `-q` twice hides pytest's summary line, and the counts are lost.
- A shared `node_modules` symlink between worktrees gives false type errors in the Command Center; the suite installs its own.
- Snap docker: pipe through `| cat`; a worktree and the scratch folder must be under `$HOME`.
- The runner takes a lock (`<state>/lock`); a second run refuses to overlap. A run killed with SIGKILL leaves a worktree behind: the
  next run sweeps `~/tr-ns-scratch/wt`.
- Free disk: the runner refuses below 15 GB. One Docker build in the day can cross it. Prune the build cache.
- **Not proven yet**: a full night from a timer; the rotation's cost per product (chains may cost more than the 90 s average); the
  regress's effect on the live Aquifer over repeated nights; the early riser's real cost and brief quality (it has never run).
