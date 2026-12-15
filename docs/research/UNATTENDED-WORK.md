# Unattended work: where it should run

Research and recommendation, 2026-12-13. Question from the owner: local agents give poor results and "can maybe do very basic things". Where should unattended work run, and what should the local model be used for?

**Short answer.** The owner is right, and the evidence on this machine says the same. A local 7B model is a **tool**, not a **worker**. Use it for jobs where a script checks the answer or a wrong answer costs nothing: sorting, drafting, summarising, one exact edit. Give real unattended work to `claude -p` under loopd's budgets, and put a **deterministic night shift** (see `NIGHT-SHIFT.md`) in front of and behind it, because the check is what makes unattended work safe, not the model.

Facts marked (checked) were read here on 2026-12-13. (Reported) are web sources, linked at the end; they are mostly blogs and are not benchmarks of this repo.

---

## 1. What this machine has

| Fact | Value |
|---|---|
| Models installed (checked, `ollama list`) | qwen2.5-coder:7b, qwen2.5:7b, qwen2.5:3b, llama3.2:3b, gemma4:e2b. Newest coder model is three months old. |
| GPU (checked) | GTX 970, 4 GB. A 7B model at 4-bit barely fits; anything above that runs on CPU. |
| CPU and RAM (checked) | 16 cores, 61 GB RAM (about 27 GB free). A 19 GB model fits in RAM. Speed on CPU was **not measured**. |
| Local record (task brief and HARNESS.md) | Four cards ever had tier local; one was claimed by a local model. Vague card gave hallucinated files; three edits in one card failed; one exact edit with a failing check worked in 3 steps. |
| The runner (checked) | `tools/backlog_runner.py`: six tools, no shell, decides "done" by running the card's `accept_cmd`, works on a `tr/<card>` branch, never pushes. It is a good harness. The model inside it is the weak part. |

The result is not a surprise. A 7B coder from 2024 is trained to complete code, not to hold a plan across ten tool calls, and the harness has only a few turns to recover.

---

## 2. Honest view of local models

### What they can do reliably

| Job | Why it works | Check that makes it safe |
|---|---|---|
| One exact mechanical edit, written out as a before and an after | No judgement; the card is the answer | A command that fails until the edit is made (`accept_cmd`) |
| Formatting, renaming, rewriting text to a template | Pattern in, pattern out | A linter or diff size limit |
| Classifying a card (tier, badge, size, duplicate of?) | Short input, small label set | Compared against a labelled sample; person spot-checks |
| Triage and drafting card text (What is wrong / Do / Accept skeleton) | Fluent writing from facts given | The card linter (`GET /api/lint`); a person or a stronger model edits before it is workable |
| Summarising a log or a failing test's output to five lines | Compression, not reasoning | The summary quotes line numbers; the full log stays attached |
| Embeddings and search for memory | Not generation at all | Already how Total Recall works |
| Simple extraction (dates, names, ids from text) into JSON | Constrained output | JSON schema validation |

### What they cannot do (on this hardware, today)

| Job | What goes wrong |
|---|---|
| Find the file or function to change from a description | Reads files that do not exist (14 times in the recorded run) |
| Edit more than one place | No-op replacements for twelve steps |
| Hold a plan across many tool calls | Loses the thread; repeats itself |
| Judge whether a change is correct | Says "done" when it is not (this is why the runner ignores its word) |
| Design, security, anything across repositories | Not even a candidate |
| Write good tests | Writes tests that pass because they test nothing |

### What bigger local models change

Search results (reported, not verified here) say the field has moved: Qwen3-Coder-30B-A3B is a mixture-of-experts model (30B total, about 3.3B active, about 19 GB build) that several roundups call the best small local coder. Devstral Small 2 (24B) and Qwen3-Coder-Next (80B total, 3B active, about 46 to 52 GB) report SWE-bench Verified figures between about 50% and 70%. **The sources disagree by 15 points for the same model and none is a primary source.** The reports also use agent scaffolds tuned for those models, not our six-tool runner.

What this means for the owner:

| Question | Answer |
|---|---|
| Will a 30B-A3B model on this CPU box be better than qwen2.5-coder:7b? | Almost certainly yes for multi-step work. It is a different generation. |
| Will it be as good as `claude -p`? | No. Public figures put frontier models well above these on the same tests, and these were reported by the vendors of the models. |
| Is it fast enough? | **Unknown.** A 3B-active MoE is the right shape for CPU, but no tokens-per-second was measured here. A night run can tolerate slow; a card with a 20 minute lease cannot. |
| Is it worth trying? | Yes, as a one-hour experiment (section 8), not as a plan. It is cheap: `ollama pull`, change `--model`. |

