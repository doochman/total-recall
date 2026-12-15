# Total Recall: vision and roadmap (December 2026 review)

> **Superseded on 13 December 2026 by the vision page `tools/vision.html`** (served by the Explorer at `/vision`, the "Plan" button on the board).
> That page keeps most of this review but reads the usage record differently: memory goes into the files agents already read, and the vector
> engine becomes an optional library. This file stays as the input it was.

> A proposal, not a decision. It was written from two read-only reviews run on 2026-12-10: one of the original memory engine
> and one of the newer board and loop. Nothing here has been run or measured anew. Each claim names the file it rests on,
> and the "Not proven" section lists what was not checked.

## 1. Where we are, judged by the code

Total Recall began as a **memory layer for agents**: a SQLite store with hybrid search (MiniLM cosine plus FTS5 BM25),
three tiers, sleep and decay, an RFC "Ramanujan" codec, a submodular selector, an MCP server and the Hive REST API.

Over the last few months it became something else: **a local-first board that coding agents work through, run from a
phone.** The new pieces are these:

- **Cards written as work contracts.** Each card needs an Accept line, a linter checks it, and cards carry a model tier
  (`task_schema.py`, `docs/HARNESS.md`).
- **Claims with leases.** Decisions are raised as cards with options. Evidence and diffs are attached to the card.
- **A loop you can run away from the desk.** `tools/loopd.py` runs `claude -p` in a worktree under `~/tr-work`, pushes
  only to `tr/` branches, and is controlled from the phone page, Discord and ntfy.
- **A runner for local models.** `tools/backlog_runner.py` lets a small model take `local` cards, with a check that
  decides when a card is done.
- **A shared board.** Owners and guests reach it behind `tailscale serve`.

**The gap: the two halves barely touch.** `backlog_runner.py`, `loopd.py` and `task_*.py` never call `search`,
`get_context` or `sleep`. The memory engine and the board share a database file and nothing else. As it stands, this is
two products in one repo.

## 2. Vision

> **Total Recall is the work memory for coding agents. It holds what to do next, how to tell when it is done, and what
> was learned last time. It runs on your machine, and you can steer it from your phone.**

Everyone running coding agents at the end of 2026 has the same three problems:

1. **Agents start cold.** Every session re-learns the repo, the past decisions and the dead ends.
2. **"Done" is the agent's own claim.** Nobody checks it, so a person has to.
3. **Unattended runs are unsafe or opaque.** They push to the wrong place, spend without limit, and leave no audit trail.

GitHub Issues and Linear track work, and vector databases store embeddings. Neither gives you **a card that arrives with
its own context, finishes only when a check passes, and leaves behind memory for the next card.** That loop is the
product. Every component either feeds it or goes.

**Principles**
- **Memory serves the work.** A memory feature earns its place by improving a card's outcome, measured on our own data.
- **Done is proven.** An Accept line becomes a runnable check wherever it can.
- **People decide.** Merges, decisions and anything shared or outward-facing need a person. This is the DreamSandbox
  rule, extended to everything.
- **Local-first and fail-closed.** A single SQLite file, nothing leaves the machine by default, and sharing is off until
  it is configured.
- **Complement GitHub, don't replace it.** Cards link to branches and PRs, and checks report back.

## 3. Keep, simplify, let go

| Component | Verdict | Why |
|---|---|---|
| `store/_impl.py` hybrid search, `ask`, float16 embeddings | **Keep** | It is the memory. Split the 3,800-line file over time; don't rewrite it. |
| `embedders.py` (MiniLM plus fallback) | **Keep** | The ROADMAP embedder bake-off found nothing better. |
| Tiers, `sleep`, decay | **Keep, but reframe** | Use tiers as a retention policy (session, project, permanent), not as compression levels. |
| `live_sync.py`, `repo_map.py` | **Keep** | Indexing the repo is how an agent stops starting cold. |
| Hive REST API and the MCP server | **Keep** | They are the contract. Generate the tool list and count from `_TOOLS`. Today the docs give 16, 18, 26 and 31. |
| Task board, schema, linter, tiers, leases, decisions, evidence | **Keep** | This is the differentiated part. |
| `loopd`, worktrees, `tr/` branches, the phone page | **Keep and harden** | See R1 below. |
| `backlog_runner.py` (local models) | **Keep** | Cheap models on cheap cards, with a check, is the right economics. |
| `people.py` (identity for sharing) | **Keep and harden** | It trusts the `Tailscale-User-Login` header. Verify identity instead. |
| `get_context` and `LazyGreedySelector` | **Simplify** | The only committed benchmark (`bench_get_context.json`) is a tie with the baseline: 0 wins, 20 ties, 0 losses at nDCG@5 0.907. Keep `get_context` as the API. Make the selector prove itself on real cards or switch it off. |
| Ramanujan temporal prior | **Simplify** | It is the default without a committed ablation. Default to frecency until one shows a gain. |
| `sandbox.py` DreamSandbox (2,345 lines) | **Simplify, then fold in** | It overlaps loopd and the runner. Keep its approval rule. Make "dreaming" mean idle-time cards on the same board, not a second loop. |
| `adapters/` and `integrations/` (LangChain, LlamaIndex) | **Simplify** | They are two parallel copies, and both define `TotalRecallMemory`. Keep one. |
| `_telemetry.py`, `_usage.py`, PRICING.md | **Simplify** | Confirm in code that nothing leaves the machine, and say so in the README. Park pricing until there is a product to price. |
| `encoder.py` RFC codec, `snr_db`, `dominant_period`, fingerprint | **Let go from the product** | Search uses float16, and the codec bake-off was HOLD. Semantic-tier SNR is about 0.2 dB. Tool replies should stop advertising "17× compression". Keep the code behind a flag only until the column is migrated away. |
| "DUST H1 conjecture", `papers/` | **Let go from the repo** | No committed benchmark supports H1. Move the papers to a research repo. |
| `prefetcher.py` and the file-access prefetch tools | **Let go (probably)** | There is no measurement, and callers have not been checked. |
| Benchmarks cited in ROADMAP but missing (`r0_codec.json`, `r0b_embedder.json`, `r0e_*.json`) | **Commit them or drop the citations** | — |

