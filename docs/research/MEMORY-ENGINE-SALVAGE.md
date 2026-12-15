# Memory engine salvage review

Date: 13 December 2026. Written for the project's owner, in answer to: "really investigate the merits of the code created on what we would delete. Is there anything interesting there? That could be world class?"

Method: I read the code, not the docstrings. Paths are under `src/total_recall/` unless noted. Line numbers are from the `wt-tr-loop` checkout. I ran nothing. The test venv has no numpy, so every behaviour claim below comes from reading the code and the committed benchmark JSON. The "Not proven" section lists what that leaves open.

## The short answer

Nothing in the memory engine is world class as a memory engine. Most of it is a competent, honest 2026 commodity, and the exotic parts (codec, Ramanujan prior) have no evidence behind them. The papers say so themselves: B16 found that retrieval from decoded embeddings keeps 17% of exact-scan NDCG, and the systems paper ends by arguing that the interesting questions "have moved from compression to coordination" (`papers/foundational/total-recall-paper.tex` abstract, `papers/systems/total-recall-systems.tex:104`).

But three small pieces are well suited to the control tower. They have not been tried there, because the board never calls them (`hive_server.py:715-727` claims a card and attaches no context). Those pieces are:

1. A budgeted context packer (`LazyGreedySelector`, `get_context`).
2. An import-graph file map (`repo_map.py`).
3. The approval and rejection history, turned into a "what this person decides" profile (`LatentIntentSynthesizer` in `sandbox.py`).

None of them is proven. Each can be tested in under a day on the real tasks table (see the end).

## Findings that change the picture

These came from reading the code paths end to end.

**1. `get_context` throws away most of what `search` computes.**
- `get_context` calls `search(k=24)`, then builds `Scored` candidates with the stored embedding (`store/_impl.py:703-735`).
- In `LazyGreedySelector.select`, relevance is `dot(query_emb, c.embedding)` whenever an embedding exists (`interfaces/scorer.py:~494-499`). The `score` from `search` is used only when there is no embedding.
- So the BM25 lane bonus (`_impl.py:1165-1170`), the RRF fusion, the temporal prior and the search-side kind boost are all dropped. Selection runs on raw cosine plus the selector's own 1.4x decision boost.
- The temporal prior in `search` does not reorder anything either. The loop at `_impl.py:1281-1305` iterates `scored[:k]` in the old order and only changes the displayed `score`. There is no re-sort after it.

**2. The diversity term is almost never active.**
- The redundancy penalty is applied only to candidates that share a `source_path` with something already selected (`scorer.py:~540-556`).
- Hand-written memories, and therefore cards, decisions and lessons, have no `source_path`. For them the selector is "sort by cosine, skip what does not fit".
- `search` already keeps one chunk per `source_path` (`_impl.py:1203-1214`). The diversity term is therefore redundant for code chunks and absent for everything else.
- The docstring's "(1-1/e) guarantee" is true of the objective in the docstring. The code does not optimise that objective.

**3. The only committed benchmark cannot show a win.**
- `benchmarks/results/bench_get_context.json` reports 20 tasks, 0 wins, 20 ties, 0 losses, nDCG@5 0.9067 for both arms.
- The benchmark seeds 5 relevant and a few noise memories per task and calls `get_context(task, max_chars=8000)` (`benchmarks/bench_get_context.py:~516`). That is a 2,000-token budget for a corpus of a few hundred tokens. The budget never binds, so the selector has nothing to choose.
- The baseline is `search()` ordered by cosine, which is what the selector does anyway (finding 1). A tie was guaranteed.
- This is not evidence that the selector is bad. It is no evidence either way.

**4. The BM25 lane is weak for long queries.**
- `_fts_candidates` passes the whole expanded query to FTS5 `MATCH` (`store/_search.py:427-455`). In FTS5, space-separated terms mean AND.
- A card title or description used as a query will mostly match nothing. The "hybrid" then falls back to cosine.
- Making it an OR query, or using `bm25()` ranking over OR terms, is a small fix. I have not run it.