**The rule that survives any model upgrade:** the check, not the model, decides what is done. The runner already does this. Keep that.

---

## 3. The four places work can run

| | **Local model** (Ollama 7B to 30B, via `backlog_runner.py`) | **`claude -p` via loopd** | **Claude routines (cloud)** | **Cloud agents from GitHub / Linear** |
|---|---|---|---|---|
| What it is | A model on this machine, six-tool runner | Claude on this machine, in a worktree under `~/tr-work`, fixed recipe, allow-list, `dontAsk` | A scheduled agent in Anthropic's cloud, runs a prompt on a cron or API trigger | Assign an issue to an agent; it works in a cloud sandbox and opens a draft PR |
| Money | Zero per call; electricity | Subscription minutes (daily minute budget) and a per-run `--max-budget-usd` | Counts against the subscription; reported minimum interval one hour; reported hourly run caps (sources conflict) | Subscription or per-use plus the host's own charges (check each product) |
| Speed | Slow on CPU; unmeasured for 30B | Fast; windows of 20 to 45 minutes | Starts within minutes of schedule, sometimes late (reported) | Minutes to hours |
| Reach | This machine only: Hive, docker, Aquifer, local stacks | This machine: everything the allow-list permits | **Cannot touch this machine's services** (docker, Aquifer, Hive on LAN, Databricks lane); sees only the repo it clones | The repo and its CI; not local services |
| Quality on real work | Poor for anything but one exact edit | High; the best option available here | High (same models) but blind to local state | High for well-specified issues |
| Safety | No push; branch only; check decides | Permission list is a guardrail, not a wall (card `ec23afe0`, sandbox not done); `tr/` pushes only; never merge | Runs outside this machine, so it cannot hurt it; can hurt the repo it can write | Isolated sandbox; draft PRs; reviewed by CI |
| Needs the machine on | Yes | Yes | **No.** Works when the computer is off. | No |
| Who watches | `accept_cmd` | loopd: time limit, spend limit, circuit breaker (3 empty runs), audit log | Output as comment or PR; nothing local checks it | PR checks plus person |
| Data leaves the machine | No | The prompt and files read go to Anthropic (already true of all `claude` use here) | Yes, and the repo is cloned there | Yes |

### Where each is the wrong choice

- **Local model:** anything that needs finding, planning or judging. Its failure mode is silent waste, not harm, because the runner drops the branch.
- **`claude -p`:** work that must run when the machine is off, and anything needing real isolation until the sandbox card is done.
- **Routines:** the night shift. It needs tokens (the owner wants zero), cannot reach local docker or Aquifer, and has a one hour minimum interval. Routines **are** a good fit for work that only needs the repo and runs while the machine is off: a weekly dependency-audit card, a "stale cards" sweep, a PR-comment triage.
- **Cloud agents from GitHub/Linear:** work that is already a well-formed issue in a repo whose CI is the check (CC, tower-products on GitHub). Good for "draft PR for me to review in the morning". Poor for anything needing the local estate.

---

## 4. Routing policy

"Level" is the autonomy level: **L0** reads only and writes a note; **L1** writes a branch or draft PR; **L2** pushes a `tr/` branch (loopd today); never L3 (merge), which is always the owner.

| Kind of work | Runs where | Who checks | Level |
|---|---|---|---|
| Night regression, schedule and results | systemd timer + `nightshift.py`, **no model** | The suites themselves; a clean commit | L0 |
| Reading the night's results and re-planning | `claude -p` via loopd ("early riser"), 20 minute cap | The schema, the 5-card cap, a person at 07:00 | L0 (cards and brief only) |
| Card triage: tier, badge, size, duplicates | Local 7B to 30B | Card linter; a person samples 10% weekly; any miss lowers autonomy | L0 |
| Drafting card skeletons from a person's note | Local model drafts, `claude -p` or the person finishes | Linter; the person (it is a decision about what to build) | L0 |
| Summarising a failing log into the card | Local model | The summary must quote log lines; full log attached | L0 |
| One exact edit with an `accept_cmd` (the recorded recipe) | Local model via `backlog_runner.py` | The `accept_cmd`, then the diff in review | L1 (branch, no push) |
| Same recipe worked three times | Promote the card type to local, say so in a comment (already the HARNESS rule) | The same | L1 |
| Bug fix with a failing test, a few files | `claude -p` via loopd, capable model, 45 minute window | Tests, the night shift next morning, PR review | L2 |
| New feature from a clear spec | `claude -p` via loopd | Tests and CI; person reviews PR | L2 |
| Design, security, schema, anything cross-repo | The owner, with `claude` in the loop | The owner | L0 for the agent (a proposal card) |
| A well-formed issue in a GitHub repo with strong CI | Cloud agent (GitHub issue assignment) | CI plus review | L1 (draft PR) |
| Jobs that must run while the computer is off, repo-only | Claude routine | Output is a PR or card; a person reads it | L0 or L1 |
| Anything touching local stacks (Aquifer, Databricks lane, CC dev stack) | `claude -p` via loopd, or the night shift | The suite for the lane | L2, branch only |
| Merge, deploy to a shared environment, spend money, message outsiders | **The owner** | n/a | Never unattended |

