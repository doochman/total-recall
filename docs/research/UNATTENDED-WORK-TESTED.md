# Unattended work: tested

Evidence for the owner's decision on where unattended coding work should run. Written 2026-12-13 on branch `feat/evidence-for-decisions`. It follows the earlier study (`UNATTENDED-WORK.md`, which concluded "a local 7B is a tool, not a worker") and answers the owner's reply: "More research and testing before we decide, what about Copilot runs too etc".

**Short answer.** (1) The earlier verdict holds for finding and multi-place work, but it was too harsh for narrow edits: on a ten-task benchmark run through the real `backlog_runner.py`, `qwen2.5-coder:7b` passed every exact edit and every small bug fix (10 of 10), and passed one of two two-file changes. It failed the rename and the card-classification job outright. `gemma4:e2b` (4.6B, a "thinking" model) did better overall (15 of 20) but is 3 to 10 times slower. `qwen2.5:3b` is not usable (6 of 20). (2) Of the cloud agents, GitHub Copilot's cloud agent is the best match to this setup (issue in, draft PR out, iterate by review comment, API trigger exists in public preview), and Total Recall already has the receiving end (`tools/pr_sync.py`). It was not run: research only.

Evidence labels used throughout: **(measured)** = run on this machine today, raw rows in `benchmarks/runner_bench/results/results.jsonl`; **(vendor doc)** = read from the vendor's own documentation today; **(secondary)** = a blog, forum or roundup, may be wrong or dated.

---

## 1. Benchmark design

| Item | Choice |
|---|---|
| Where | `benchmarks/runner_bench/`: `fixture/` (a small toy Python package `tiny/` with a `tests/` folder, one failing `unittest` per task), `tasks.py` (the ten task cards, reference solutions, checkers), `run.py` (the harness). Rerun: `python benchmarks/runner_bench/run.py --model qwen2.5-coder:7b --hive http://127.0.0.1:18600` (add `--selfcheck` to prove every task fails before and passes after its reference solution; `--report` for the pass table). |
| Editing tasks (8) | Each is a real Total Recall card (title, What/Do/Accept, `metadata.files`, `metadata.accept_cmd`, tier local) created in a **throwaway Hive** (`dustlabs/total-recall-hive:latest` on 127.0.0.1:18600, db in `~/tr-bench-scratch`, removed after). The fixture is copied to a scratch git repo per attempt and `tools/backlog_runner.py` (unmodified) claims the card and works it on a `tr/<card>` branch. |
| Grading | Only the card's `accept_cmd` (`python3 -m unittest tests.test_tNN`). After the runner says done, the harness checks out the branch, **restores the original `tests/` folder** and runs the check again. A model that edited the test to pass would be marked tampered, not passed (none did). |
| Non-editing tasks (2) | One direct Ollama chat call (temperature 0, 8k context), graded by a checker in `tasks.py`. T09: classify four cards into tier and badge, all eight labels must match my key. T10: summarise a 200-line CI log with a real failure and three distractors into exactly 3 lines, quoting `KeyError: 'tenant_id'` verbatim and naming `test_push_batch`. |
| Kinds | 3 exact one-line edits with the change written out (T01-T03); 2 small bug fixes, failing test, fix not spelled out (T04-T05); 2 two-file changes (T06-T07); 1 find-and-rename across 4 files with no file named (T08); 1 classify (T09); 1 summarise (T10). |
| Models | `qwen2.5-coder:7b`, `qwen2.5:3b`, `gemma4:e2b`. 2 attempts each, 60 runs. `llama3.2:3b` and `qwen2.5:7b` were cut for time. |
| Limits | Runner defaults (14 steps, 8k context) with a 6 minute time limit per editing attempt. CPU only (Ollama on this box). Total model time: 7B 15 min, 3B 4 min, gemma 37 min. |
| Trust gate | While this was running, `backlog_runner.py` gained a rule that a card's check runs only after a person has trusted that exact command (`tr trust`). The bench writes the eight fixed commands from `tasks.py` into its **own** scratch trust file (`TR_TRUST_FILE`) and leaves the person's real trust file alone. T01-T05 for the 7B ran just before that rule landed; everything else ran with it. |

