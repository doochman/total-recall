# Night shift: prototype and measurements

2026-12-13. Companion to `NIGHT-SHIFT.md` (the study; it lives in `wt-tr-loop`). Everything below was **run on this machine today**, in throwaway git worktrees, with `tools/nightshift.py` from branch `feat/evidence-for-decisions`. Nothing was installed (no systemd unit, no timer), nothing was posted to the Hive, no running service or container was touched. Raw state from the runs was in `~/tr-ns-scratch/state/` and has been deleted; the numbers are copied here.

## 1. What was built

| File | What |
|---|---|
| `tools/nightshift.py` | Stdlib-only runner (Python 3.11+ for `tomllib`; the box has 3.14). No model client; a test fails if one is imported. |
| `nightshift.toml` | Suites: `tr-tests`, `tp-selftest` (enabled), `tp-regress`, `cc-verify-full` (written, **disabled**, reasons in sections 4 and 5). |
| `tests/test_nightshift.py` | 26 tests, about 5 s, no real repos (tiny git repos made in `tmp_path`). Run: `.venv-test/bin/python -m pytest -q tests/test_nightshift.py`. |

What the runner does: preflight (free disk with a minimum, `docker info`, Hive `/health`) -> per suite a `git worktree add --detach` at the suite's `ref` after a non-prompting `git fetch` (falls back to the local ref and records that) -> optional `setup` command -> the command under a timeout, in its own process group, log written through a pipe -> counts from the parser -> one rerun if red (red then green = `flaky`, red then red = `red`, timeout = `timeout` and is not rerun) -> worktree removed. Writes `<state>/<night>/summary.json` (`nightshift/1`), `<suite>.log`, `<suite>.rerun.log`, `<suite>.setup.log`, `resources.json`. Flags: `--only`, `--dry-run`, `--no-fetch`, `--night`, `--config`, `--state-dir`, `--post`. `--post` exists as code (cards via `POST /api/tasks`, at most 5 red cards then one grouped card, plus one note card) and was **never used**; the dry run prints the cards it would write. A lock file refuses overlapping nights. A leftover worktree from a killed run is swept at the next start. `max_night_minutes` shortens later suites and marks the night `partial`.

Schema decisions (differences from the study, all small):
- `resources.json` is a **separate file** beside `summary.json`, so `summary.json` stays exactly `nightshift/1`. It holds wall seconds, CPU seconds, RAM and load per attempt and per setup.
- Not produced (could not be measured by the runner): `suspect_commits`, `known_host_only`, `quarantine` block and `quarantine.json`, `stage` in failures, `first_seen_night` and `nights_failing`, `log_range`. `compared_to_last_green` only fills `sha`, `night`, `new_failures` (`still_failing` and `fixed` are always 0 until fingerprints are compared across nights).
- Night `status`: a flaky-only night is `green` (study rule). `blocked` suites make the night `red` unless every suite is blocked.
- `tokens_used` is always 0.

## 2. Measurements

Machine: 16 CPUs, 61 GB RAM, load average 7 to 16 during the runs (other work was running: two CC environments, Aquifer stacks, agents). So all times are **loaded-machine** times. At 01:30 the load will be lower.

| Run | Command | Result | Wall | Notes |
|---|---|---|---|---|
| Hive tests, wrong ref | `nightshift.py --only tr-tests` (ref `origin/main`) | green, 193 tests | 19.3 s | **Tested a 5-day-old tree**, see section 3 |
| Hive tests, right ref | `nightshift.py --only tr-tests` (ref `github/main`, sha 9e51e44a) | green, **278 passed, 15 skipped** | 28.1 s (pytest itself: 18.6 s) | fetch 4 to 10 s; `/usr/bin/time -v` of the runner: 29.1 s wall, 49 MB RSS, 2% CPU (the work is inside Docker) |
| Tower selftest | `nightshift.py --only tp-selftest` (`make selftest`, sha 51e80835) | green | 50.6 s, again 45.2 s | 37.3 CPU-s, 0.74 cores average, runner RSS 48 MB |
| Both, one night | `nightshift.py --only tr-tests tp-selftest` | green | whole night 70 s | summary below |
| CC cheap stages, shared `node_modules` symlink | `./verify --only guardrails,fe-lint,fe-types --fresh` | red: 23 type errors, guardrail | 53.9 s | typecheck against the *wrong* component library; do not do this |
| CC cheap stages, real setup | setup `npm ci --prefer-offline` x2 + `npm run build --prefix component-libraby`, then the same command | **typecheck green**, lint green (0 errors, 141 warnings), guardrail **red** | setup 31.6 s (of which lib build 22.5 s), stages 55.3 s | stage times: guardrails 21 s, fe-lint 35 s, fe-types 54 s (parallel); 138 CPU-s, 2.5 cores average; RAM +2.1 GB; load peak 15.6 |
| CC `./verify --help`, `./verify list` | | | 0.155 s, 0.133 s | |
| Flaky demo (real worktree, fake command) | fails once, passes on rerun | `flaky` | 0 s | in summary below |
| Timeout demo | `sleep 60` with `timeout = 5` | `timeout`, 5.0 s, process group killed | 5.0 s | child processes of the command are killed too (unit test) |