### Escalation rules (cheap and mechanical)

1. A local run that gives up, runs out of steps, or fails its check **releases the card and marks it `capable`** with the reason. This already exists.
2. A `capable` card that fails twice in a row in loopd becomes a `decide` card: "fix the spec, or do it by hand?"
3. A card type moves **down** a tier only after three clean successes, on the card, in a comment.
4. A card type moves **up** a tier after one escape: a bad merge, or a night-shift red caused by it.

---

## 5. Cost and latency notes

| Item | Note |
|---|---|
| Local model | Zero marginal cost. The real cost is the owner's attention when it fails and the cards it wastes. A failed attempt costs minutes of CPU and one card comment. |
| `claude -p` via loopd | Bounded three ways: per-run limit (`--max-budget-usd`, default 5 for loop runs, 3 for prompts), minutes per run, and a daily minute budget (default 360). Away mode stops after three windows that close nothing. These bounds are the real safety net for "unattended". |
| Early riser | About 20 minutes and 3 USD at most per morning, so roughly one tenth of a day's minute budget. An estimate; not yet run. |
| Routines | Run draws on the same subscription. Sources disagree on caps; check before depending on it. |
| Night shift | Zero tokens. 3 to 3.5 hours of machine time. |
| Latency to the owner | Local: minutes to hours, unpredictable. loopd: windows of 45 minutes. Cloud agent: not measured. |

---

## 6. Recommendation for a human-on-the-loop startup

Principle: **the model does the work; a script decides it is done; the owner decides what is worth doing.** Three layers, each with a different kind of trust.

1. **Deterministic arm (new, zero tokens).** The night shift (`NIGHT-SHIFT.md`). It is the fixed point everything else is measured against.
2. **Capable worker (exists).** `claude -p` via loopd, in away windows, on `tr/` branches, never merging. Spend the minutes here. This is where the real unattended work gets done.
3. **Cheap helper (exists, narrow).** Local models for triage, drafting, summaries and exact edits. Do not ask it to find things or plan.

Do now:

| Step | Why |
|---|---|
| Build night shift phases 1 to 3 | The cheapest large gain: red mains found at 05:30, not at 15:00 |
| Let `claude -p` carry the "real" cards; drop the plan that local models take sprint cards | The recorded results do not support it |
| Add the early riser (night shift phase 6) | Turns the nightly file into an ordered morning |
| Run the 30B-A3B experiment once (section 8) | The only way to know whether the local arm deserves more |
| Try one routine for a repo-only, machine-off job | Learn the limits first-hand, at low risk |
| Finish the sandbox card `ec23afe0` before raising autonomy | The allow-list is a guardrail, not a wall |

Do not do:

- Do not run routines for the night shift. It is tokens, hourly granularity, and blind to local state.
- Do not hand local models "vague" cards, ever. The linter should refuse `model_tier: local` on a card with no `accept_cmd`, with more than one edit, or without a file and a line range.
- Do not give any unattended agent merge rights, shared-environment access or credentials beyond the deny list.

### What to do with `backlog_runner.py`

Keep it. Narrow its job. It is a good harness and it already enforces the right idea.

| Keep for | Not for |
|---|---|
| The recorded recipe: one edit, files and lines named, change written out, `accept_cmd` that fails first | Any card without an `accept_cmd` |
| Fix-ups the night shift finds that are mechanical (a pin bump, a snapshot update, a typo in docs) where the card is drafted by the early riser | Choosing what to fix |
| **Non-editing jobs**: add a mode (or sibling script) that uses the same Ollama call for triage, tagging, summary and card drafting, with JSON-schema checks instead of `accept_cmd` | Feature work, refactors |
| Benchmarking models: a fixed set of 10 recorded cards, run against each new model; a pass rate that moves a model up or down a tier | Judging a model on a single run |
| Using the Anthropic provider it already supports with a small model (claude-haiku-5-5 is in its own example) for `capable`-tier cards when the owner wants a cheap tier | n/a |