Honesty notes. At temperature 0 the two attempts are nearly identical (29 of 30 pairs gave the same pass/fail), so this is effectively **ten tasks per model, not twenty independent samples**. A harness bug found and fixed mid-run (a released card was claimed again by the next attempt; and in one case a stale card from an aborted run) invalidated the first 7B rows for T06-T08 and the first 3B rows; those were rerun, and the table below holds only post-fix rows.

## 2. Results (measured)

Pass counts, attempts pooled (2 per task):

| Kind (tasks) | qwen2.5-coder:7b | qwen2.5:3b | gemma4:e2b |
|---|---|---|---|
| Exact one-line edit (T01-T03) | **6/6** | 4/6 | **6/6** |
| Small bug fix, fix not spelled out (T04-T05) | **4/4** | 2/4 | **4/4** |
| Two-file change (T06-T07) | 2/4 | 0/4 | 3/4 |
| Find and rename, no file named (T08) | 0/2 | 0/2 | 0/2 |
| Classify cards (T09) | 0/2 (2 of 4 cards right) | 0/2 (1 of 4) | 0/2 (3 of 4) |
| Summarise log (T10) | 0/2 | 0/2 | **2/2** |
| **All** | **12/20** | **6/20** | **15/20** |
| Editing tasks only (T01-T08) | 12/16 | 6/16 | 13/16 |

Per task, wall seconds and steps (attempt 1 / attempt 2):

| Task | Kind | qwen2.5-coder:7b | qwen2.5:3b | gemma4:e2b |
|---|---|---|---|---|
| T01 | exact | PASS 13s 3st / PASS 13s | PASS 4s / PASS 3s | PASS 34s / PASS 26s |
| T02 | exact | PASS 21s / PASS 15s | fail 24s 12st / fail 24s | PASS 29s / PASS 29s |
| T03 | exact | PASS 27s / PASS 17s | PASS 6s / PASS 4s | PASS 34s / PASS 34s |
| T04 | bugfix | PASS 24s / PASS 17s | PASS 7s / PASS 10s | PASS 59s / PASS 61s |
| T05 | bugfix | PASS 26s / PASS 15s | fail 7s / fail 5s | PASS 94s / PASS 93s |
| T06 | two-file | fail 122s 10st / fail 98s | fail 30s / fail 30s | PASS 272s 9st / fail 365s (time out) |
| T07 | two-file | PASS 42s 5st / PASS 30s | fail 30s 11st / fail 28s | PASS 82s 4st / PASS 82s |
| T08 | rename | fail 109s 14st / fail 100s | fail 7s / fail 6s | fail 376s / fail 372s (time out) |
| T09 | classify | fail 23s (2/4) / fail 16s | fail 4s (1/4) / fail 3s | fail 28s (3/4) / fail 28s |
| T10 | summarise | fail 185s (incl. model load) / fail 11s | fail 26s / fail 2s | PASS 79s / PASS 27s |

Reading it: a passing 7B attempt takes 13 to 42 seconds; gemma's thinking makes the same job 26 to 94 seconds; failures cost 1.5 to 6 minutes of CPU each. Nothing was ever merged or pushed; every failure restored the tree.

## 3. What the models could and could not do

**Could (both coder 7B and gemma, none of the 3B):**

- *Exact one-line edits*: 6 of 6 for the 7B and for gemma. The runner pattern is `replace_in_file`, `check`, `finish` in 3 steps.
- *Small bug fixes with a failing test and the behaviour described*: 4 of 4 for both. T04 (`mean([])` must return 0.0): 7B wrote `if values else 0.0` unprompted. T05 (pages numbered from 1): both found `start = number * size` and changed it to `(number - 1) * size`.
- *One of two two-file changes*: T07 (add a `tax_rate` argument in `calc.py` and pass it from `cart.py`) passed for 7B and gemma in 4 to 5 steps.
- *Summarise a long log* (gemma only): quoted the exact error line and named the test; distractor warnings ignored.