Disk gate: free space was **20.6 to 20.8 GB** today. With the proposed 15 GB minimum the preflight **passes today with 5.6 GB of headroom**. With the study's wording "stops below 15 GB" that is a thin margin: one `docker build`, or a CC `npm ci` plus a toolbox pull, would cross it. A 20 GB minimum would block tonight.

CPU measurement caveat: `getrusage(RUSAGE_CHILDREN)` does not see work done by the Docker daemon. `tr-tests` shows 0.1 CPU-s although it used a container for 18 s. Only the machine-wide load and RAM samples see containers, and on this busy machine the baseline RAM (29 GB used) hides small suites (rise 0.2 to 0.3 GB). Per-suite CPU and RAM for Docker suites needs `docker stats` or cgroup accounting; not built.

### A real summary.json (two suites, run `2026-12-13-h`)

```json
{
 "schema": "nightshift/1", "night": "2026-12-13-h",
 "started": "2026-12-13T09:16:31Z", "finished": "2026-12-13T09:17:41Z", "host": "dustlabs", "status": "green",
 "preflight": { "ok": true, "disk_free_gb": 20.6, "docker": true, "hive": true, "notes": [] },
 "totals": { "suites": 2, "green": 2, "red": 0, "flaky": 0, "skipped": 0, "blocked": 0 },
 "tokens_used": 0,
 "suites": [
  { "id": "tr-tests", "repo": "total-recall", "command": "scripts/test.sh -rfE", "status": "green",
    "started": "2026-12-13T09:16:31Z", "seconds": 22.8, "attempts": 1, "sha": "9e51e44a", "branch": "main", "fetched": true,
    "log": "tr-tests.log", "counts": { "passed": 278, "failed": 0, "skipped": 15, "quarantined": 0 }, "failures": [],
    "compared_to_last_green": { "sha": "9e51e44a", "night": "2026-12-13-c", "new_failures": 0, "still_failing": 0, "fixed": 0 } },
  { "id": "tp-selftest", "repo": "tower-products", "command": "make selftest", "status": "green",
    "started": "2026-12-13T09:16:55Z", "seconds": 45.2, "attempts": 1, "sha": "51e80835", "branch": "main", "fetched": true,
    "log": "tp-selftest.log", "failures": [],
    "compared_to_last_green": { "sha": "51e80835", "night": "2026-12-13-d", "new_failures": 0, "still_failing": 0, "fixed": 0 } }
 ]
}
```

A flaky entry from the demo run (night status stayed `green` for a flaky-only suite; the other suite in that run timed out, so the night was `red`):

```json
{ "id": "demo-flaky", "status": "flaky", "attempts": 2, "sha": "9e51e44a", "counts": { "passed": 1, "failed": 0, "skipped": 0, "quarantined": 0 },
  "failures": [], "flaky": [ { "id": "tests/test_x.py::test_race[2]", "fingerprint": "demo-flaky|tests/test_x.py|test_race", "note": "failed pass 1, passed on rerun" } ] }
```

## 3. What failed or surprised, and why