**5. Sleep is not decay.**
- `sleep` (`_impl.py:2294-2437`) promotes episodic to semantic on access, on age of 7 days with one access, or on age of 30 days unconditionally.
- It then deletes near-duplicates at cosine >= 0.88 and keeps one survivor (the "compaction" pass, `_impl.py:2380-2416`). That is an O(n^2) Python loop over episodic rows.
- Nothing decays. Importance never falls. 3,670 cycles on a 3,746-row store is plausibly a loop with nothing to do, plus a risk of deleting rows that are near-duplicates by template (cards share structure).
- Capacity eviction is the only forgetting (`_impl.py:3650-3667`), ordered by `access_count` then `last_accessed_at`.

**6. The default embedder may not be what the benchmarks assume.**
- `_default_embedder` uses MiniLM only if `sentence-transformers` imports, else a character-trigram hash embedder (`_impl.py:114-122`, `embedders.py:103-197`).
- The hash embedder's own docstring claims about 47-75% recall@5 on a 60-text corpus. Cosine thresholds such as 0.88 mean different things in the two cases.
- I could not check which one the live database uses.

## Per-module verdicts

| Module (lines) | What it really does | Novel or commodity | Evidence it works | Verdict |
|---|---|---|---|---|
| `store/_impl.py` core (3,816) | One SQLite file; float16 embeddings; brute-force numpy cosine; FTS5 lane; tiers; 20+ methods across memory, tasks and dreams (`_impl.py:340-3700`) | Commodity. A tidy local SQLite hybrid store, the same as many 2026 libraries | 62+ smoke and feature tests exist; no quality benchmark committed except the tie above | KEEP AS OPTIONAL LIBRARY. The tasks half moved to `task_*.py` and `hive_server.py` and should leave this file |
| `store/_search.py` (462) | `_code_tokenize` camel/snake splitting (`:39`), cosine candidates, HNSW option, FTS lane, HyDE template | Commodity. The code-identifier tokenizer is a nice small touch | Not benchmarked. FTS AND-semantics weakness (finding 4) | KEEP AS OPTIONAL LIBRARY; salvage `_code_tokenize` and the FTS lane (fixed to OR) for card search |
| `search()` flags: `expand` (PRF), `hyde`, `entity_expand`, `rerank` (`_impl.py:1050-1255`) | Four optional query-rewrite paths | Commodity (PRF, HyDE and cross-encoder are textbook) | Docstrings claim +8-15pp. No committed result | ARCHIVE. Off by default, none called by the board |
| `kind_boost` for decisions (`_impl.py:1218-1235`, `scorer.py:454-463`) | x1.4 for items tagged or prefixed decision/roadmap/anchor. Applied three times (search, selector, and again via prefix test) | A real lesson, crudely coded. It came from dogfooding (B-DF-001): code chunks buried decisions | Observed once on 29 May 2026; no ablation | SALVAGE INTO PRODUCT as a rule: precedent decisions outrank code in a context pack |
| `interfaces/scorer.py` `LazyGreedySelector` (`:398-576`) | Heap-based lazy greedy under a token budget. Diversity only within one `source_path` (finding 2). Skips any item that does not fit | MMR plus knapsack packing is common in RAG. The lazy heap is correct but the penalty is neutered | Tie benchmark only | SALVAGE INTO PRODUCT as the context-pack packer, after a fix and a benchmark where the budget binds |
| `FrecencyScorer` (`scorer.py:140-167`) | `1 + 0.2 * min(1, exp(-idle/30) * tanh(access/5))`. Fifteen lines | Commodity (Mozilla frecency) | None needed; it is a formula | SALVAGE INTO PRODUCT for inbox ordering and stale-card nudges (below) |
| `RamanujanTemporalPrior` (`scorer.py:170-395`) | Bins a memory's access timestamps by day, runs an RFT, picks the dominant period `q*` (days, up to 30), boosts when "now" is in phase. Needs at least 5 access rows | Novel in framing, and unproven. A plain weekly or daily histogram does the same job | Comment claims "1.09x in-phase/anti-phase on a synthetic benchmark" (`_impl.py:1261`). It is the default, set 30 May 2026 | ARCHIVE. It does not reorder results (finding 1), and with no reads since 9 Oct it is almost always neutral |
| `interfaces/prefetcher.py` and `harmonic_warmup` (311 + `_impl.py:2099-2166`) | Same RFT period idea, run over all memories to predict "needed soon" | Novel in framing, unproven | None. `file_access_log` is empty | DELETE from product; ARCHIVE the idea. A card-to-file history would be a better predictor than a period |
| `interfaces/codec.py`, `encoder.py`, `_core.py` (84 + 226 + 153) | `Float16Codec` is an identity protocol. `encoder.py` is the Ramanujan-Fourier sparse coder with K-per-tier (`encoder.py:~45-60`). `_core.py` is sieves and Ramanujan sums | Original maths, and interesting as maths. As compression it is beaten: ROADMAP bake-off gave float16 default, best alternative `sq_int8_pca64` at 78.9% recall | Papers: semantic tier 17x at 0.2 dB SNR; decoded-embedding retrieval keeps 17% NDCG (B16). The ROADMAP R0 JSONs are not in the repo (`benchmarks/results/` holds one file) | DELETE from product (it is on the write path, `_impl.py:813`, costing 2-5 ms per store by its own comment). ARCHIVE the maths and papers |
| `interfaces/segmenter.py` (110) | Paragraph and sentence splitter, no dependencies | Commodity | Tests in `test_interfaces.py` | KEEP AS OPTIONAL LIBRARY |
| `interfaces/index.py`, HNSW option (200) | Protocol around brute force and optional HNSW | Commodity | Scale benchmark script exists, results not committed | KEEP AS OPTIONAL LIBRARY. A card store of 824 rows needs brute force only |
| `embedders.py` (313) | Hash trigram embedder (zero deps) and a MiniLM wrapper | The zero-dependency fallback is useful. The rest is commodity | ROADMAP: MiniLM stays default; ZCA whitening hurts (-0.035 NDCG@10); quoted numbers not committed | KEEP AS OPTIONAL LIBRARY. Make torch an extra, never a base requirement |
| `entities.py` (560) | Regex and optional spaCy entity extraction, relation rules, graph queries | Commodity, and weaker than LLM extraction | `entity_relations` is empty, so the relation path never produced a row | ARCHIVE the extractor. SALVAGE the idea, not the code: link cards, files and decisions by explicit IDs the board already holds |
| `store/_mixins.py` (315) | `stream_search` and the entity-graph mixin | Commodity | Unused | ARCHIVE with entities |
| `live_sync.py` (885) | watchdog daemon, debounced, hash-checked re-index with three chunking strategies including Python AST (`:339-600`) | Commodity but solid | Not benchmarked | KEEP AS OPTIONAL LIBRARY. Not needed if the context pack reads the worktree at claim time |
| `repo_map.py` (286) | `ast` signatures per file, intra-project import graph, damped PageRank, stored as memories (`:146-215`) | Aider's repo map is the reference. This copy is Python-only and stdlib-only | None committed | SALVAGE INTO PRODUCT (see gems) |
| `sandbox.py` (2,345) | See the next section | Idea is good; the implementation duplicates `loopd` | `dream_results` is empty, so it has never run in production | SALVAGE the approval rule and `LatentIntentSynthesizer`. DELETE the rest |
| `server.py` (1,674), 31 tools | MCP front for everything above, with a trace per call (`_telemetry.py`) | Commodity | 0 MCP calls in the Hive log, 10-13 Dec | KEEP AS OPTIONAL LIBRARY. Shrink to `get_context`, `search`, `remember`; generate the list from one table |
| `adapters/` and `integrations/` (about 1,080 lines) | Two parallel LangChain and LlamaIndex layers; both define `TotalRecallMemory` and a retriever | Commodity | None | DELETE one copy; ARCHIVE the other |
| `_usage.py` (191), `_telemetry.py` (224) | Opt-in anonymous ping; trace IDs and optional OpenTelemetry | Commodity | Off by default (`_usage.py:1-30`) | `_telemetry` KEEP; `_usage` ARCHIVE until there is a price list |
| `migrate.py` (484) | Versioned schema migrations, including `tasks`, `access_log`, `dream_results`, `entity_*` tables (`:74-373`) | Commodity | In production | KEEP; the Command Centre schema lives here |
| `benchmarks/` | `bench_get_context` (tie), BEIR, scale and concurrency scripts | Honest scripts | One JSON committed | KEEP the scripts as a template; the card-replay benchmark below replaces the first |
| `papers/` | Foundational paper (RFT compression, IVF-RFT, dreaming) and systems paper (local-first memory) | Both are candid. The foundational one reports its own negative result B16 | Benchmarks B12/B13/B16 not reproducible from this repo | ARCHIVE to a research repo |