**Could not, with the failure as it happened:**

| Model | Failure | Example from the logs |
|---|---|---|
| 7B | Two-file change that needs a new function and an import (T06): wrote a replacement it could not apply, then looked for the code in the wrong folder and gave up. | Steps 7 to 10: `search {"pattern": "def render_line(...)", "path": "src"}`, `list_dir src`, then `give_up: "The code for render_line is not found in the specified path."` The folder `src` does not exist; `tiny/invoice.py` had been shown in the prompt. |
| 7B | Rename (T08): did the right edit in all four files but never ran the check. `replace_in_file` insists the old text matches exactly once; `audit.py` has the name twice, so it repeated the same call and read the file again until 14 steps ran out. | Steps 11 to 14: `replace_in_file {"path": "tiny/audit.py", "old": "fetch_user_name", "new": "get_user_name"}` and `read_file tiny/audit.py`, alternating. The work was mostly done; the harness limits and the model's repetition lost it. |
| 7B | Classification (T09): called the `IndexError` bug card "no-regret", and a fork "capable". Summary (T10): replied in one line and wrote the error as "a `KeyError` ... `'tenant_id'`" instead of quoting the line; correct in substance, fails a strict checker. | `{"n": 2, "tier": "local", "badge": "no-regret"}` for a card that says it raises `IndexError`. |
| 3B | Gives up after one miss. T02: could not make `replace_in_file` match `return f"Hello, {name}"` (it shortened the old text) and ended with `give_up: no match found for the pattern`. T05 and T07: ran the check, saw a failure, and gave up without a second edit. | T07: `finish` twice with a failing check, then `give_up: "Tests still fail after making changes to calc.py"`. |
| 3B | Writes a one-line "summary" and cannot follow a 3-line format; classification 1 of 4. | `KeyError: 'tenant_id' in test_push_batch. Sync queue request 6614 ok in 28ms.` (a distractor line mixed in). |
| gemma | Slow: a thinking model spends minutes per step on harder tasks. T08 never got past `list_dir src` six times before the 6 minute limit; T06 attempt 2 ran out of time. | T08 steps 2 to 6 are `list_dir {"path": "src"}` and `list_dir {"path": "."}` at 20 to 300 seconds each. |
| gemma | Classification 3 of 4: called the `IndexError` bug card "capable" rather than "local". (Arguable: my key says local because a failing test is attached.) | `{"n": 2, "tier": "capable", "badge": "bug"}` |

Other things the data shows:

- The runner's own safety held. No tampered tests, no push, every failed attempt left the repo clean and wrote the reason on the card.
- The one rule that matters is the one HARNESS.md already states: name the files and write the change. T01-T05 were all of that kind and the 7B never failed one. T08, the only task that said "find it", was 0 of 6 across all models.
- A failing attempt is expensive in time only (1.5 to 6 minutes of CPU), not in money.
- The classification and summary jobs need a better recipe than one zero-shot prompt (a few examples, `Return exactly 3 lines`, a schema) before anyone trusts them; with the zero-shot prompt used here the only model that passed was gemma, on the summary.

---

## 4. Cloud coding agents (research, December 2026)

Research only: nothing was assigned, created or paid for. Read on 2026-12-13 from vendor documentation where it could be fetched, otherwise from search results (marked "secondary"). These products change monthly; every price and limit below needs a re-check on the day it is used.