1. **`origin/main` is the wrong ref for total-recall.** In the Hive repo `origin` is a NAS mirror on the local network, and its `main` is `52221ca` from **2026-12-08**. The real main is `github/main` (`9e51e44`, 2026-12-13, 69 commits ahead). A night shift at `origin/main` tests a tree five days old and says green. `nightshift.toml` now has `ref` per suite (`github/main` for `tr-tests`). Each repo needs its truth ref chosen by a person; check it in `nightshift.toml` review. The same question applies to every repo: tower-products and command_center `origin` is GitHub (`Agenticstiger/...`) and fetched without prompts here.
2. **The summary line was hidden.** `pyproject.toml` has `addopts = "-q"` and `scripts/test.sh` adds `-q` again; `-qq` prints no `N passed in X s`, so no counts were parsed (first run: status green, no `counts`). Fix: `scripts/test.sh -rfE` (any argument without `tests/` makes the script prepend its default suite list and drop its own `-q`). With that, the parser reads `278 passed, 15 skipped`.
3. **An older `scripts/test.sh` hangs.** The `origin/main` copy of the script (NAS, 2026-12-08) has no default suite list; with an argument it ran pytest over the whole `tests/` folder and one test started a `live_sync` process that never exits (the script comment on current main describes exactly this). I stopped it after 4 minutes. This is the case where the night shift must never wait for ever: the 1200 s timeout and the process-group kill are what stop it. It also left a worktree and a Docker container behind because I stopped the runner from outside, which is why the runner now sweeps stale worktrees at start and kills its command group on SIGTERM/Ctrl-C. A container started by `docker run --rm` keeps running when the snap client is killed with SIGKILL; I removed it with `docker kill <id>` (it mounted my scratch worktree, so it was mine).
4. **Snap docker and log files.** `docker` exits 1 silently if its stdout is a regular file. The runner always reads the child's output through a pipe and writes the log itself (a unit test checks `test -p /proc/self/fd/1`).
5. **A shared `node_modules` symlink lies.** Pointing a worktree at the main checkout's `node_modules` gave 23 type errors that vanished with a real `npm ci` (frontend resolves `@fluid/components` to a directory on disk; the symlink resolved it to the *other* checkout's library). Each worktree needs its own install; the npm cache made it fast (see section 5).
6. **The Command Center guardrail is red on a clean `origin/main`** (`3d79795`, PR #1335 merge): `tools/check_product_claims.py` reports a claim string "absent" (`FLUID Fabric Ecosystem · Sovereignty Without Soil · ...`). The main checkout has **uncommitted edits to `vision/*.html`**, so the likely cause is a fix that is in the owner's working tree but not committed. Not verified. This is the control arm doing its job: it sees main, not the working tree. Its first night would be red.
7. `make selftest` hides the unittest summary (`| tail -3`), so `tp-selftest` has an exit code and no test count. A direct `python3 -m unittest discover -s tests` with a `unittest` parser would give counts. Not built.
8. `./verify` has its own `summary.json` per run (`.verify/runs/<id>/summary.json`, stages with status, seconds, summary, failures). The runner has no parser for it (the four named parsers only), so a red CC run reports `red with exit code 1 and no parsable failure lines`. A fifth parser, `verify-summary`, is the obvious next step (about 30 lines).

## 4. tower-products `bin/regress.sh`: not run, and why

Read: `bin/regress.sh` and the `Makefile`. It is **not read-only** for anything outside a worktree, even with `ONLY=<one product>`:

- `make source-up` starts a **Docker container** `fabric-source-pg-battery` on `127.0.0.1:19937` (`sources/battery/up.sh`). It is not running now, but it is a shared name and port with a lease lock in `~/.cache/fabric-source-lease*.lock` keyed by the checkout path; a worktree has a different path, so it **waits up to 1 hour** for another checkout's lease (45-minute stale rule). A parallel builder is expected to set `SOURCE_NAME`/`SOURCE_PORT` (the `tp-regress` entry does: `fabric-source-pg-night`, `19947`).
- `make release` seals the product into the **write-once, Object-Locked MinIO store** (`fabric-minio`, running, `s3://fabric-releases/gold/<product>/`, creds from `~/.config/fabric-store.env`). Those objects cannot be deleted. Every night would add releases there (a new directory each time, `REL` = commit + epoch seconds).
- `make aquifer` (`aquifer-iceberg` step, when `aquifer-fabric` is up, and it is) **publishes into the running Iceberg/Trino** stack that the hot-build Command Center reads. `event-proof` starts a clone stream on the running Redpanda.
- `registry` step posts to the running Schema Registry (`:18081`) for topic products.
- `deploy-dev` writes receipts; `DATABRICKS` unset means no Databricks step (fine), but the other three are live-service writes.

Decision: **not run**. Instead `make selftest` (no forge, no docker) was run as `tp-selftest`.

Duration, from the line's own history (`out/regress/*/results.tsv`, `wt-tower-report`): the last two 46-product runs took **4132 s and 4417 s** (445 steps, 2 and 7 failures), about **90 s per product**, of which `aquifer-iceberg` 897 s, `deploy-dev` 705 s, `ship-dev` 602 s, `reseal-same-digest` 577 s over 46 products. The Makefile lists **153 products** now (README says 167). Linear extrapolation: 153 x 90 s = **about 13,700 s = 3.8 hours**, and 167 products 4.2 hours. That is **more than the study's 90-minute regress timeout and as long as the whole 3.75-hour night**. A nightly full regress is not possible as one sequential suite; options are a rotating third of the products per night (`ONLY=`), or `PASSES=1` with the Aquifer lane off (`aquifer-iceberg` is 22% of time), or parallel sources. That choice is for the owner, and it needs a source/store/Aquifer isolation decision before any of it runs at night.

## 5. Command Center `./verify full` at 02:00: what it needs

Read: `./verify`, `scripts/verify/verify.py` (1619 lines), `scripts/verify/README.md`. Run: `--help`, `list`, and the three cheap stages above. **Not run:** `full`.

Unattended at 02:00?
- **No TTY needed.** Live status redraws only on a TTY; otherwise one line per finished stage. No `input()`, no `getpass`, no prompts in `verify.py`. Exit code is non-zero on any failure.
- **No interactive auth.** Stages use random per-run credentials on a tmpfs Postgres in its own Docker network. A missing tool is a `skip`, not a prompt (`gitleaks` is not installed here, so the secret scan is skipped).
- **Ports.** Postgres and Redis are on a private Docker network. The scratch backend and the Playwright dev server use `free_port()` (random free ports, `verify.py` lines ~276, 966, 1088). They do **not** use `:5300/:8001` (hot build) or `:5200/:8010` (deployed). No collision with the two running CC environments. Containers carry the label `cc-verify` and cleanup only removes this checkout's.
- **Disk preflight:** the stage `preflight` itself fails below **10 GB** free (`verify.py` line ~417). Today's 20.6 GB passes.
- **Network at night:** the `infra` stage refreshes `requirements-dev.txt` into the `cc-mesh-pydeps` volume; if offline but the volume already works it passes with a note. `npm ci --prefer-offline` worked from the local npm cache (2.3 GB in `~/.npm`).

What a fresh worktree needs first (measured): `npm ci --prefer-offline --prefix component-libraby` + `npm run build --prefix component-libraby` + `npm ci --prefer-offline --prefix fluid_command_center`. **31.6 s total** from a warm cache (lib build 22.5 s), about 750 MB on disk per worktree (388 MB + 358 MB `node_modules` in the main checkout). Also needed and present: image `fluid-backend:latest` (2.04 GB), volume `cc-mesh-pydeps`, Playwright browser (`~/.cache/ms-playwright/chromium_headless_shell-1217` is there; `verify.py` looks for a `chromium-*` folder and otherwise lets Playwright choose its own).

Duration, from `.verify/runs/*/summary.json` of earlier runs on this machine (each number is a measured stage time):

| Run | Tier | Wall | Notable stages |
|---|---|---|---|
| `wt-cc-train` 2026-12-12 14:13 | **full** | **2645 s (44 min)** | pyright 220, fe-test 344 (4 failed), backend-tests 862 (14 failed), rls-flip 1120 (14 failed), e2e-api 62, **e2e-browser 2300 s, hit its timeout at spec 265 of 313 and produced no report** |
| `wt-cc-train` 2026-12-12 14:57 | default + e2e | 1356 s | e2e-browser 1313 (failed) |
| `command_center` 2026-11-29 | default | 661 s | backend-tests 493, rls-flip 240 |
| `wt-all` 2026-12-08 | quick | 228 s | |
| `wt-lab-front` 2026-12-10 | quick | 263 s | |

Estimate: a full run that **completes** is about **50 to 60 minutes** (the 2645 s run plus the browser's missing 48 specs, about 400 s more, stages overlap), more with the rerun-once rule, and the study's 90-minute CC timeout is fine. Known red under load: 14 FLUX-worker tests fail on this host (`test_flux_worker_*`, snap docker / NNP; the memory notes say the same), 3 to 4 frontend tests failed under load. Without a `known_host_only` list the night would be red every night for reasons already known. `verify.py` has its own `known-failures.txt`.

**What CC needs before it is a suite** (three items): (1) a `verify-summary` parser (section 3, item 8); (2) per-worktree install as the `setup` line (31.6 s, 750 MB) and the main checkout's guardrail fixed (section 3, item 6); (3) a decision on the 14 host-only FLUX-worker failures (list them as `known_host_only`, or run the night's CC suite with `--skip` for them).

## 6. A corrected time budget for a night

Study: 01:30 start, hard stop 05:15, TR 20 min, regress 90 min, CC 90 min. Measured:

| Suite | Measured or estimated | Source | Fits the study's budget? |
|---|---|---|---|
| tr-tests (Hive) | **28 s** run, about 40 s with fetch and worktree | run c, h | yes, by 30x. The 20-minute timeout is generous; 5 minutes is enough |
| tp-selftest | **45 to 51 s** | runs d, h | yes |
| CC cheap stages (quick tier) | setup 32 s + 55 s for lint/types/guardrail; full quick tier 228 to 263 s | runs f, g; `.verify` history | yes |
| CC `verify full` | **44 min measured with a timed-out browser stage; 50 to 60 min if it completes** | `wt-cc-train` run | yes inside 90 min |
| tower-products `regress` | **about 3.8 hours** for 153 products, linear from 4132 s / 46 | `out/regress` history | **no** |
| Preflight, worktrees, rerun of red CC | 2 min; a rerun of CC is another 50 to 60 min | | |

Sum of what fits: about 1 h 5 min with CC full once, 2 h with the CC rerun. Adding the whole regress: 5 hours. **The regress is the entire problem of the budget.** Without it the night finishes by about 03:00 and the early riser could start at 03:30 instead of 05:30. The 3.75-hour window holds the regress alone.

## 7. The disk problem

`df`: 627 GB, 574 GB used, **21 GB free, 97%**. `docker system df`: images 125.5 GB (39.8 GB reclaimable), containers 3.9 GB, volumes 63.9 GB (19.2 GB reclaimable), **build cache 121.5 GB (62.8 GB reclaimable)**. Docker holds about 315 GB, half of the disk. Docker's own reclaimable estimate is about 122 GB. I pruned nothing (not asked, and some of it is other people's work). What one night costs in disk: a worktree of tower-products or Hive is small (tens of MB); CC with its own installs is about 750 MB; every `docker run` in these suites is `--rm`. The tower regress would grow `out/regress`, the object store and the Iceberg stack (253 MB of `out/` today in the main checkout). The preflight threshold is therefore not what protects the machine: **a 15 GB limit on a disk that sits at 20.6 GB means the shift runs on the edge and any Docker build in the day can block it**. Recommendation to evaluate: a pruning job for Docker build cache older than 14 days is worth more than the shift's own footprint, and the preflight should print `docker system df` reclaimable totals in `preflight.notes` when it refuses.