## What DreamSandbox actually does

- **Run.** `DreamSandbox.run` (`sandbox.py:1231-1366`) creates `dream/<timestamp>` with `git checkout -b` **in the live repo checkout**. It picks `todo` backlog rows, asks an LLM for file patches, writes and commits them, runs the test suite, then keeps or deletes the branch. It sets `needs-review` on success or reverts the card to `todo` on failure. It writes `dream_results` and runs `sleep()` at the end.
- **File scope.** It may only write files already in the memory index (`_execute_task`, `:2013-2030`). The memory index therefore doubles as a write allow-list.
- **Approval rule.** The rule has three parts. A branch is kept only if the tests pass. It is never pushed or merged by the agent. A person runs `approve` or `reject` (`__main__.py:6161`) or uses the Explorer's DREAM LOG tab. A one-hour rate limit and a token cap sit around it. The module's own text says these are accidents-only guardrails, not security (`sandbox.py:48-70`).
- **REM mode.** `run_rem` and `run_vision_rem` (`:1379`, `:1513`) add repair loops and a Claude tool-use executor with `read_file`, `write_file` and `bash` (`ClaudeToolExecutor`, `:750-930`, plus an OpenAI-compatible copy at `:950-1110`). Roughly 1,500 of the 2,345 lines are executors, repair loops and prompts that `tools/loopd.py` and `tools/backlog_runner.py` now do better. They use worktrees under `~/tr-work`, `tr/` branches and a card-level check.
- **`VisionAligner`** (`:289-470`). A cheap model reads the vision file plus a "latent intent" profile and answers ALIGNED yes or no with an implementation brief. A "no" skips the task.
- **`LatentIntentSynthesizer`** (`:475-745`). It reads hot memories, `dream_results` approvals and rejections, rejected tasks with reasons, pinned items and hot files (`_gather_signals`, `:531-600`). It then writes a profile of what this developer currently prioritises. Of all of `sandbox.py`, this is the idea the product has no equivalent of.
- **Gaps.** `dream_results`, `file_access_log` and `entity_relations` are empty. So the profile builder has never had real input from those tables. It has never run in anger.