| | **GitHub Copilot cloud (coding) agent** | **OpenAI Codex cloud** | **Google Jules** | **Cursor cloud agents** | **Claude Code scheduled tasks (routines) and claude-code-action** | **Devin** |
|---|---|---|---|---|---|---|
| Trigger | Assign an issue to Copilot (web, `gh`, GraphQL or REST); or `POST /agents/repos/{owner}/{repo}/tasks` with a prompt; or the Agents panel [1][2] | ChatGPT web, desktop or mobile ("Work in > Cloud"); `@codex <task>` in a GitHub PR comment starts a cloud task with the PR as context [8][9]. A documented public API or `codex cloud` command to start a task was NOT found | REST API `POST /sessions` with prompt and source repo, optional `automationMode: AUTO_CREATE_PR`; web app; CLI [10] | Cloud Agents API (beta), `autoCreatePR` option; web, Slack, IDE [11][12] | Scheduled task with API trigger: `POST .../routines/<id>/fire` with a bearer token and free text; or schedule; or GitHub event [6]. `claude-code-action`: `@claude` in an issue or PR comment, or any Actions trigger, runs `claude` in a GitHub runner [7] | Web, Slack, API `POST /v3/organizations/{org}/sessions` with a prompt [13] |
| Where it runs | GitHub-hosted Actions runner or a cloud sandbox; sessions on Actions have a 59 minute cap [3] | OpenAI-managed cloud environment per task, configurable network access [8] | Google VM | Cursor-managed remote machine per agent | Anthropic-managed cloud (or a self-hosted environment) for tasks [6]; a GitHub runner for the action [7] | Cognition-managed cloud machine |
| Reaches this machine's services (Hive :8000, docker, Aquifer, Ollama)? | No. Firewall allow-lists only [3] | No (internet only if the environment allows it) [8] | No | No | No for tasks and the action. Yes only for `claude -p` on this machine (loopd) | No |
| Repos | GitHub only; one repo and one PR per task on Actions sessions [3] | GitHub or GitLab connected to ChatGPT [8] | GitHub, via the Jules GitHub app [10] | GitHub (and others per plan; not confirmed here) | GitHub (connected account / app) [6][7] | GitHub, GitLab and others via integration (not confirmed here) |
| Private repos | Not stated on the page read [3]; widely used on private repos (secondary). Confirm for the plan | Yes by connection [8] | Yes via the app | Yes (secondary) | Yes | Yes (secondary) |
| Cost model | Plan seat plus per-task usage. **Sources disagree on the date:** 2025-07: one premium request per session plus Actions minutes [4]; 2026-04-27 announcement: from 2026-06-01 Copilot usage consumes GitHub AI Credits priced at model token rates, with Pro $10 / Pro+ $39 / Business $19 / Enterprise $39 a month each including the same dollar amount in credits [5]; the cloud-agent page says cloud and Actions compute draw on a monthly allowance separate from AI credits [3]. Net: seat plus tokens plus Actions minutes; the exact per-task price is unknown | Bundled in ChatGPT plans; since 2026-04-02 priced by tokens; Plus about 10 to 60 cloud tasks per 5 hours (secondary, tier names inconsistent between sources) [8] | Bundled in Google AI plans; free tier cited as 15 tasks a day and 3 at once, Pro 5x, Ultra 20x (secondary, Google says limits may change) [10] | Plan usage vs API rates: **sources disagree** (Cursor docs say same pricing as background agents; a forum thread says billed at API rates, later staff reply says no separate compute charge; one user hit `usage_limit_exceeded`) [11][12] | Tasks draw on the subscription like interactive sessions plus run caps (100 scheduled and 100 API fires per hour per account, 30 per hour per task) [6]. An earlier launch post gave daily caps by plan (Pro 5, Max 15, Team 25) [6b]; the current docs read for this study list hourly limits instead. Action: API key tokens plus Actions minutes [7] | Retired the old Core and Team ACU plans in 2026-04; now Free, Pro $20, Max $200, Team $80 plus $40 a seat; extra usage at API prices; Enterprise on ACUs (secondary, older sources still show the old numbers) [14] |
| How results come back | Draft PR on a `copilot/` branch (name per secondary sources); PR is updated; reviewer comments with `@copilot` make it push more commits; batch review comments for one pass [3][15] | Diff in the web UI, then commit or open a PR; `@codex` can push fixes to a PR branch [8][9] | PR in session outputs; poll `GET /sessions/{id}` and `/activities` [10] | Branch or PR (ready for review by default, not draft) [11] | Branch with `claude/` prefix; PR or comment; session URL returned by `/fire` [6]. Action: comments and commits on the PR [7] | PR plus a session link |
| API status | Agent tasks API: public preview, may change. REST issue assignment: public preview. Server-to-server tokens (GitHub App installation tokens) are NOT supported: needs a user PAT or user-to-server token [2] | Not found | v1alpha, up to 3 API keys [10] | Beta [11] | `/fire` ships under a research-preview beta header, claude.ai users only [6] | v3 API; plan eligibility not confirmed [13] |
| Good at | Clear, well-scoped issues: bug fixes, tests, docs, small UI, tech debt [15] | Self-contained tasks with a clear check | Small well-specified changes; plan approval step is available [10] | Tasks that need the repo built and run | Anything `claude` does, with the repo only | Longer multi-step tasks (vendor claim; not verified) |
| Bad at | Broad refactors, legacy or business-heavy code, ambiguous tasks, security and auth changes [15]. One PR per task | Needs a good environment setup; cannot see local state | Alpha API; limits move | Billing unclear | No local services; schedule granularity is one hour | Cost at scale |
| Fit for Total Recall | Best fit for GitHub-hosted repos with CI: tower-products, command_center, total-recall. Every Total Recall repo already on GitHub gets the same contract | Fit through ChatGPT seat only if the owner already has one; API trigger unproven | Cheap to try (free tier), alpha API | Only if the owner already uses Cursor | `claude -p` stays the local worker; scheduled tasks for machine-off, repo-only work | Probably too expensive for a two-person startup; not recommended to try first |