## 8. Not proven

- A full night, start to finish, from a timer. No timer or unit was installed; `loginctl` shows `Linger=yes`, so a user timer would fire without a session, but I did not test it. The `Persistent=true` catch-up is untested.
- `bin/regress.sh` and `./verify full` were not run. Their durations are from history files, not from today's runs; the 153-product regress estimate is linear and the per-product cost may grow with chains.
- The rerun logic on a real long suite. It ran on fake commands against a real worktree, and on unit tests, not on a red CC or Hive run. Rerun-once is also not a flake detector for a test that fails 1 in 20.
- `--post` against the Hive. Code exists and was never called; `POST /api/tasks` fields were read from `hive_server.py` (`title`, `description`, `priority`, `project`, `metadata`), not exercised. No ledger-event endpoint was found in the Hive API (`/api/tasks`, comments, decide); so "ledger events" in the study have no route yet. Only cards are planned.
- Tests that touch the network or `localhost`: `tp-selftest` passed, but several of its tests (`test_connect_cc`, `test_cc_report`, `test_lab_bridge`, `test_gate`) mention `localhost` or `docker`; I did not prove they are fully mocked. The git status of the main tower-products checkout was unchanged after the run.
- `scripts/test.sh` needs the network at night (`pip install` inside the container, output discarded). Offline it would fail with import errors, not a clear message. Not tested.
- `fetch` to GitHub over SSH worked non-interactively here (BatchMode, no prompt) for tower-products and CC; at 01:30 it depends on the agent/keys available to a systemd user service, which was not tested. If it fails the runner uses the local ref and records `fetched: false`.
- Per-suite CPU and RAM for Docker work (section 2 caveat). `/usr/bin/time -v` and `getrusage` see the runner and its direct children only.
- Whether `github/main` or `origin/main` is the right truth for each repo is a decision, not a measurement.
- The CC guardrail failure cause (uncommitted vision edits) is a hypothesis.