## What could be world class in the new product

I rate each idea by how much of it exists, how cheap it is to try, and how far it is from commodity. None is proven.

### Gem 1: the context pack on claim (budgeted selection)

- **What.** When an agent claims a card, the Hive attaches a pack. It holds the card's Accept line, answered decisions that apply, lessons, evidence from the nearest closed cards, and the files those cards touched. It is packed to a token budget by priority, with precedent decisions ahead of code (the B-DF-001 lesson).
- **Why this code.** `LazyGreedySelector` already does budgeted selection with a decision boost, and `get_context` already logs what it injected (`_impl.py:757-765`). That log is the start of an outcome record.
- **Why it could be good.** Public coding-agent memory is mostly "recall by similarity". A pack that pairs a card with the precedent *decisions and corrections* on it, within a stated budget and with a logged "what was injected", is a different object. The test is whether claims with a pack finish faster or get fewer rejected evidence comments.
- **Needed fixes before it counts.** Rank by the fused score, not raw cosine. Make diversity apply to near-duplicate cards, not only to a shared `source_path`. Use an OR query for FTS. Treat card templates as one cluster.
- **Cost of keeping.** About 150 lines (selector, `Scored`, `approx_tokens`) plus the search it feeds. numpy only.

### Gem 2: `repo_map` joined with the card-to-file graph

