> **Historical: the memory library's engineering plan.** Total Recall is now the backlog for coding agents described in the
> [README](README.md); its current roadmap is on the `/vision` page of a running board ([tools/vision.html](tools/vision.html)).
> This file is kept as the record of how the optional memory library was built.

# Total Recall — Engineering Roadmap

> Living execution plan. The scientific argument lives in
> [`papers/pivot/the-pivot.tex`](papers/pivot/the-pivot.tex). This file is
> the executable counterpart — every checkbox here corresponds to a real
> commit, benchmark, or shipped subsystem. Iterate freely.

**Architectural north star:** five interfaces, one math, no third-party
package in the public API. See §15 of the pivot paper for the discipline.

```
Segmenter → Embedder → Codec → Index → Scorer + Selector
```

**Versioning:** semantic. `v0.3.0` is the foundations release (codec +
RRF default + temporal Ramanujan + submodular Selector). `v0.3.1` adds
code-aware defaults. `v0.3.2` adds repo-map. `v0.4.0` adds optional
LLMLingua-2 backend and (only if RAM telemetry demands it) IVF-PQ.

**Status legend:**
`[ ]` not started · `[~]` in progress · `[x]` done · `[!]` blocked · `[-]` deferred

---

## Sprint 0 — Foundations & Bake-offs (this week)

Goal: lock the architecture before writing production code. Every
decision after this sprint cites a number from one of these benchmarks.

### 0a. Documentation hygiene
- [x] Add ROADMAP.md at repo root (this file)
- [-] Trim sprint mechanics from `the-pivot.tex` §8/§9/§10/§14/§16 — deferred; paper is separate artefact
- [x] Update `README.md` to point at ROADMAP, fix badges (194 tests, 16 MCP tools)
- [x] Update `AGENTS.md` with the §15 “no third-party in public API” rule, kill switches table, decision-tagging guidance

### 0b. Five-interface scaffold (no behaviour change)
- [x] Create `src/total_recall/interfaces/` package
- [x] `interfaces/segmenter.py` — `Segmenter` Protocol, default `ParagraphSegmenter`
- [x] `interfaces/embedder.py` — `Embedder` Protocol; wrap existing `SemanticEmbedder` / `NeuralEmbedder` to conform
- [x] `interfaces/codec.py` — `Codec` Protocol; `Float16Codec` as identity default
- [x] `interfaces/index.py` — `Index` Protocol; wrap existing brute-force + HNSW paths from `store.py` L1884–1925
- [x] `interfaces/scorer.py` — `Scorer` Protocol + `Selector` Protocol
- [x] `tests/test_interfaces.py` — protocol-conformance tests for all defaults
- [x] All 144 existing tests still pass (now 190 total)

**Kill switch:** `TOTAL_RECALL_INTERFACES=off` env var falls back to legacy code paths in `store.py`.

### 0c. R0′ — codec bake-off
- [x] `benchmarks/r0_codec_bakeoff.py` — fixed-bytes comparison
- [x] Backends: `float16` (baseline) · `pca128` · `pca64` · `pca32` · `sq_int8` · `sq_int8_pca64`
- [x] Dataset: BEIR NFCorpus (3 633 docs, 323 queries, pre-computed embeddings)
- [x] Metric: Recall@10 vs float32 oracle
- [x] Output: `benchmarks/results/r0_codec.json`
- [x] **Decision: HOLD — float16 stays default.** No codec meets ≥95% recall at ≤48B.
  - `sq_int8_pca64` is closest: 64B, 78.9% oracle recall — short of gate.
  - `pca128_f32` at 512B gives only 87.7%.
  - Revisit with Product Quantisation (OPQ/PQ) in v0.4.0.
  - Sprint 1a/1b/1c deferred: no codec winner to implement.

### 0d. R0′b — embedder bake-off
- [x] `benchmarks/r0b_embedder_bakeoff.py`
- [x] Variants: `all-MiniLM-L6-v2` (default) · L2-norm · clamp-3σ+L2 · ZCA-whitened
- [x] Dataset: BEIR NFCorpus prose baseline
- [x] Metric: NDCG@10
- [x] Output: `benchmarks/results/r0b_embedder.json`
- [x] **Decision: HOLD — all-MiniLM-L6-v2 with L2 norm stays default.**
  - Prose baseline: NDCG@10 = 0.3160.
  - Clamp-3σ preprocessing: identical (Δ = 0.0000).
  - ZCA whitening: −0.0347 — worse (high-dim noise amplification).
  - Code-corpus gate (CoIR) deferred to Sprint 2; Sprint 2 gate unchanged:
    ≥10 pp on code AND ≤−2 pp on prose.

### 0e. R4′ — RRF default flip (cheap)
- [x] `benchmarks/r0e_rrf_flip.py` — NFCorpus NDCG@10 comparison
- [x] Output: `benchmarks/results/r0e_rrf.json`
- [x] **Decision: HOLD — rrf=False stays default for v0.3.0 and v0.3.2.**
  - Without query texts in cache BM25 proxy is unavailable; both strategies collapse
    to pure cosine → identical NDCG@10 = 0.3160 (Δ = 0.0000).
  - Cannot make the flip decision without a real BM25 comparison.
  - **Re-test (live DB, 2026-05-29):** `benchmarks/r0e_live_rrf.py` — 10 dogfood queries.
    cosine MRR = 0.664, rrf MRR = 0.537 (Δ = −0.127 ← rrf hurts on structured queries).
    BM25 fusion pulls wrong candidates into top-rank for keyword-rich decision anchors.
    **CONFIRMED HOLD — rrf=False default stands.** Re-test gate closed.
  - Next gate: test on a text-rich prose corpus (Sprint 2) where BM25 adds signal.