Sources, numbered as in the table:
[1] GitHub Docs, Using Copilot to work on an issue: https://docs.github.com/en/copilot/using-github-copilot/coding-agent/using-copilot-to-work-on-an-issue
[2] GitHub Docs, Use the cloud agent via the API (REST tasks endpoint, GraphQL `agentAssignment`, token limits, public preview): https://docs.github.com/en/copilot/how-tos/use-copilot-agents/cloud-agent/use-cloud-agent-via-the-api ; changelog 2025-12-03: https://github.blog/changelog/2025-12-03-assign-issues-to-copilot-using-the-api/ ; a community thread reports REST assignment that did not start a session: https://github.com/orgs/community/discussions/164267
[3] GitHub Docs, About the cloud agent (limits, 59 minutes, one PR per task, rulesets): https://docs.github.com/en/copilot/concepts/agents/cloud-agent/about-cloud-agent
[4] GitHub changelog 2025-07-10, one premium request per session: https://github.blog/changelog/2025-07-10-github-copilot-coding-agent-now-uses-one-premium-request-per-session/
[5] GitHub blog 2026-04-27, usage-based billing from 2026-06-01: https://github.blog/news-insights/company-news/github-copilot-is-moving-to-usage-based-billing/ ; premium requests doc (still describes the older model): https://docs.github.com/en/billing/concepts/product-billing/github-copilot-premium-requests
[6] Claude Code docs, scheduled tasks (routines): https://code.claude.com/docs/en/routines ; [6b] launch post: https://claude.com/blog/introducing-routines-in-claude-code
[7] Claude Code docs, GitHub Actions: https://code.claude.com/docs/en/github-actions
[8] Codex cloud docs: https://learn.chatgpt.com/docs/cloud (formerly developers.openai.com/codex/cloud); pricing: https://developers.openai.com/codex/pricing ; secondary summary: https://www.eesel.ai/blog/codex-pricing
[9] Codex in GitHub: https://developers.openai.com/codex/integrations/github
[10] Jules API: https://developers.google.com/jules/api ; secondary on pricing: https://www.activepieces.com/blog/google-jules-pricing-free-pro-and-ultra-plans-2026
[11] Cursor Cloud Agents API: https://cursor.com/docs/cloud-agent/api/overview ; release notes: https://cursor.com/docs/release-notes/cloud-agents.md
[12] Cursor forum, pricing of Cloud Agents: https://forum.cursor.com/t/what-is-the-pricing-structure-for-using-cloud-agents/156843
[13] Devin API: https://docs.devin.ai/api-reference/overview
[14] Cognition, new self-serve plans: https://cognition.ai/blog/new-self-serve-plans-for-devin ; secondary: https://usagebar.com/blog/devin-pricing-and-rate-limits
[15] GitHub Docs, getting the best results from the cloud agent: https://docs.github.com/en/copilot/tutorials/coding-agent/get-the-best-results