## 4. Roadmap

Order matters more than dates. Each release has a gate, and a release is not done until its gate is met.

### R0: one story (about one week)
- A single source of truth for counts. Generate the MCP tool list and test count in CI, then fix the README, AGENTS.md
  and this file to match.
- Rewrite AGENTS.md. Stale entries include the `rfc-memory/` layout, old machine-specific paths, `rfc_memory` config,
  the "18 tools" section, and SNR figures that contradict each other.
- Retire the November ROADMAP.md: done, it is `docs/archive/ROADMAP-memory-library.md`; the roadmap is in `docs/ARCHITECTURE.md`.
- Turn personal defaults into configuration: the default actor name and the Command Center URLs and scripts in
  `loopd.py:665-669`.
- **Gate:** a new user can read the README and AGENTS.md without meeting a number the code contradicts.

### R1: safe to leave running (about two weeks)
- **Verify identity, don't trust headers.** Use `tailscale whois` on the peer, or make the Explorer reachable only through
  the proxy.
- **Fail closed.** With no `TR_BOARD_OWNERS` set, sharing is refused rather than open to all.
- **Fix the Hive token.** loopd should send the Hive token. Reviewer 2 suspects its calls fail when `HIVE_SECRET` is set;
  this is unverified.
- **Limit each run.** Add a spend cap and a wall-clock cap per run, plus one kill switch on the phone page.
- **Audit everything.** Each remote prompt, claim and push goes to the audit log with the token's actor.
- **Gate:** tests cover a forged header, an unset owners list, a wrong token and a capped run.

### R2: close the memory loop (about three weeks; this is the product)
- **On claim:** `get_context(card title + Accept + files)` goes into the agent's prompt, through the Hive and MCP
  (`claim_task` returns the context).
- **On done:** evidence, the diff summary and any decision are stored as memories tagged with the card id and project.
  Decisions get the existing `kind_boost`.
- **On release:** the blocker is stored, so the next agent sees "tried X, failed because Y".
- `sleep()` promotes lessons that recur across cards into the project tier.
- **Gate:** a benchmark of 30 or more real cards replayed with and without context, measuring first-try Accept rate and
  tokens spent. Commit the JSON. If context does not help, find out why before going further.

### R3: done means a check passed (about two weeks)
- An optional `check:` field on a card: a command loopd runs after the agent finishes. "Done" requires it to pass.
  The local runner already works this way.
- Attach the diff, the test output and screenshots automatically.
- A card moves down a tier automatically once the same recipe has passed three times, as HARNESS.md already says.
- **Gate:** every `local` and `capable` card in the board's own backlog carries a check.

### R4: meet agents where they work (about three weeks)
- **GitHub both ways.** A card opens a PR from `tr/<card>`. PR checks and review comments come back as card evidence.
  Issues can be imported and exported.
- **MCP pairs for any agent host:** `claim_task`, `post_evidence`, `raise_decision` and `release_task`. These cover
  Claude Code, Copilot, Cursor and local models.
- Make `total-recall init` set up a board, a loop and a phone link in one go.
- **Gate:** someone outside this machine installs it and runs one card end to end from a phone.

### R5: let go (runs alongside R2 to R4)
- Remove the RFC codec from the store and tool replies, with a migration that drops `rep_json` and the fingerprint.
- Move the papers out. Merge the adapter copies.
- Fold DreamSandbox into the board as idle-time cards.
- Split `__main__.py` (6,964 lines) and `store/_impl.py` (3,816 lines).
- **Gate:** the test count does not fall, and `bench_get_context` holds.

### Later, only if R2's numbers justify it
- Team boards across machines, with the Hive as a shared server.
- A hosted option.
- Retrieval tuning, such as HyDE and re-ranking, measured on the card replay benchmark rather than a toy corpus.

## 5. Not proven

- No tests, benchmarks or services were run for this review.
- These were not verified: the callers of `entities.py`, `prefetcher.py` and `_usage.py`; whether any telemetry leaves
  the machine; whether `rep_json` is read at query time; and the loopd Hive-token failure.
- The missing benchmark files may exist on another branch or be gitignored.
- The durations are rough guesses for one person working with agents.