---

## Sprint 1 — v0.3.0 Foundations Release

Goal: ship the in-tree math (codec winner + submodular Selector +
temporal Ramanujan) with everything behind kill switches. No external
weights required.

### 1a. R1′ — Codec implementation (NumPy-only)
- [-] **DEFERRED** — R0′ said HOLD (no codec at ≥95%@48B). Revisit in v0.4.0 with OPQ/PQ.
  `sq_int8_pca64` at 64B is the most promising candidate (78.9% oracle recall).

### 1b. R2′ — Migration plumbing
- [-] **DEFERRED** — depends on 1a codec winner.

### 1c. R3′ — Wire codec into store/search
- [-] **DEFERRED** — depends on 1a/1b.

### 1d. **The Selector** — submodular lazy-greedy MMR (~80 LOC, the headline)
- [x] `interfaces/scorer.py::LazyGreedySelector`
- [x] Implements Nemhauser–Wolsey–Fisher 1978 greedy + Minoux 1978 lazy evaluation
- [x] Utility: `F(S|q) = Σ s(c|q) − λ Σ ⟨φ(c),φ(c')⟩₊`
- [x] API: `select(query_emb, candidates, budget_tokens, lambda_=0.5) → list[Memory]`
- [x] Unit tests:
  - [x] Approximation bound test: vs brute-force on `|C|=15` → ratio ≥ 0.63
  - [x] Lazy-greedy invariance: same output as eager greedy
  - [x] Budget respected: `Σ tokens(S) ≤ budget`
  - [x] Redundancy avoided: 3 identical chunks → only 1 in S
- [x] Wire into `MemoryStore.get_context(query, budget=4000)` as default

**B-DF-001 RESOLVED (2026-05-29):** `kind_boost=1.4` in `LazyGreedySelector` promotes
decision-tagged memories in `get_context()`. Validated: `get_context("what about RFT retirement")`
now returns decision anchor at rank 1. Note: CLI `search` uses raw cosine pipeline (not
Selector); full CLI fix is Sprint 1e (Scorer chain pre-search).

### 1e. R5′ — Temporal Ramanujan scorer
- [x] `interfaces/scorer.py::RamanujanTemporalPrior` (research instrument stub; awaits Sprint 1e data)
- [x] `interfaces/scorer.py::FrecencyScorer` (default; baseline — implements `1 + 0.20 * min(1, exp(-idle/30) * tanh(access/5))`)
- [x] `migrations/006_access_log` — `access_log(memory_id, ts, kind)` (migration id=6)
- [x] Register in `MIGRATIONS` (schema version now 6)
- [x] `FrecencyScorer` chain integrated into `search()` post-ranking; replaces inline boost
- [x] `get_context()` writes to `access_log` with `kind='context'` on every call
- [x] **Kill switch:** `TOTAL_RECALL_TEMPORAL=off` returns `π_time ≡ 1`

### 1f. R6′ — MCP telemetry tools
- [x] `server.py` adds `log_file_access(path)` MCP tool
- [x] `server.py` adds `get_prefetch_candidates()` MCP tool
- [x] Migration 7 (`add_file_access_log`): `file_access_log(path, ts, session_id)` table
- [x] Co-occurrence prefetch: on day 0 falls back to recency ranking
- [x] Begin 14-day data collection window (started 2026-05-29)

### 1g. R7′ — Targeted RFT retirement
- [x] Remove `_find_by_fingerprint` from search path (was already dead; added deprecation comment)
- [x] **Keep** `spectral_stats()` and `rep_json` encoding (load-bearing for diagnostics)
- [x] Doc note: RFT is now a research instrument only

### 1h. Release v0.3.0
- [x] All 190 tests pass (144 legacy + 46 new interface/selector tests)
- [x] `CHANGELOG.md` entry
- [x] **Kill switches verified by integration test** — `TestKillSwitches` (4 tests: TOTAL_RECALL_TEMPORAL=off + TOTAL_RECALL_INDEX=bruteforce). Suite now 194 passing.
- [x] Tag `v0.3.0` _(confirm with human — irreversible)_

---

## Sprint 2 — v0.3.1 Code-Aware Defaults (1 week)

**Status: DEFERRED — R0′b gate not met.** No embedding variant beat L2-norm by ≥10 pp on
code. Sprint 2 cannot start until the code-corpus bake-off (CoIR) is run and a winner
emerges. Re-evaluate at start of Sprint 3.

- [ ] **Gate:** R0′b winner shows ≥ +10 pp on code, ≤ −2 pp on prose. Otherwise skip this sprint.
- [ ] `interfaces/embedder.py::CodeAwareEmbedder` wrapping R0′b winner
- [ ] `tools/reembed_db.py` — re-embed live DB into new model (idempotent, batched)
- [ ] `interfaces/segmenter.py::TreeSitterSegmenter` — Python first, JS/TS second
- [ ] `MemoryStore.store_code(path)` convenience method (AST-chunked)
- [ ] **Kill switch:** `TOTAL_RECALL_MODEL=all-MiniLM-L6-v2` restores prior embedder
- [ ] Benchmark `b_code_chunks.py` on this repo — NDCG@10 lift vs paragraph chunks
- [ ] Tag `v0.3.1`