Change one thing next: **a benchmark mode** (`--bench cards.json`) that reports pass rate, steps and seconds per model. Today the "what a 7B can do" table is four anecdotes. Ten cards would make the routing table a measured policy instead.

### How the night shift and early riser fit

```
 01:30  night shift (no model)   ──► summary.json, junit, logs, cards for new reds
 05:30  early riser (claude -p, 20 min, L0) ──► reads summary, updates cards, re-ranks, writes brief
 06:00  local helper (optional)  ──► drafts skeletons for cards the early riser flagged "needs spec"
 07:00  the owner                    ──► decides; answers decide-cards; approves what the loop may start
 09:00+ loopd away windows (claude -p, L2) ──► works the top of the board on tr/ branches
 next 01:30  night shift         ──► checks what the loop did; closes cards whose fingerprint went green
```

The loop in words: the agents work by day, the control arm judges by night, the early riser turns the judgement into an ordered list, and the owner spends his attention on decisions only. The ladder moves on evidence from the night: a type of work earns more autonomy after N green nights, and loses it after one escape.

---

## 7. Autonomy ladder per kind of work (proposal)

| Rung | Meaning | Earned by |
|---|---|---|
| 0 | Agent writes a note or card only | Default for every new kind of work |
| 1 | Agent writes a branch; person reads the diff | 3 clean cards of that kind |
| 2 | Agent pushes `tr/` branch and attaches evidence; person merges | 10 cards and 14 green nights with no escape |
| 3 | Merge by agent | **Not offered** at this stage |

A kind drops one rung after any escape (a red night traced to it, or a person revert). This uses the nightly file as the escape detector, so the ladder is evidence, not opinion.

---

## 8. Experiments worth an hour each

| Experiment | Done when |
|---|---|
| Pull Qwen3-Coder-30B-A3B (about 19 GB; disk is 92% full, so check space first). Measure tokens per second on this CPU, then run the four recorded cards through `backlog_runner.py`. | Four pass or fail marks and a tokens/second number written on a card |
| Run ten triage and card-draft jobs through the local 7B and the 30B; a person marks them. | A usable accuracy number per model |
| One routine: a weekly repo-only job with a PR as output. | A written note on limits observed, runs started on time or not |
| One GitHub issue assigned to a cloud agent in tower-products (a docs or README job). | A draft PR, with notes on what it needed from the issue text |
| Add the `--bench` mode and keep the results in `docs/research/`. | A table that says what each model may take |

---

## 9. Not proven

- No local model above 7B was run here. All "bigger local models" claims come from web roundups that disagree with each other, and none used our harness.
- CPU speed for a 30B-A3B model on this machine is unknown.
- The four-card record is small. "Local models can only do one exact edit" is the lesson from four tries and may be harsher than the truth, or kinder.
- The claim that local triage and drafting are reliable is general experience, not measured on our cards. It needs the ten-card experiment.
- Claude routines limits conflict between sources. GitHub or Linear cloud-agent assignment was not tested or read from vendor docs; it appears here from the task brief.
- The cost of the early riser, and of loopd windows against the daily budget, are estimates.
- The permission list is a guardrail, not a sandbox. Any "L2" statement here assumes the stated deny list holds.
- The autonomy ladder numbers (3, 10, 14) are proposals, not tested thresholds.

## Sources

- Local coding models in 2026 (roundups; SWE-bench figures differ between them): [morphllm.com](https://www.morphllm.com/best-ollama-models), [Security Boulevard](https://securityboulevard.com/2026/06/7-best-local-llms-you-can-run-for-coding/), [digitalapplied.com](https://www.digitalapplied.com/blog/best-open-weight-coding-models-self-host-hardware-match-2026), [intelligibberish.com](https://intelligibberish.com/articles/best-local-coding-models-by-vram/), [localairun.com](https://localairun.com/best-local-llm-for-coding/)
- Claude Code routines and scheduled tasks: [chaseai.io](https://chaseai.io/blog/claude-code-routines-scheduled-tasks), [fastero.com](https://fastero.com/blog/claude-code-routines), [swapbiswas.com](https://swapbiswas.com/blog/claude-routines-vs-scheduled-tasks/)
- `claude -p` headless and GitHub Actions: [agentscamp.com](https://agentscamp.com/guides/advanced/claude-code-ci-github-actions), [neurals.ca](https://neurals.ca/tech/claude/headless-ci/), [bondsoft.pl](https://bondsoft.pl/en/blog/claude-code-headless-ci)
- Companion: `docs/research/NIGHT-SHIFT.md`