---

## 5. One contract for every worker: card to PR to card

Goal: whether the worker is `claude -p` on this machine, the local runner, Copilot, Jules or Codex, the board sees the same thing. Total Recall already ships the receiving end (commit `eb0bad0`, "pull requests are events on the card"): `tools/pr_sync.py` links a PR to a card when the head branch is `tr/<id8>` or the PR title or body says `card <id8>`, writes one event per state change, shows red or conflicting PRs as *Fix* and green ones as *Review* in the inbox, and closes a `needs-review` card when every linked PR has merged. So the contract is small:

```
card (kind=work, accept_cmd or CI as the check, Accept line)
  |  dispatcher: tools/dispatch.py <card> --to <worker>        (to build; ~100 lines)
  v
worker                      trigger                                   branch                      PR/body must carry
local runner                backlog_runner.py (exists)                tr/<id8>                    (local branch, no PR; diff attached)
claude -p / loopd           tr start --headless (exists)              tr/<id8>-<slug>             "card <id8>"
Copilot cloud agent         issue + assign copilot-swe-agent, or     copilot/...  (agent's choice)  "card <id8>" must be in the ISSUE body and
                            POST /agents/repos/{o}/{r}/tasks                                        custom instructions, so the PR text repeats it
Jules                       POST /sessions, automationMode           agent's branch              prompt says: put "card <id8>" in the PR title
                            AUTO_CREATE_PR
Codex cloud / Cursor / Devin  their UI or API                         agent's branch              same instruction in the prompt
Claude scheduled task       POST .../fire with text                  claude/...                  same instruction in the saved prompt
  |
  v  PR opened                       tools/pr_sync.py (timer, uses the person's gh)
card gets metadata.prs, pr_state; one event per change (opened, red, green, review asked, merged)
  |
  v  merge by the owner only                card closes when every PR is merged and the check on main is green
```

Rules of the contract:

1. **The card is the only brief.** The dispatcher renders the card (What/Do/Accept, files, the `accept_cmd`) into the issue body or prompt, with the line `card <id8>` and the line "Do not merge. Do not touch files outside the ones named without saying so." Nothing in the chat is part of the brief.
2. **The check is the card's.** Local: `accept_cmd` run by the runner. Cloud: the repo's CI on the PR, plus the `accept_cmd` named in the issue so the agent can run it. Done means the check is green *and* a person merged; an agent opening a PR never closes a card.
3. **Autonomy ends at a draft PR.** No auto-merge, no deploy, no secrets, branch protection on `main` (a ruleset can already block the agent, [3]).
4. **Iteration is by PR comment on the card's PR**, not by a new card: `@copilot` (batch the comments with Start a review) [15], `@codex` [9], `@claude` [7]. `pr_sync` records the extra commits as events. After two rounds with no green, the card goes back to the person as a *Decide*.
5. **Cost is recorded on the card**: the dispatcher writes `worker`, `started`, and, when the vendor returns it, tokens or credits.

What is not built: `tools/dispatch.py`; a mapping from a GitHub Copilot task id to the card (the REST response should return a task id; store it in `metadata.prs` or a new `metadata.agent_task`); the field that holds the PR link in the Copilot task response (the page read did not name it, [2]). What is a known limit: **GitHub App installation tokens cannot start Copilot tasks; a person's PAT or a user-to-server token is needed** [2], which means the dispatcher runs as a person on their machine, not as a server bot.