- **What.** `repo_map.py` ranks files by PageRank over their import graph. The board has a second graph: which cards touched which files (`task_files.py`, 144 lines). Combine them. A claim pack lists the few central files for this card's area, plus the files the nearest closed cards touched.
- **Why it could be good.** Aider-style maps use code structure only. Adding "files that past cards on this topic changed" is history the tower owns and a plain repo map lacks. It also answers "which files are hot" without the empty `file_access_log`.
- **Limits.** `repo_map.py` handles Python only (`_extract_signatures`, `:39-63`). Tower estates also hold SQL and YAML, which it would list by header only (`_build_entry`, `:85-104`). That is a weaker map for them.
- **Cost.** 286 lines, standard library only. Cheap.

### Gem 3: approval history as a decision-recommendation prior

- **What.** The `LatentIntentSynthesizer` idea, pointed at the real data: 131 answered decisions, with options, free text and the chosen option, plus rejected cards with reasons. Use it to (a) pre-select a recommended option, (b) show "you decided this way on N similar cases", and (c) warn when a new decision duplicates an answered one.
- **Why it could be good.** "People decide" is the product's core. Reducing the number of decisions a person must make twice is the clearest saving. It needs only retrieval plus a short LLM summary, not training.
- **Risk.** Recommendations that repeat past choices can lock in mistakes. Ship it as "precedent shown", not "auto-answered". 131 cases is small.

### Smaller useful pieces

- **Frecency for the inbox.** `FrecencyScorer`'s formula, with the card's last-touched time and the number of agent claims, ranks the inbox. It is fifteen lines and can be tested in minutes.
- **Sleep as grooming.** Not the existing `sleep`. Reuse "cluster near-duplicates" to flag duplicate cards for a person to merge. Do not delete.
- **Approval rule.** Keep "tests pass plus a person merges" as the written rule for any idle-time agent run, with `loopd` doing the work in a worktree.

## Top three hidden gems

1. **Budgeted pack with a decision-first rule and an injection log** (`scorer.py:398-576`, `_impl.py:757-765`, B-DF-001).
2. **`repo_map` PageRank joined with card-to-file history** (`repo_map.py:146-215`, `task_files.py`).
3. **`LatentIntentSynthesizer` fed by approvals, rejections and answered decisions** (`sandbox.py:475-745`).

## Top three dead weight

1. **The RFT codec stack**: `encoder.py`, `_core.py`, tier K budgets, `snr_db` in every reply (`_impl.py:813`, `:1310`). It is on the write path. The paper's B16 says decoded vectors are not usable for retrieval. Search runs on float16.
2. **The Ramanujan temporal prior, prefetcher and `harmonic_warmup`** (`scorer.py:170-395`, `prefetcher.py`, `_impl.py:2099`). The default does not reorder results (finding 1). It needs five or more access rows per memory, with no reads since 9 Oct. The evidence is one synthetic 1.09x ratio.
3. **The duplicate adapter layers and `sandbox.py`'s executors and REM loops**: about 1,080 lines of LangChain/LlamaIndex copies, plus about 1,500 lines that `loopd` replaced. `sandbox.py` also runs `git checkout` in the live checkout, which `loopd`'s worktrees avoid.

## Cheap experiment (under a day): card-replay benchmark

**Question.** If a pack had been attached at claim time, would it have contained what the agent then needed? This tests gem 1 and, with a variant, gem 3.

