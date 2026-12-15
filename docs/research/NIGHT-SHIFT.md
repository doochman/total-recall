# Night shift: a deterministic control arm for Total Recall

Research and design, 2026-12-13. Question from the owner: is a light Jenkins, run on a schedule that Total Recall can trigger, worth having? It would run the full regression at night with no tokens. It would leave results and logs for an "early riser" agent to read and re-plan from, before the human on the loop wakes up.

**Short answer.** Yes, the idea is worth it. The tool is not Jenkins. Use a small runner inside Total Recall (a Python script, `tools/nightshift.py`) started by a systemd user timer. Keep Jenkins for what it already does (CC's own CI). The value is the **contract**: a fixed schedule, a fixed result file, a fixed hand-off to an agent. The scheduler is the cheap part.

Facts marked (checked) were read on this machine on 2026-12-13. Facts marked (reported) come from web pages, linked at the end, and are blogs more than vendor docs.

---

## 1. Why have a control arm at all

Today the loop only learns what is broken when an agent happens to run a check, and an agent that runs a check has already spent tokens. Agents also grade their own work. A control arm is the opposite: the same commands every night, no model in the path, a pass or fail that means the same thing on Tuesday as on Monday.

| What it catches | Example from this estate |
|---|---|
| Drift on main after merges (two PRs each green alone, red together) | Main was red after merges: "main-is-red fix in CC #1318", "#1280 regression on main" (from memory notes) |
| Things laptops hide: slow or flaky tests, CPU-starved runs | "CI fails what laptops hide": CI runs on two vCPUs; `./verify` has `fe-flake` pinned to two cores |
| Rot in the data line with no code change (stale pins, expired images, upstream package changes) | tower-products `bin/regress.sh` with truth checks; Databricks lane waiting on old alerts |
| Agent damage: a `tr/` branch or the loop's local work breaking something unrelated | loopd pushes `tr/` branches; nobody runs the whole suite on each |
| Silent environment decay (disk full, docker snap, stale login) | Root disk at 92% today (checked: 51 GB free); 94% on 8 Dec |

| Property | Night shift | An agent running tests |
|---|---|---|
| Tokens | **Zero.** No model touches the run. | Pays to run and to read |
| Same question every time | Yes, a fixed command list | Drifts with the prompt |
| Can be gamed or "fixed" by the agent being judged | No, it runs on a clean checkout of a named commit | Yes |
| Trust | High: it is the same evidence CI would give | Medium |
| Cost | Electricity and disk | Minutes on the daily budget |

**Trust ladder fit.** The vision's ladder says an agent earns autonomy by evidence. The night shift is the evidence source nobody can argue with. A `tr/` branch that stays green on the nightly gets a rung up; one that breaks it gets pulled. Without it, the ladder is built on the agents' own word.

**What it will not do.** It does not find new bugs by itself, it does not judge UX, and it does not replace the PR check in GitHub. It only says: this commit, these commands, these results.

---

## 2. Facts about the machine and the suites

| Fact | Value | Source |
|---|---|---|
| CPU / RAM | 16 cores, 61 GB (about 27 GB free at test time) | checked, `nproc`, `free` |
| Disk | `/` 627 GB, 92% used, 51 GB free | checked, `df` |
| GPU | GTX 970 with 4 GB (too small for any useful coding model; local models run on CPU) | checked, `nvidia-smi` |
| Docker | snap. Cannot mount `/tmp`; output needs `| cat` | task brief |
| CC `./verify` | tiers quick / default / full / release. Full runs backend, frontend, API and Playwright e2e. About 40 to 60 minutes. Uses its own docker network and throwaway Postgres on tmpfs. | checked, `scripts/verify/README.md` |
| CC Jenkins | `Jenkinsfile-cc`, 2 hour timeout, `disableConcurrentBuilds`, calls `./verify` | checked |
| tower-products | `bin/regress.sh` writes `out/regress/<stamp>/results.tsv` and `summary.txt`; PASSES and PAUSE knobs for an overnight run; exits 0 only when every step passes | checked |
| total-recall | `scripts/test.sh` runs pytest in the Hive image | checked |
| Existing user units | `total-recall-loopd.service`, `total-recall-remote.service`, `repertoire-backup.timer` | checked, `~/.config/systemd/user` |
| Platform Jenkins | Profile-gated air-gapped Jenkins in `platform/docker-compose.yml`; not running | checked |
| Known host-only failures | FLUX worker tests under snap docker | task brief |

Two CC full runs plus tower-products regress plus TR tests, one after another, is a 2.5 to 3.5 hour night. That fits between 01:00 and 05:00. Running them in parallel on 16 cores is possible but makes timing-based tests flaky, which is the very thing the night shift must not be.

---

## 3. Options compared

| | **A. Jenkins (light)** | **B. systemd timer + small runner in TR** | **C. Woodpecker / Forgejo Actions** | **D. GitHub Actions self-hosted runner** | **E. Claude routines (cloud)** |
|---|---|---|---|---|---|
| Setup cost | Medium. Platform compose profile exists but is untested here. Plugins, credentials, a job per repo. | **Low.** One Python file, one `.service`, one `.timer`, a config file. Pattern already used (backup timer, loopd). | Medium to high. Needs a forge (Forgejo) or an OAuth link to GitHub, a server and an agent. | Medium. Runner install and a workflow file per repo; repos already on GitHub. | Low to set up, but wrong tool (below) |
| Resource use on one machine | Heaviest: JVM, reported 1 GB+ idle, plan 2 GB+ (reported) | **Near zero when idle**; the tests cost the same on any option | Light: Woodpecker about 100 MB server and 30 MB agent (reported); no measured figure found for the Forgejo runner | Light: runner is small; jobs cost the same | None on this machine |
| Determinism | High if the job is a plain shell step | **High:** a clean `git worktree` at a named SHA, fixed command list | High | High, but jobs are scheduled by GitHub (cron can be late or dropped under load) | **Low for this job.** It is an agent, needs tokens, runs in the cloud, cannot reach this machine's docker or Aquifer |
| Results format | Console log, JUnit via plugin, build page | **Whatever we choose: the JSON schema in section 6** plus JUnit passed through | Logs and status API | Logs, artifacts, check runs | Agent prose |
| How TR triggers it | HTTP to Jenkins with a token (crumb dance) | `systemctl --user start` or a file drop; loopd or `tr` can request an extra run | Webhook or API | `workflow_dispatch` via `gh` | Routine API trigger |
| How TR reads it | Poll Jenkins API, scrape | **Read files from a folder; no network, no auth** | Poll API | `gh run download` (needs network and token) | Read a PR or a comment |
| Failure modes | Controller down, plugin updates, disk growth from build history, air-gap image drift, one more password in the Dev Vault | Our own script bugs; machine asleep or off; two jobs overlapping (we control it) | A second service to keep alive; forge upgrade work | Runner offline; GitHub cron delay; runner has reach into a repo | Hourly minimum interval, caps, cannot touch local services, spends the subscription |
| Fits "no tokens at night" | Yes | **Yes** | Yes | Yes | **No** |
| Fits "TR owns the data" | Partly (logs live in Jenkins) | **Yes** | Partly | Partly | No |

(Routines: reported minimum interval is one hour, with reported caps of 100 scheduled runs per hour per account, and early guides list 5, 15 or 25 runs per day by plan. These sources disagree; read the live limits before relying on any number.)

**Other pieces considered.**

- **`act`** runs GitHub workflow files locally in Docker. Useful for reproducing a workflow by hand, not a scheduler. It adds snap-docker trouble. Skip.
- **Dagger / just / make** are command wrappers. `just` or `make` would be a fine place to hold the command list, but the repos already have their entry points (`./verify`, `bin/regress.sh`, `scripts/test.sh`). Use those; do not add a wrapper layer.
- **Jenkins for CC specifically.** CC's pipeline already calls `./verify`. Whether Jenkins runs or the timer runs, the same command executes. The night shift calls `./verify full` directly and gets the same truth.

### Recommendation

**Option B now. Revisit Woodpecker only if a second machine appears.**

1. The hard part of this idea is the hand-off, not the scheduler. B makes the hand-off a folder of files, which is the simplest thing an agent can read.
2. It adds no service. Jenkins would add a JVM, a plugin tree, a credential and an upgrade chore to a machine with 51 GB of free disk, for no benefit the timer does not give.
3. It keeps the "air-gapped, TR owns the record" rule: results live in TR's own state folder and ledger.
4. It is reversible. The runner is a thin shell around commands. If CC's team later wants Jenkins to do the same, the command list (`nightshift.toml`) is reusable.

Keep: Jenkins for CC's PR/CI job, if the owner uses it. Do not start the platform Jenkins profile for this.

---

## 4. Architecture

```
                      02:00 (timer)                                       05:30 (timer)                 07:00
  systemd --user  ──────────────┐                               ┌──────────────────────┐            ┌─────────────┐
  nightshift.timer              │                               │ EARLY RISER          │            │ owner's use │
  (Persistent=true)             ▼                               │ claude -p via loopd  │            │ inbox       │
                      ┌───────────────────┐                     │ minute cap, no push  │            │ (board "For │
                      │ tools/nightshift  │                     │ no merge             │            │  you", ntfy │
                      │  .py  (no model)  │                     └──────▲────────┬──────┘            │  one line)  │
                      └─┬──────┬───────┬──┘                            │        │                   └──────▲──────┘
          1 preflight   │      │       │ 3 write                       │ reads  │ writes                    │
   (disk, docker, net)  │      │       ▼                               │        ▼                           │
                        │      │  ~/.local/state/total-recall/         │   Hive (:8000)                     │
              2 for each│      │    nightshift/                        │   - cards: new / updated           │
   repo: clean worktree │      │      2026-12-14/                      │   - ledger events                  │
   at origin/main SHA   │      │        summary.json   ◄───────────────┘   - morning-brief card (kind note) │
                        │      │        <suite>.junit.xml                  - re-ranked priorities           │
                        ▼      │        <suite>.log                                                         │
   ┌───────────────────────┐   │        manifest.json                                                       │
   │ suite runners         │   │                                                                            │
   │ CC     ./verify full  │   │ 4 post (no model): POST ledger event "nightshift.run"                      │
   │ TP     bin/regress.sh │   └──► and one card per NEW red (deterministic text, template)  ───────────────┘
   │ TR     scripts/test.sh│        rerun-once of red items before judging flaky
   │ IM     (industry-models, when it has a check)
   └───────────────────────┘
```

### Components

| Component | What it is | Needs a model? |
|---|---|---|
| `nightshift.timer` and `.service` (user units) | Start the runner at 01:30 (config). `Persistent=true` so a missed run (machine off) runs when it wakes, within a window. | No |
| `tools/nightshift.py` | Reads `nightshift.toml` (suites, commands, timeouts, order, quarantine list). Makes a clean git worktree per repo at the fetched `origin/main` SHA. Runs each suite with a timeout. Parses output into JSON. Writes files. Posts to the Hive. | No |
| `nightshift.toml` | The list: repo path, command, timeout, parser (`junit`, `regress-tsv`, `exit-code`), whether to run twice if red. Lives in the repo and is reviewed like code. | No |
| State folder | `~/.local/state/total-recall/nightshift/<date>/`. Keep 14 days (same rule as the backups). | No |
| Ledger events | `nightshift.start`, `nightshift.suite`, `nightshift.end`, written through the Hive. | No |
| Cards (templated) | One card per new red suite or test, text from a template (section 8c). Dedup by `fingerprint`. | No |
| Early riser | A normal loopd run with a fixed recipe, started by a second timer at 05:30 (or by loopd's own schedule). Reads `summary.json`, not logs, unless it needs to. | **Yes**, minute cap |
| Morning brief | One card of kind `note`, project `total-recall`, plus the board panel. | Written by the early riser |
| Inbox at 07:00 | The existing "For you" list on the board and one ntfy line. | No |

### Data flow in order

1. **01:30 preflight.** Check free disk (stop below 15 GB), docker answers (`docker info | cat`), Hive answers, the CC test stack ports are free. If preflight fails, write a `summary.json` with `status: "blocked"` and the reason, and skip. A blocked night is a finding, not silence.
2. **01:35 to about 05:00 suites**, one at a time, cheapest first (TR tests, then tower-products, then CC `./verify full`). One at a time, to keep timing stable.
3. **Re-run once.** Any red suite or test is re-run alone once. Red then green is `flaky`. Red then red is `failed`.
4. **Write files, then post.** Files first (the record), Hive second (the notice). If the Hive is down, the files still exist and the early riser reads them.
5. **05:30 early riser** reads `summary.json` (a few KB), reads only the logs of failed items, and acts within its rules (section 7).
6. **07:00** the brief and cards are waiting. One notification line, no more.

---

## 5. Why a file hand-off and not an API

An agent can read a file cheaply and the file survives a crashed Hive. JSON gives the early riser structure; JUnit XML is kept as an extra for tools. Logs are kept for the cases where the summary is not enough. The early riser is told: **do not read a log longer than 200 lines unless the summary points at it.**

---

## 6. Result schema

`summary.json` (one per night). `schema` is versioned so the early riser can refuse a file it does not understand.

```json
{
  "schema": "nightshift/1",
  "night": "2026-12-14",
  "started": "2026-12-14T01:30:04Z",
  "finished": "2026-12-14T04:41:19Z",
  "host": "dustlabs-pc",
  "status": "red",
  "preflight": { "ok": true, "disk_free_gb": 51, "docker": true, "hive": true, "notes": [] },
  "totals": { "suites": 4, "green": 2, "red": 1, "flaky": 1, "skipped": 0, "blocked": 0 },
  "tokens_used": 0,
  "suites": [
    {
      "id": "cc-verify-full",
      "repo": "command_center",
      "sha": "9f3c2a1",
      "branch": "main",
      "command": "./verify full",
      "status": "red",
      "started": "2026-12-14T02:10:00Z",
      "seconds": 3120,
      "attempts": 2,
      "counts": { "passed": 8211, "failed": 2, "skipped": 14, "quarantined": 1 },
      "log": "cc-verify-full.log",
      "junit": "cc-verify-full.junit.xml",
      "compared_to_last_green": { "sha": "77ab01e", "night": "2026-12-12", "new_failures": 2, "still_failing": 0, "fixed": 0 },
      "failures": [
        {
          "id": "e2e/critical/flow.spec.ts::opens a product",
          "stage": "e2e-browser",
          "fingerprint": "cc-verify-full|e2e-browser|flow.spec.ts|opens a product",
          "result": "failed_twice",
          "first_seen_night": "2026-12-14",
          "nights_failing": 1,
          "message": "Timeout 30000ms exceeded waiting for selector [data-testid=product-card]",
          "log_range": { "file": "cc-verify-full.log", "from": 18211, "to": 18260 },
          "suspect_commits": ["a1b2c3d fix(ui): lazy-load product cards"],
          "known_host_only": false
        }
      ]
    },
    {
      "id": "tp-regress",
      "repo": "tower-products",
      "sha": "c0ffee1",
      "command": "bin/regress.sh",
      "status": "flaky",
      "seconds": 2400,
      "attempts": 2,
      "counts": { "passed": 612, "failed": 0, "skipped": 0, "quarantined": 0 },
      "log": "tp-regress.log",
      "results_tsv": "tp-regress.results.tsv",
      "failures": [],
      "flaky": [ { "id": "site_alarms:aquifer_prove", "fingerprint": "tp-regress|site_alarms|aquifer_prove", "note": "failed pass 1, passed on rerun" } ]
    }
  ],
  "quarantine": { "listed": 3, "expired": 0, "file": "quarantine.json" }
}
```

Rules for the schema:

| Field | Rule |
|---|---|
| `status` (night) | `green` (all suites green or flaky-only), `red` (any failed), `blocked` (preflight failed or a suite could not start), `partial` (ran out of time) |
| `status` (suite) | `green`, `red`, `flaky` (red then green on rerun), `blocked`, `timeout`, `skipped` |
| `fingerprint` | Stable text from suite, stage, file, name. Never contains a line number, a timestamp or an id. Used to dedupe cards. |
| `tokens_used` | Always 0 from the runner. The early riser writes its own cost into its brief. |
| `known_host_only` | True when the failure matches the listed host-only set (FLUX worker tests under snap docker). Reported, not carded. |
| `compared_to_last_green` | Computed by the runner from the previous `summary.json`. The agent never has to diff. |

`quarantine.json`:

```json
{ "schema": "quarantine/1", "entries": [
  { "fingerprint": "cc-verify-full|fe-test|ProductTable.test.tsx|sorts by name", "added": "2026-12-10",
    "expires": "2026-12-24", "card": "3b9f0c11", "reason": "fails 1 in 20 under 2 cores", "owner": "person" } ] }
```

Quarantined tests still run and are reported (`counts.quarantined`). They just do not turn the night red. An entry **expires in 14 days** and then counts again, so a quarantine cannot hide a bug forever.

---

## 7. Budgets and guards

| Guard | Setting | Why |
|---|---|---|
| Tokens at night | **Zero** from 01:30 until the early riser starts. Runner has no model client, no `claude` call. A test in `tests/test_nightshift.py` fails if the module imports an LLM client. | The whole point |
| Early riser minutes | 20 minutes, 3 USD (matches `LOOPD_PROMPT_MINUTES` / `LOOPD_PROMPT_BUDGET` defaults), counted in the daily minutes, one run only | Bounded cost; a loop that cannot run away |
| Early riser permissions | Read the state folder, read the Hive, write cards and comments, write the brief. **No `git push`, no merge, no deploy, no edits in repos.** It uses loopd's "local only" autonomy. | It plans; it does not fix |
| Never merges | Same rule as the loop today (branches and PRs only, never merge) | Decided on the board |
| Run window | Runner hard-stops everything at 05:15 with `status: partial` so the early riser always has a finished file at 05:30 | Predictable morning |
| Timeouts | Per suite (CC full 90 min, regress 90 min, TR 20 min); whole night 3.75 hours | A hang is a finding |
| Disk | Preflight stops below 15 GB free. After a run, prune docker build cache created by the run and logs older than 14 days. | Disk was 94% on 8 Dec, 92% today |
| Clean tree | Each suite runs in a throwaway `git worktree` at a named SHA from `origin/main`, never in the owner's working tree or `tr-work` | Work in progress cannot change a result |
| Concurrency | One lock file. A night run and a loopd window do not overlap by default (loopd checks the lock). | Timing-based tests stay honest |
| Credentials | None beyond what the suites already use locally. The runner holds no Hive secret (Hive has none today) and no GitHub token. Register anything new in the Dev Vault. | Standing rule |
| Flaky handling | Rerun once. Red then green is `flaky` and is counted in `flaky_nights` per fingerprint. Three flaky nights in seven makes a card "quarantine this?" for a person to approve. The runner never quarantines by itself. | Quarantine is a decision, not a reflex |
| Cards created | At most 5 new cards a night from the runner. More than 5 failures make one grouped card. | Flood protection |
| Silence alarm | If no `summary.json` exists by 05:30, the early riser's first act (or a plain shell check before it starts) is a "night shift did not run" card at top priority and an ntfy line | The worst failure is no news |

---

## 8. Mock-ups

### 8a. The night-shift panel on the board

```
┌─ NIGHT SHIFT ─────────────────────────────────────────── last run: tonight 01:30 → 04:41 ─┐
│  RED  ·  2 suites green  ·  1 flaky  ·  1 red        tokens: 0          ran on main @ 9f3c2a1 │
│                                                                                          │
│  Suite              Repo            Result    Time     vs last green        Card         │
│  ──────────────────────────────────────────────────────────────────────────────────────  │
│  CC verify full     command_center  RED       52 min   2 new failures       #a41c  ▸     │
│  tower regress      tower-products  FLAKY     40 min   1 flaky (rerun ok)   #  -   ▸     │
│  TR tests           total-recall    green     4 min    no change                   ▸     │
│  industry-models    industry-models green     6 min    no change                   ▸     │
│                                                                                          │
│  Last 14 nights   ▇▇▇▇▇▁▇▇▇▇▃▇▇▁   (▇ green  ▃ flaky only  ▁ red)                          │
│  Quarantine: 3 tests   next expiry: 2026-12-17      Host-only known failures: 2 (FLUX)   │
│                                                                                          │
│  [ Run again now ]  [ Open summary.json ]  [ Open morning brief ]  [ Edit quarantine ]   │
│  Early riser: ran 05:31, 7 min, 0.42 USD, 2 cards updated, 1 created                     │
└──────────────────────────────────────────────────────────────────────────────────────────┘
```

"Run again now" asks loopd to start the runner (never while a loop run is active; it queues).

### 8b. The morning brief (what the early riser writes at about 05:40)

```
MORNING BRIEF · Tuesday 2026-12-14 · written 05:38 by early-riser (7 min, 0.42 USD)
Night shift: RED. Two real failures in Command Center, one flaky test in tower-products.

NEEDS YOU (2)
  1. DECIDE a41c  Quarantine ProductTable "sorts by name"? Flaky 3 nights of 7.
                   Recommended: yes, 14 days, owner person. Options: quarantine / fix first / ignore.
  2. LOOK    8d02  PR #1342 (tr/e7aa) turned the night red. Both CC failures start in the commit
                   it brought. Recommend: do not merge until fixed.

I RE-RANKED
  - e7aa "lazy-load product cards"  priority 40 -> 5  (it caused the red; fix before new work)
  - 3 cards that depend on e7aa      marked blocked_by e7aa
  - Nothing else moved.

WHAT RAN
  CC verify full   RED    8211 passed, 2 failed (e2e flow.spec.ts), 14 skipped, 1 quarantined   52 min
  tower regress    FLAKY  site_alarms aquifer_prove failed once, passed on rerun                40 min
  TR tests         green  4 min          industry-models  green  6 min

CHANGED SINCE LAST GREEN (2026-12-12 77ab01e -> 9f3c2a1): 6 commits, 2 PRs
KNOWN, NOT NEW: FLUX worker tests under snap docker (2). Not carded.

TODAY'S SUGGESTED FIRST HOUR (loop away mode would pick this order)
  e7aa fix (capable, 20 min) -> then sprint cards as before.

Not proven: I read the logs of the two failing tests only. I did not run anything.
Source: ~/.local/state/total-recall/nightshift/2026-12-14/summary.json
```

### 8c. A failure card the early riser files

```
TITLE     Night red: CC e2e "opens a product" times out (new since 77ab01e)
PROJECT   command-center        PRIORITY 5          STATUS todo
METADATA  model_tier: capable   size: S   badge: bug   blocked_by: []
          nightshift: { fingerprint: "cc-verify-full|e2e-browser|flow.spec.ts|opens a product",
                        first_seen_night: "2026-12-14", nights_failing: 1,
                        sha: "9f3c2a1", last_green: "77ab01e" }

What is wrong
  Night shift 2026-12-14, ./verify full on main @ 9f3c2a1. Failed twice (rerun did not help).
  Timeout 30000ms exceeded waiting for [data-testid=product-card].
  Passed on 2026-12-12 @ 77ab01e. Between them: 6 commits. Suspect: a1b2c3d "fix(ui): lazy-load
  product cards" (PR #1342, branch tr/e7aa). Evidence: summary.json, log lines 18211-18260 (attached).

Do
  1. Reproduce: ./verify --only e2e-browser --pytest ''   (or: cd frontend && npx playwright test flow.spec.ts)
  2. Fix, or revert a1b2c3d if the lazy load cannot be made to wait for data.
  3. Do not quarantine this test; it failed twice in a row, so it is not flaky.

Accept
  ./verify --only e2e-browser passes, and tomorrow's night summary shows this fingerprint as fixed.
  (accept_cmd: ./verify --only e2e-browser)

Not proven
  I did not reproduce it by hand. I did not read other logs. The suspect commit is a guess from timing.
```

The runner can write the "What is wrong" block itself from the template. The early riser only adds the suspect commit and the sentence on whether to revert. That keeps the cheap part deterministic.

---

## 9. How the ledger and cards fit

| Event | Written by | Content |
|---|---|---|
| `nightshift.start` | runner | night, SHAs per repo |
| `nightshift.suite` | runner | suite id, status, seconds, counts, summary path |
| `nightshift.end` | runner | totals, status |
| `nightshift.brief` | early riser | brief card id, cards touched, minutes, USD |
| `nightshift.card` | runner or early riser | card id, fingerprint, new/updated/closed |

Closing rule: a card with a `nightshift.fingerprint` is closed **only by the runner**, the first night that fingerprint is green on the same suite. The agent that fixes it cannot close it. That gives the trust ladder a record that is not the agent's word. (This is a proposal. The exact ledger API was not read; the Hive comment API in `docs/HARNESS.md` is enough to start with.)

---

## 10. Build plan

| Phase | What | Acceptance check |
|---|---|---|
| 0. Decide | The owner picks: start time, which suites, whether the owner's own machine may run for 3.5 hours at night, and the 3 USD / 20 minute early riser cap. One decision card, options plus recommendation. | Card answered |
| 1. Runner skeleton (1 day) | `tools/nightshift.py` + `nightshift.toml`; worktree per repo; run TR tests only; write `summary.json`; unit tests with a fake suite (pass, fail, flaky, timeout, hang, preflight fail). | `scripts/test.sh --host tests/test_nightshift.py` green; running it by hand writes a valid `summary.json` against a schema test |
| 2. Add tower-products and CC | Parsers for `results.tsv` and `./verify` output (JUnit if `verify` leaves it; else exit code per stage from `.verify/last/report.md`). Rerun-once logic. Host-only list. | One manual night: both suites in the file, a deliberately broken test shows `red` and a deliberately flaky one shows `flaky` |
| 3. Timer | `scripts/nightshift install` writes `~/.config/systemd/user/total-recall-nightshift.{service,timer}`, `Persistent=true`, lock file. Add a line to `scripts/leave-desk doctor`. | `systemctl --user list-timers` shows it; doctor shows "last night: green, age 9 h"; a missed night runs on wake |
| 4. Hive hookup | Ledger events, templated cards with fingerprints, dedupe, 5-card cap, auto-close on green. | Break a test on a scratch branch, run, see one card; run again, still one card; fix it, run, card closes |
| 5. Board panel | Night-shift panel (mock 8a) in the board; "run again now" through loopd. | Panel matches the file; button refused while a run holds the lock |
| 6. Early riser | Fixed recipe in loopd (read-only repos, Hive write), timer 05:30, 20 minute cap, brief card (mock 8b). Silence alarm. | Run it against last night's file, then against a seeded red night; it files the card, re-ranks, writes the brief and stops on the cap when told a lower cap |
| 7. Two weeks of watching | Do nothing new. Count: nights run, nights red, false alarms, flaky rate, early riser cost per morning. | Decision card: keep, change times, or add Jenkins/Woodpecker only if a real gap shows |

Phases 1 to 3 give the zero-token value on their own. Phases 4 to 6 add the agent.

---

## 11. Risks

| Risk | What to do |
|---|---|
| The machine sleeps or is off at 01:30 | `Persistent=true`, and `scripts/leave-desk doctor` already checks linger and power. Disable suspend overnight (YOU card on the board). A missed night is shown on the panel. |
| A 3.5 hour run fights the owner's own late-night use | Window is 01:30 to 05:15; the lock is shown on the board; "pause tonight" in the panel. |
| Snap docker cannot mount `/tmp` | The runner uses worktrees under `~/.local/state/...` (home, which snap docker can reach). Parse output through files, not `| grep -q` (it kills commands, noted in `regress.sh`). |
| `./verify full` leaves containers | Preflight and post-step run `./verify clean`; check no containers are left. |
| Early riser re-ranks badly | It may change priority and add `blocked_by`; it may not close, delete or change an Accept line. Every change is a ledger event and a line in the brief, so the owner can undo it. |
| Noise trains the owner to ignore it | One brief a day, a 5-card cap, flaky does not card until it repeats. |

---

## 12. Not proven

- No Woodpecker, Forgejo or Jenkins resource number was measured here. The figures above are from blogs.
- The cost of the early riser (minutes and USD) is an estimate. Reading a small JSON and two logs should be a few minutes; it has not been run.
- Whether `./verify full` can run unattended at 02:00 without anyone present was not tried. It has been run by hand for 40 to 60 minutes.
- Whether a CC full run, tower regress and TR tests fit in 3.5 hours back to back was not measured as a chain.
- Whether `./verify` leaves JUnit XML or only a text report was not checked. The parser may have to read `.verify/last/report.md` instead.
- The Hive ledger API shape for `nightshift.*` events is assumed, not read.
- Claude routines' live limits conflict across sources; they were not checked against the official page.
- Host-only failures (FLUX worker under snap docker) are assumed to fail the same every night; a real list has to be taken from the first run.
- industry-models has no known regression command yet. It is listed but may be "skipped" until it has one.

## Sources

- Claude Code routines, scheduling and limits (blogs; they disagree on caps): [chaseai.io](https://chaseai.io/blog/claude-code-routines-scheduled-tasks), [fastero.com](https://fastero.com/blog/claude-code-routines), [agentsroom.dev](https://agentsroom.dev/blog/claude-code-routines-cloud-vs-local-scheduled-tasks), [alexdunlop.com](https://www.alexdunlop.com/writing/claude-code-scheduled-tasks)
- Woodpecker, Forgejo and Jenkins footprints: [bitdoze.com](https://www.bitdoze.com/forgejo-woodpecker-ci-cicd/), [kokil.com.np](https://kokil.com.np/blog/woodpecker-ci-lightweight-self-hosted-ci), [hackceleration.com](https://hackceleration.com/labs/alternatives/github-actions-alternatives)
- `claude -p` in CI and GitHub Actions: [agentscamp.com](https://agentscamp.com/guides/advanced/claude-code-ci-github-actions), [neurals.ca](https://neurals.ca/tech/claude/headless-ci/)