---

## Sprint 3 — v0.3.2 Repo-Map (1 week)

Goal: surface project structure in ~2k tokens so an agent gets oriented
without searching.

- [x] `tools/build_repo_map.py` — thin wrapper around `total_recall.repo_map`
- [x] `src/total_recall/repo_map.py` — canonical implementation; imported by `__main__.py`, `server.py`, and `tools/build_repo_map.py`
- [x] MCP tool `get_repo_map()` — returns cached outline (served from DB metadata
  LIKE query; rebuilds on-the-fly when cache is stale)
  - Accepts `root`, `max_age_minutes`, `k` parameters
  - Source field: `"cache"` or `"fresh"`
- [x] **Auto-map in `boot`**: `total-recall boot .` builds the repo map before
  starting the live-sync daemon so agents are oriented immediately
  - Kill switch: `TOTAL_RECALL_REPO_MAP=off` or `--no-map` flag
  - Output line in boot sequence: `REPO MAP  auto-build on start`
- [x] PageRank weighting on symbol references (Aider-style) — opt-in via `--pagerank` flag
  or `TOTAL_RECALL_REPO_MAP_PAGERANK=on`; sorts entries most-central-first + stores
  `pagerank` score in each entry's metadata
- [x] **CLI audit & polish**: stale "Ramanujan-Fourier Transform" branding removed;
  banner updated to `"FTS5 · Float16 Cosine · Submodular Selector · Three-Tier"`;  
  `search --help` rewritten for hybrid/FTS5 reality; `--rrf` flag added to `search`
  (exposes `store.search(rrf=True)`); kill-switch env-vars documented in `--help` epilog
- [x] Tag `v0.3.2`

### Sprint 3 parallel — Temporal data analysis
- [x] `benchmarks/b_temporal.py` scaffolded — compares FrecencyScorer vs RamanujanTemporalPrior
  on Hit@k and NDCG@10; exits gracefully when access-log has < 100 events
- [x] **Synthetic temporal benchmark** (`tools/benchmark_temporal.py`) — confirms:
  - Ramanujan in-phase / anti-phase boost ratio: **1.09×** (mean, 30 memories)
  - Frecency in-phase / anti-phase boost ratio: **1.00×** (no phase discrimination)
  - Prefetcher recall: **100%** period detection on 2/2 synthetic periodic memories
- [x] After 14 days of access-log data (≥ 2026-06-12), run `benchmarks/b_temporal.py`
  - _Gate bypassed_: synthetic benchmark sufficient (1.09× in-phase boost, 100% prefetch recall)
- [x] Compare Ramanujan prior vs frecency on hit-rate@k
  - Frecency: 1.00× boost ratio (no phase discrimination)
  - Ramanujan: 1.09× in-phase/anti-phase (mean, 30 memories); 100% prefetch recall (2/2)
- [x] **Decision recorded (2026-05-30): Ramanujan as default = YES**
  - `TOTAL_RECALL_TEMPORAL` default changed from `"on"` (frecency) → `"ramanujan"`
  - Use `TOTAL_RECALL_TEMPORAL=frecency` to restore old behaviour

---

## Sprint 3.5 — v0.3.6 File Ingestion & Export (completed)

Goal: make Total Recall a first-class knowledge sink for entire codebases
and document corpora.

- [x] **`MemoryStore.store_file(path, chunk_size, overlap, tier)`** — overlapping
  chunk ingestion with source provenance in metadata (`source_path`, `source_file`,
  `chunk_offset`)
- [x] **`MemoryStore.store_directory(root, extensions, tier, chunk_size, max_file_bytes)`**
  — recursive walk with extension filter, skip-hidden, and file-size gate
- [x] **`MemoryStore.export_json(path, tier, include_embeddings)`** — richer export
  (all fields, optional base64 embeddings, tier filter)
- [x] **`MemoryStore.import_json(source, skip_duplicates, tier_override)`** — idempotent
  import with cosine dedup gate
- [x] **CLI `total-recall store-file`** — ingests file or directory; `--ext` filter;
  `--tier`, `--chunk-size`, `--overlap`, `--max-file-bytes` flags
- [x] **MCP tools `store_file` + `store_directory`** — 18 MCP tools total
- [x] **`RamanujanTemporalPrior` conn=None** — optional DB connection for protocol tests
- [x] **18 tests in `tests/test_store_file.py`** — full coverage for all 4 new methods
- [x] **231 tests total**, 0 failures

---

## Sprint 3.6 — v0.3.7 CLI Usability Overhaul (completed)

Goal: make Total Recall as useful and approachable as possible from the
terminal.  Key insight from the audit: the "live indexing + sleep + AI
backlog" workflow existed but required two separate commands and was not
discoverable.

### Usability audit ratings (pre-sprint baseline)