**Data.** The live tasks table: 824 cards, 485 evidence comments, 131 answered decisions, plus the events ledger for timestamps. Work on a copy of the database.

**Build (about 5 hours).**
1. For each closed card C with a claim time t, list the artefacts that existed before t: earlier cards, their evidence comments, answered decisions, lessons. Drop anything stamped after t. That stops leakage.
2. Ground truth for C: the items its own evidence and diff actually used. Use three cheap proxies: (a) short card IDs and decision IDs mentioned in C's evidence comments; (b) file paths in C's diff that earlier cards also touched; (c) for decision cards, the tag or project of the decision it supersedes or repeats.
3. Query = C's title plus Accept line (the text an agent sees at claim).
4. Arms, each filled to a fixed budget (500, 1,000, 2,000 tokens): none; newest N in the same project; BM25 only (OR query); cosine only; hybrid as `search` ranks it; hybrid plus today's selector; hybrid plus a selector fixed as in "Needed fixes".
5. Metrics: recall of ground-truth items within budget; tokens spent per item found; share of packs containing at least one applicable answered decision.
6. Run it as a script beside `benchmarks/bench_get_context.py`. Commit the JSON result and the 20 worst misses.

**Decision rule, written in advance.** If the best arm finds at least 25% more ground-truth items than "newest N in the same project" at the 1,000-token budget, build the claim-time pack. If it beats it by under 10%, delete the selector and keep only the FTS and cosine search. In between, run it live on ten cards and compare the evidence comments.

**Variant for gem 3 (2 hours).** Leave-one-out over the 131 answered decisions in time order. For each, retrieve the nearest earlier answered decisions and ask whether the top-1 neighbour's chosen option (or its project) predicts the actual answer better than "always the recommended option". Both numbers are cheap to compute.

**Pitfalls.** Evidence comments often cite things in prose, so the proxies undercount. Treat results as relative between arms, not as an absolute hit rate. Many cards are one template, so check the arms on a de-duplicated subset too. Record which embedder was used (MiniLM or the hash fallback).

## Cost of keeping, in one table

| Item | Lines | Dependency | Maintenance cost |
|---|---|---|---|
| Packer and search (selector, `_search.py`, search path in `_impl.py`) | about 1,000 | numpy | Medium. Needs the fixes above |
| `repo_map.py` | 286 | none | Low |
| `sandbox.py` approval rule and profile builder | about 300 of 2,345 | optional anthropic | Low once extracted |
| Codec stack | about 460 | numpy | Wasted: runs on every store |
| Ramanujan prior and prefetcher | about 700 | numpy | Wasted: runs on every search |
| Adapters, integrations, executors | about 2,600 | langchain, llama-index, anthropic | High for no users |
| MiniLM embedder | 313 | torch via sentence-transformers (extra) | Heavy install; keep optional |

## Not proven

- I ran nothing. The test venv has no numpy. Findings 1 to 5 come from reading the code. They are precise, but I have not shown them on data.
- I did not open the live database. I cannot say which embedder it used, how many `access_log` rows exist per memory, or whether `sleep` compaction deleted anything useful in 3,670 cycles.
- I did not check whether the selector would help once fixed. The only committed benchmark does not exercise it.
- The claims in the papers (17x compression, 3.8x IVF-RFT speedup, +4 to +16pp over DCT, 17 ms p50 at 50,000 memories) are not reproducible from this repo. Only one benchmark JSON is committed, and the ROADMAP's R0, R0b and R0e result files are missing.
- Comparisons to late-2026 tools (Claude Code auto memory, Aider's repo map, Mem0, Zep) are from general knowledge, not from a side-by-side run. Treat "commodity" as my judgement.
- Gem 3 rests on 131 answered decisions, and it has never been tried. It may reproduce past mistakes.
- "Frecency ranks the inbox better" is an assumption. Explicit priority and blocking may beat it.
- The FTS AND-semantics point follows from FTS5 documentation and the code. I did not run a query to confirm it on this schema.