## 6. Routing policy v2

"Level": **L0** reads and writes a note or card; **L1** writes a branch or draft PR; **L2** pushes a `tr/` branch or opens a PR with evidence; never L3 (merge), always the owner. Cost figures are estimates and are labelled; "local" costs electricity only (a failed local attempt in this benchmark was 1.5 to 6 CPU minutes).

| Kind of work | Runs where | Who checks | Level | Est. cost per card | Basis |
|---|---|---|---|---|---|
| Exact edit, file and change written out, `accept_cmd` | Local `qwen2.5-coder:7b` via runner | `accept_cmd`, then the diff | L1 | about 0.5 min CPU, 0 money | 6/6 measured |
| Small bug, failing test, behaviour described, one file | Local `qwen2.5-coder:7b`; gemma4:e2b as the second try | `accept_cmd`; person reads the diff | L1 | 0.5 to 1.5 min CPU | 4/4 each, measured |
| Two files, change described, files named | Local first try is cheap but fails half the time (2/4 and 3/4); better: `claude -p` (loopd) or Copilot; use local only when a retry is free | Tests plus CI | L1 to L2 | local free; `claude -p` a few dollars at most (loopd budget); Copilot unknown | 5/8 measured; the rest not measured |
| "Find and rename", cross-file edits, no files named | `claude -p` via loopd or a cloud agent. **Not local** | Tests plus review | L2 | `claude -p` budget; Copilot unknown | 0/6 measured |
| Feature from a clear spec; refactor with tests | Copilot cloud agent on a GitHub repo with CI (trial), else `claude -p` | CI plus person reviews the PR | L1 (draft PR) | seat plus tokens plus Actions minutes, not measured | vendor docs; not tested here |
| Triage: tier, badge, size | Local, **only after** a few-shot prompt is tested; today 1/4 to 3/4 right | Linter plus a person samples 10% | L0 | about 0 | measured, poor zero-shot |
| Summarise a failing log to 3 lines | Local `gemma4:e2b` (2/2); not 7B or 3B | Quote check (the checker in `tasks.py`), full log stays attached | L0 | about 0.5 to 1.5 min CPU | measured, one log only |
| Card drafting, doc and README text | Local to draft, a stronger model or a person to finish | Linter; person | L0 | about 0 | previous study; not re-measured |
| Design, security, schema, cross-repo | The owner with `claude` | The owner | L0 for any agent | n/a | unchanged |
| Repo-only job that must run with the computer off (dependency audit, stale cards) | Claude scheduled task (cloud), or Copilot on a schedule | Output is a PR or card; a person reads it | L0 to L1 | subscription; hourly run caps apply [6] | vendor doc |
| Touches local stacks (Aquifer, Databricks lane, CC dev stack, Hive) | `claude -p` via loopd or night shift on this machine | The suite for the lane | L2, branch only | loopd budget | cloud agents cannot reach these |
| Merge, deploy, spend, message outsiders | The owner | n/a | never unattended | n/a | unchanged |

Escalation (mechanical, unchanged in spirit): a local run that fails its check releases the card with the reason; a card that fails twice on the local runner gets `model_tier: capable`; a card that fails twice on `claude -p` or a cloud agent becomes a *Decide* ("fix the spec or do it by hand"). A kind moves down a tier after three clean runs and up after one escape.

## 7. Recommendation, with options

The owner's question is "where should unattended coding work run". The evidence supports a split, not a single place.