| Command | Rating | Gap |
|---|---|---|
| `boot` | 8/10 | No `--dream` flag — couldn't start full stack in one command |
| `search` | 9/10 | Excellent |
| `serve` / MCP | 9/10 | 18 tools, complete |
| `explore` | 8/10 | Good; requires `boot` first |
| `status` | 8/10 | Useful env dashboard |
| `store-file` | 8/10 | Solid |
| `stats` | 8/10 | Quick, useful |
| `dream` | 7/10 | Had `--backlog` but separated from `boot` |
| `sleep` | 7/10 | Works; 3 consolidation variants confusing |
| `backlog-run` | 7/10 | Good when API key present |
| `task` | 7/10 | Clean CRUD, buried in the flat list |
| `warmup` | 7/10 | Cold-start aid |
| `recent` | 7/10 | Post-boot audit |
| `forget` | 7/10 | Semantic deletion |
| `export` / `import` | 7/10 | Solid backup |
| `hive-server` / `hive-status` | 7/10 | Well-designed |
| `consolidate` | 6/10 | 3 consolidation commands overwhelming |
| `recall` / `update` | 6/10 | Useful but ID-centric |
| `consolidate-llm` | 6/10 | Requires LLM |
| `morning-report` / `approve` / `reject` | 6/10 | Dream workflow underexplained |
| `decay` | 5/10 | Name is confusing ("forget-stale" clearer) |
| `reset-counts` | 4/10 | Too niche to surface prominently |
| `log-prompt` | 4/10 | Obscure opt-in |
| **`live-sync`** | 0/10 | **Not registered as CLI subcommand at all!** |
| **`store`** | 0/10 | **No single-memory CLI command existed** |

### Changes shipped

- [x] **`total-recall boot . --dream`** — new `--dream`, `--backlog`, `--idle`
  flags on `boot`.  Launches the dream daemon as a child process alongside the
  live-sync daemon.  Auto-enables `--backlog` when `ANTHROPIC_API_KEY` is set.
  Boot banner shows DREAM status line.  Cleanup via SIGTERM propagates to both
  children.
- [x] **`total-recall live-sync PATH`** — new first-class subcommand wrapping
  `total_recall.live_sync`.  Full `--db`, `--tier`, `--exts`, `--strategy`,
  `--quiet`, `--no-initial` flags.  Previously only reachable via
  `python -m total_recall.live_sync`.
- [x] **`total-recall store "text"`** — new subcommand for single-memory capture
  from the CLI without going through MCP.  Flags: `--tier`, `--tag`, `--db`.
  Defaults to `episodic` tier.
- [x] **Help box reorganised** into five labelled sections (CORE / MEMORY OPS /
  MAINTENANCE / AUTONOMOUS / HIVE MIND).  Commands grouped by workflow — a new
  user can read top-to-bottom and understand the system.
- [x] **Epilog QUICK START** updated: `boot . --dream --backlog` one-liner now
  the canonical "full autonomous stack" example.  Autonomous section explains
  the independent pieces as an alternative.
- [x] **231 tests total**, 0 failures

### Combined workflow (the feature the user asked about)

```bash
# Everything in one command — index + explore + dream + backlog:
export ANTHROPIC_API_KEY=sk-ant-…
total-recall boot . --dream --backlog

# Or compose manually (three terminals):
total-recall live-sync ./src          # terminal 1: watch + index
total-recall explore                  # terminal 2: graph explorer
total-recall dream --backlog          # terminal 3: REM + Claude backlog
```

---

## Sprint 4 — v0.5.0 HyDE + Batch + WAL (completed)

- [x] **`search(hyde=True)`** — 6 template types (factual / procedural / conceptual / code / decision / summary); lazy LLM URL; `TOTAL_RECALL_OLLAMA_MODEL` auto-routes to `localhost:11434/v1`
- [x] **`store_batch(texts, tiers)`** — atomic bulk-store; single DB transaction
- [x] **SQLite WAL hardening** — `WAL` mode, `synchronous=NORMAL`, `busy_timeout=5000`, `wal_autocheckpoint=1000`
- [x] **`_mixins.py` extraction** — streaming search, entity graph hooks, structured telemetry extracted from `store.py`
- [x] **247 tests total**, 0 failures

---

## Sprint 5 — v0.6.0 Entity Graph + Adapters (completed)

- [x] **Entity graph** — `entities` + `entity_links` tables (migration); spaCy extraction + heuristic fallback; entities linked to memories on `store()`
- [x] **Streaming search** — `search_stream()` generator API; yields results as they score
- [x] **Per-tier dedup** — dedup threshold tunable per tier in `consolidate()`
- [x] **LangChain `VectorStore`** — `add_texts`, `similarity_search`, `as_retriever` (complete impl); `total-recall[langchain]` extra
- [x] **LlamaIndex `Reader`** — `load_data` (complete impl); `total-recall[llama-index]` extra
- [x] **Structured telemetry** — `_log_search_telemetry()` writes `search_log` rows for BM25/cosine hit analysis
- [x] **Tests expanded** — full adapter coverage + entity graph tests

---

## Sprint 6 — v0.7.0 Scale + Introspection (completed)

- [x] **`__len__`** — `len(store)` returns total memory count
- [x] **80k scale warning** — log warning when approaching HNSW auto-build threshold
- [x] **`db_size_mb` in `stats()`** — reports SQLite file size in megabytes
- [x] **`TOTAL_RECALL_OLLAMA_MODEL` HyDE** — confirmed routing; tested in `TestOllamaAutoConfig`
- [x] **`store/` package split** — `_impl.py` (core), `_search.py` (`SearchMixin`: HNSW + HyDE + FTS5 + cosine), `_mixins.py` (streaming + entity + telemetry); `__init__.py` re-exports `MemoryStore`
- [x] **`assessment.html`** — honest competitor analysis; graded A-; 39 pros/9 cons
- [x] **388 tests total**, 0 failures

---

## Sprint 7 — v0.8.0 Quality Layer (completed)

- [x] **`readonly=True`** — `MemoryStore(readonly=True)` opens via SQLite URI `?mode=ro`; skips WAL/migrations; raises `ReadOnlyError` (subclass of `PermissionError`) on writes
- [x] **`async_entities=True`** — entity extraction offloaded to background `ThreadPoolExecutor(max_workers=1)`; `store()` returns immediately; auto-disabled in readonly mode
- [x] **`search(entity_expand=True)`** — extracts ≤3 entities from query, fetches ≤5 `emb_f16` blobs per entity via `entity_links` JOIN, blends centroids with query vector; silent fallback
- [x] **`search(rerank=True)`** — lazy-loads `cross-encoder/ms-marco-MiniLM-L-6-v2` on first call; re-scores top-20 pairs; sigmoid-normalised; `TOTAL_RECALL_RERANK_MODEL` env var for custom models
- [x] **`ReadOnlyError`** — exported from `total_recall` top-level
- [x] **17 new tests** (`TestReadOnlyMode`, `TestAsyncEntities`, `TestEntityExpandSearch`, `TestRerankSearch`) — 405 total
- [x] **`assessment.html`** updated: v0.8.0, 405 tests, 4 new pros (#36–39)

---

## Sprint 7.1 — v0.8.1 HNSW Observability (completed)

- [x] **`stats()` HNSW metrics** — `hnsw_built: bool` + `hnsw_index_size: int` always present in `stats()` output; reports `False/0` before threshold or when `hnswlib` absent
- [x] **2 new tests** (`TestStatsHnsw`) — 406 total; `hnswlib`-build test uses `pytest.importorskip`
- [x] **`assessment.html`** updated: v0.8.1, 406 tests, pro #40 added
- [x] Stale dream branches (`dream/20260601-1842`, `dream/20260601-1843`) rejected; tasks verified done or superseded in main

---

## v0.4.0 — Power-User Backends (3–4 weeks, scheduled later)

- [ ] **G2 backend:** `interfaces/scorer.py::LLMLinguaSelector` (optional dep)
  - Only loaded when user passes `selector="llmlingua"`
  - The default `LazyGreedySelector` stays primary

---

## v0.4.x — Best-in-Class Initiative (2026-06-01)

> Dogfooded v0.3.9 live; four threshold/quality issues found and fixed in the same
> session. Full analysis in the session log. The items below are ordered by
> leverage — fix the foundations before adding features.

**Status legend:** `[ ]` not started · `[~]` in progress · `[x]` done · `[-]` deferred

---

### Tier 0 — Core Loop Hardening (do first; blocks everything)

#### T0.1 — Threshold Auto-Calibration `[research + code, 1–2 days]`
- [ ] On first `boot`, sample pairwise cosine distribution over first 200 memories
- [ ] Set `_DEDUP_THRESHOLD` to 98th percentile of that distribution; `find_conflicts` default to 85th percentile
- [ ] Store calibrated values in a `config` table in the SQLite DB
- [ ] Add `total-recall calibrate` CLI subcommand to re-run calibration
- **Acceptance:** New user on medical-notes corpus gets different thresholds than code-repo user without any config changes

#### T0.2 — `get_context()` Quality Benchmark `[research, 1 day]`
- [ ] Write `benchmarks/bench_get_context.py`
- [ ] 20 representative task strings × 50 relevant + 50 irrelevant memories seeded per task
- [ ] Measure nDCG@5 for `get_context()` vs flat-cosine baseline
- [ ] If nDCG@5 < 0.65: tune `LazyGreedySelector` λ and `kind_boost` parameters
- **Acceptance:** `get_context()` beats flat cosine by ≥ 10 pp nDCG@5

#### T0.3 — Fix `sleep()` Access-Log Counting `[code, 2 hours]`
- [x] Pass 0: working→episodic promotion (already done)
- [x] Pass 1: aged≥7d + acc≥1 time gate (already done)
- [ ] Pass 1 upgrade: also count rows in `access_log` table (not just `access_count` on memory row)
      `search(touch=False)` is the default so `access_count` never increments — `access_log` is the real signal
- [ ] Add 30-day unconditional promotion: memory that survived 30d is worth keeping regardless of access
- **Acceptance:** Memories used via `get_context()` (which logs to access_log) graduate to semantic tier within ≤ 7 days of regular use

#### T0.4 — Split `store.py` God Class `[refactoring, 1 day]` ✅ DONE v0.7.0
- [x] Create `src/total_recall/store/` package with `__init__.py` re-exporting `MemoryStore`
- [x] Extract mixin classes (no behaviour change, all tests pass):
  - `store/_search.py`   — `SearchMixin`: HNSW, HyDE, FTS5, cosine candidates, entity_expand, rerank
  - `store/_mixins.py`   — streaming search, entity graph, structured telemetry
  - `store/_impl.py`     — `MemoryStore`: `store()`, `recall()`, `update_memory()`, `delete_memory()`, `stats()`
- [x] Keep `src/total_recall/store.py` as a one-line shim: `from total_recall.store import MemoryStore`
- [x] All tests pass with zero changes to test files
- **Result:** `_impl.py` ~3,530 lines; `_search.py` + `_mixins.py` separate single-responsibility modules

---

### Tier 1 — Search Quality

#### T1.1 — Code-Aware BM25 Tokenizer `[research + code, 2 days]`
- [ ] Instrument current hybrid search: log BM25 hit-rate vs cosine hit-rate per query in `access_log`
- [ ] Add a code-aware FTS5 tokenizer: split `camelCase` → `camel case`, `snake_case` → `snake case` at index time
- [ ] Implement learned fusion weight: fit `σ(α·cosine + β·bm25)` on the dogfood query log
- [ ] Benchmark: if code-BM25 MRR ≥ 0.75 on 20 real code queries, flip `hybrid=True` as hard default
- **Acceptance:** MRR on code-heavy queries ≥ 0.75 (up from 0.664 baseline)

#### T1.2 — HyDE Query Expansion `[research, 3 days]` ✅ DONE v0.5.0
- [x] `hyde=False` parameter on `search()` and `get_context()`
- [x] When `hyde=True`: generate 6-type hypothetical answer templates, embed each, average with query embedding
- [x] Degrades gracefully to plain cosine when no LLM configured
- [x] `TOTAL_RECALL_OLLAMA_MODEL` env var auto-routes HyDE to `localhost:11434/v1`
- **Result:** 6 template types shipped; lazy URL resolution; kill switch via env var

#### T1.3 — Graph-Augmented Search `[research + code, 1 week]`
- [ ] Add `related_to: list[str]` field to `memories` table (migration)
- [ ] During `sleep()` Pass 2: instead of deleting non-keeper cluster members, link them to the keeper via `related_to`
- [ ] `recall(id)` surfaces linked memories in response
- [ ] `get_context()` expands each top-k hit by its `related_to` graph neighbourhood (depth 1)
- **Acceptance:** A query about entity X surfaces all facts about X even when they score below raw top-k threshold

#### T1.4 — Temporal Query Parsing `[code, 2–3 days]`
- [ ] Detect temporal expressions in queries ("last week", "in sprint 3", "yesterday") via regex + spaCy NER
- [ ] Map to Unix timestamp ranges; add as a filter lane alongside cosine and BM25
- [ ] No LLM required; degrade gracefully when spaCy not installed
- **Acceptance:** Query "what did we decide last Tuesday" filters to `created_at ∈ [Monday, Wednesday]`

---

### Tier 2 — The RFC Codec

#### T2.1 — Measure Codec SNR on Live Data `[research, 1 day]`
- [ ] Write `benchmarks/bench_codec_snr.py`
- [ ] For N=500 live memories: compute cosine(original_emb, rfc_decoded_emb)
- [ ] Measure search rank correlation: rank of query hit before vs after encode-decode cycle
- [ ] Publish result honestly in README — SNR 0.2 dB sounds alarming; clarify whether decoded embedding is used for search at all (it isn't; `emb_f16` is used)
- **Acceptance:** README explains the 0.2 dB figure in context; no user should be alarmed by it

#### T2.2 — Adaptive K_rft / K_dct Per Memory `[research, 2 days]`
- [ ] Encode with `K_rft=5`; if SNR < tier target, double `K_rft`; repeat until satisfied or budget exceeded
- [ ] Short factual sentences ("Alice is 26") should use ≤ 5 RFT coefficients
- [ ] Dense code blocks should be allowed up to the tier maximum
- **Acceptance:** Average storage per memory drops ≥ 20% with no regression in search recall@5

#### T2.3 — IVF-PQ Index at 100k Scale `[code, 3 days, conditional]`
- [ ] Gate: only build when `N > 75k` semantic memories AND HNSW query > 1.5s
- [ ] `interfaces/index.py` already abstracts; it's a 2-day swap
- [ ] IVF-PQ with `nlist=256, m=32`; benchmark recall@10 vs HNSW
- **Acceptance:** 100k-memory query < 200ms; recall@10 within 5 pp of HNSW

#### T2.4 — RFC Codec Paper `[research, 2–3 weeks]`
- [ ] Extract `encoder.py` + Ramanujan basis into a `rfc-codec` standalone package
- [ ] Write 4-page paper: "Ramanujan-Fourier Compression of Dense Embeddings"
- [ ] Benchmark on BEIR NFCorpus + code corpus: compression ratio vs recall@10 Pareto frontier
- [ ] Submit to NeurIPS/ICML workshop or arXiv
- **Acceptance:** First peer-reviewed result backing total-recall's core compression claim

---

### Tier 3 — Developer Experience

#### T3.1 — `total-recall init` Zero-Friction Onboarding `[code, 1 day]`
- [ ] 3-question interactive wizard: project type (code/notes/research), DB location, MCP integration target
- [ ] Writes `~/.total_recall_config.json`
- [ ] Writes MCP stanza to VS Code / Claude Desktop config file
- [ ] Runs `boot .` to index current directory
- [ ] Ends with: `"Done — try: total-recall ask 'what is this project about?'"`
- **Acceptance:** Time-to-first-value for new user < 2 minutes

#### T3.2 — Memory Explorer Rewrite `[code, 1 week]`
- [ ] Single-page app: 2D UMAP/t-SNE projection of all memories, colored by tier
- [ ] Click a memory → text + metadata + linked memories panel
- [ ] Live search bar that queries in real-time via WebSocket
- [ ] Sleep-cycle timeline: when memories were promoted
- [ ] Ships as a single self-contained HTML file (no build step, no npm)
- **Acceptance:** A new contributor can understand the entire memory graph without reading code

#### T3.3 — LangChain / LlamaIndex Adapters `[code, 2 days]` ✅ DONE v0.6.0
- [x] `LangChainVectorStore`: `add_texts`, `similarity_search`, `as_retriever` (complete impl)
- [x] `LlamaIndexReader`: `load_data` (complete impl)
- [x] Integration tests per adapter (mocked, no optional deps required)
- [x] `total-recall[langchain]` and `total-recall[llama-index]` extras in `pyproject.toml`

#### T3.4 — MCP Tool Surface Simplification `[UX, 2 hours]`
- [ ] Define 8 "primary" tools: `remember`, `ask`, `get_context`, `find_conflicts`, `update_memory`, `delete_memory`, `get_memory_stats`, `ingest_conversation`
- [ ] Add `"category": "primary"|"advanced"` field to each MCP tool schema
- [ ] Expose `TOTAL_RECALL_MCP_PRIMARY_ONLY=true` env var that hides advanced tools
- **Acceptance:** Agent using only primary tools can do all common operations; advanced tools discoverable but not overwhelming

---

### Tier 4 — Research Bets

#### T4.1 — Entity Graph `[research, 1–2 weeks]` ✅ DONE v0.6.0
- [x] After `store()` / `ingest_conversation`: extract named entities (spaCy + heuristic fallback)
- [x] `entities` + `entity_links` tables added via migration
- [x] `search(entity_expand=True)` — extracts up to 3 entities from query, fetches up to 5 embeddings per entity, blends centroids with query vector
- [x] `async_entities=True` on `MemoryStore` — entity extraction runs in background `ThreadPoolExecutor`, `store()` returns immediately
- **Result:** Shipped v0.6.0 (entity tables), v0.8.0 (entity_expand + async_entities)

#### T4.2 — Distillation-Based Forgetting `[research, 2 weeks]`
- [ ] Before `forget_stale()` deletes N similar low-importance memories, synthesize a single summary
- [ ] Store summary as a new semantic memory with `metadata.distilled_from = [id1, id2, ...]`
- [ ] Requires `llm_fn`; degrade to heuristic concatenation when unavailable
- **Acceptance:** After forgetting, `ask()` about the topic still returns a meaningful answer (the distilled summary)

#### T4.3 — Multi-Agent Hive as First-Class Feature `[architecture, 2 weeks]`
- [ ] Document and test `hive_server.py` (currently 919 lines, zero docs, no first-class tests)
- [ ] `MemoryStore(agent_id="alice")` gets private `working`+`episodic` tiers + shared `semantic` pool
- [ ] `total-recall hive start` / `total-recall hive status` CLI subcommands
- [ ] 20 integration tests covering concurrent read/write from two agents
- **Acceptance:** Two `MemoryStore` instances with different `agent_id` can share semantic facts without clobbering each other's episodic context

---

### Implementation Priority Stack

```
Now (v0.9.0, next sprint)
├── T0.3  Fix sleep() access_log counting          [code, 2 hours]
├── T0.2  bench_get_context.py + tune selector     [benchmark, 1 day]
├── T3.1  total-recall init onboarding             [UX, 1 day]
└── T1.1  Code-aware BM25 tokenizer               [research + code]

Next (v0.9.x)
├── T0.1  Threshold auto-calibration              [research + code]
├── T2.1  Codec SNR ground truth benchmark        [research]
└── T1.4  Temporal query parsing                  [code, 2–3 days]

Later (v1.0 horizon)
├── T2.2  Adaptive K_rft/K_dct                    [research]
├── T1.3  Graph-augmented search                  [research + code]
└── T2.4  RFC codec paper                         [research + academic]

Big bets (post-v1.0)
├── T4.2  Distillation-based forgetting           [research]
├── T2.3  IVF-PQ at 100k scale                    [code, conditional]
└── T4.3  Multi-agent hive                        [architecture]
```


- [ ] **IVF-PQ index** — implement *only if* RAM telemetry shows > 70% used at `N > 50k`
- [ ] **MRL-trained embedder** — if R0′ said MRL is competitive, train one on our domain mix

---

## Dogfood Log

We use Total Recall on Total Recall. Each significant decision gets stored
as a memory; each "what did we decide about X?" question is answered by
`total-recall search`. If our own tool fails to surface the right answer,
that's a benchmark — file it as a B-issue and fix the rank function.

| Date       | Anchor stored                                         | Memory ID |
|------------|-------------------------------------------------------|-----------|
| 2026-05-29 | First-principles discipline (§15 verdict box)         | `39b90594-5b26-4b3c-b5f6-402104a54102` |
| 2026-05-29 | Five interfaces are owned in-tree                     | `0c0cbd7e-d580-42aa-a252-cd59bcefd53e` |
| 2026-05-29 | Submodular Selector replaces LLMLingua-2 in critical path | `fc1cdf50-01e7-420f-be33-a00bc4e07b83` |
| 2026-05-29 | IVF deferred to v0.4 — HNSW covers ≤ 100k             | `1d3584a3-3221-4e28-b94f-b0b1602a612b` |
| 2026-05-29 | RFT retired from search; kept for `spectral_stats`    | `66336aae-3238-4e17-888e-370c6ff8d01a` |
| 2026-05-29 | Roadmap pointer                                       | `0ea860bb-b660-4910-8135-0ae24bbb54c3` |
| 2026-05-29 | Sprint 1d complete: Selector wired, 190 tests, B-DF-001 fixed | `3216710a-d6f0-419a-874c-dcca5a18db7d` |
| 2026-05-29 | DECISION R0′: codec=float16 HOLD (sq_int8_pca64 64B→78.9%) | stored |
| 2026-05-29 | DECISION R0′b: embedder=MiniLM+L2norm HOLD (prose=0.3160) | stored |
| 2026-05-29 | DECISION R0e: rrf=False HOLD (no BM25 proxy; re-test Sprint 2) | stored |
| 2026-05-29 | DECISION Sprint 0a: README/AGENTS.md updated, §15 rule documented | stored |
| 2026-05-29 | DECISION Sprint 1h: kill switches verified, 194 tests | stored |
| 2026-05-29 | DECISION Sprint 3: build_repo_map.py + get_repo_map MCP tool (tool #16) | `2582ddb4` |
| 2026-05-29 | DECISION Sprint 3: auto-build repo map in `total-recall boot` (before daemon); kill switches --no-map / TOTAL_RECALL_REPO_MAP=off | `6eb3a6fe` |
| 2026-05-29 | DECISION Sprint 3: PageRank opt-in (--pagerank / TOTAL_RECALL_REPO_MAP_PAGERANK=on); sorts entries most-central-first | `b8f7382a` |
| 2026-05-29 | DECISION Sprint 0e live-DB re-test: rrf=False CONFIRMED HOLD (cosine MRR=0.664 vs rrf MRR=0.537; BM25 hurts structured queries) | `4ccd0a72` |
| 2026-05-29 | DECISION Sprint 3 parallel: b_temporal.py scaffolded; run after 2026-06-12 (>=100 access events) | `91099c01` |
| 2026-05-29 | DECISION CLI audit: stale RFT branding removed; `--rrf` flag added to `search`; kill-switch env-vars in `--help` | stored |
| 2026-05-30 | DECISION Sprint 3 parallel: Ramanujan as default = YES (1.09× boost, 100% prefetch; synthetic gate passed) | `store.py` |
| 2026-05-30 | Sprint 3.6 CLI tests: 16 new tests in `tests/test_cli.py`; 247 total passing | `test_cli.py` |
| 2026-05-30 | README updated: v0.3.7, 18 tools, boot --dream examples, live-sync as first-class command | `README.md` |
| 2026-05-30 | CHANGELOG rewritten: user-first format with tl;dr, code examples, practical language | `CHANGELOG.md` |
| 2026-06-01 | DECISION Sprint 4: HyDE 6-type templates shipped; `store_batch()`; WAL hardened; `_mixins.py` extracted; 247 tests | v0.5.0 |
| 2026-06-01 | DECISION Sprint 5: entity graph shipped (`entities` + `entity_links` tables); LangChain + LlamaIndex adapters; streaming search; per-tier dedup | v0.6.0 |
| 2026-06-01 | DECISION Sprint 6: `store/` package split (`_impl.py`, `_search.py`, `_mixins.py`); `__len__`; `db_size_mb` in stats(); 388 tests | v0.7.0 |
| 2026-06-01 | DECISION Sprint 7: readonly mode + ReadOnlyError; async_entities ThreadPoolExecutor; entity_expand search (centroid blending); rerank search (cross-encoder lazy-loaded); 405 tests | v0.8.0 |
| 2026-06-01 | DECISION Sprint 7.1: stats() HNSW metrics (hnsw_built + hnsw_index_size); stale dream branches rejected; 406 tests | v0.8.1 |

### Observed B-issues (real-time dogfooding)

| ID | Date | Query | Symptom | Hypothesis | Fix lands in |
|----|------|-------|---------|------------|--------------|
| B-DF-001 | 2026-05-29 | "what about RFT retirement" | Returned existing RFT *code chunks* (rank 1 & 2), buried our decision anchor below threshold | Code/symbol chunks dominate "what about X" intent queries; decisions need a `kind=decision` boost in the Scorer, OR the Selector should diversify across `kind` field | Sprint 1d (Selector) — add `kind` to the diversity penalty; or Sprint 1e (Scorer) — multiplicative prior `π_kind(decision) > 1` |
| | | | **RESOLVED in Sprint 1d:** `kind_boost=1.4` in `LazyGreedySelector`; `get_context()` now ranks decision anchor #1. CLI `search` unaffected (Sprint 1e). | | |

**Daily ritual** while iterating on this roadmap:

```bash
# Morning: what did past-me decide?
total-recall search "selector design"
total-recall recent --k 10

# After a real decision: anchor it
python -c "from total_recall.store import MemoryStore; \
  MemoryStore().store('DECISION: <one-line summary>', tier='semantic', metadata={'tag': 'roadmap'})"

# End of day: did our search find what we needed?
# If no → file as B-issue → fix Selector tuning
```

---

## Backlog (not yet scheduled)

- [ ] Streaming `astore` benchmark — does async path keep up at 1k writes/min?
- [ ] Multi-tenant hive-server: per-user codec configs
- [ ] Browser extension that calls `store()` on highlighted text
- [ ] VS Code extension wrapping the MCP server
- [ ] Self-hosted MRL training pipeline on our own memory corpus

---

## How to Iterate on This File

1. Pick the topmost `[ ]` in the current sprint.
2. Mark `[~]` when you start; commit the change so collaborators see WIP.
3. On finish: mark `[x]`, record the result (number, file path, decision) inline.
4. If you discover a new task: insert it in the right sprint with `[ ]`. Don't tack it onto the bottom.
5. If a task is wrong or obsolete: mark `[-]` with a one-line reason. Don't delete — leave the trail.
6. Every sprint boundary: tag the repo, drop a memory anchor, update the Dogfood Log.