| Option | What it is | For | Against |
|---|---|---|---|
| **A. Keep the current split, sharpen the local part** | `claude -p` (loopd) is the worker for real cards; local runner takes only exact edits and described one-file bugs; local `gemma4:e2b` for log summaries | Zero new spend; measured safe; failures are free | Everything else waits for `claude -p` minutes; no work while the machine is off |
| **B. A + a one-week Copilot trial (recommended)** | Add the GitHub Copilot cloud agent for 8 to 10 well-formed cards in one repo with CI (tower-products or command_center), dispatched by a small script, PRs linked by `pr_sync` | Works with the machine off; PR iteration by comment; API exists; receiving end is built; cost is capped by the plan and can be measured in a week | Public-preview API, a person's PAT needed, cost per task unknown (billing moved to AI Credits on 2026-06-01 and the pages disagree), cannot see local services |
| **C. Local-heavy** | Push more kinds onto local models | Free | Not supported: two-file 5/12 over all models, rename 0/6, classification 0/6 as prompted |
| **D. Another cloud agent first** (Jules free tier, Codex via an existing ChatGPT seat, Cursor, Devin) | | Jules has a free tier and an `AUTO_CREATE_PR` API | Alpha API; Codex has no documented task trigger API; Cursor billing unclear; Devin repriced in 2026-04 and is the dearest |

Recommended: **B**. Specifically, in this order:

1. Adopt the narrowed local rules from section 6 now (no cost): only cards with named files and a written or described change go to local; `gemma4:e2b` is the fallback model and the summary model; drop `qwen2.5:3b` from the runner's list.
2. Fix two harness weaknesses the benchmark exposed, each small: let `replace_in_file` replace all matches when the card asks for a rename (or add a `replace_all` flag), and make the runner run the check by itself after any edit that follows a failed attempt, so a model that did the work (T08) does not lose it by repeating itself.
3. Build `tools/dispatch.py` and run the Copilot trial on 8 to 10 cards, reading the bill and the PR quality. Success looks like: at least 6 of 10 PRs green on first CI, none merged without review, cost per merged card known. Stop if the first three need heavy rework.
4. Only then decide whether Copilot, or `claude-code-action` on a GitHub runner, becomes the away-mode worker.

Decision for the owner: authorise B (needs a Copilot plan on the GitHub account that owns the repo, and a person's PAT for the dispatcher).

## 8. Not proven

- **Sample size.** One toy fixture, ten tasks, three models. At temperature 0 the two attempts are almost the same run, so there are about ten independent samples per model. A 10-of-10 is not a 95% pass rate on real code.
- **The fixture is easy.** about a dozen small modules, no dependencies. Real cards in `command_center` are longer files and more files; the 7B's two-file result (2/4) suggests it gets worse there. Not tested.
- **The classification key is my judgement** (card 2 as local/bug, card 4 as frontier/fork). Two models disagreed with it on card 2 for reasons a person could defend. Classification was zero-shot only.
- **T10 used a strict checker** (exactly 3 lines, verbatim quote). The 7B and the 3B named the right error in prose; they fail only the format.
- **Runner changes during the run.** The trust gate landed mid-benchmark; 7B T01-T05 ran before it. The earlier T06-T08 rows and 3B rows were discarded after a harness bug and rerun.
- **Speed.** Wall times include model load on the first call after a model switch (7B T10 attempt 1 was 185 seconds for this reason). gemma's time is dominated by thinking tokens and varies a lot.
- **`llama3.2:3b` and `qwen2.5:7b` were not run**, and no model larger than about 7B was tried (no downloads, 21 GB free).
- **No cloud agent was run.** Everything in section 4 is documentation and search results, 2026-12-13. Pricing for the Copilot agent is unresolved: three sources describe three models (premium request per session; AI Credits at token rates from 2026-06-01; compute from a separate monthly allowance). Whether private repos are supported by the cloud agent was not stated on the page read. Whether a PR from a non-`tr/` branch is linked depends on the dispatcher putting `card <id8>` in the text, which the agents are asked but not guaranteed to do. The Codex task-start API was not found. Devin API eligibility by plan was not confirmed.
- **The contract is a design.** `tools/dispatch.py` does not exist; `pr_sync.py` was read, not run against a Copilot PR.
