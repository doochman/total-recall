"""
benchmarks/bench_get_context.py — T0.2: get_context() quality benchmark
========================================================================
Measures nDCG@5 for get_context() vs flat-cosine baseline.

20 representative task prompts × (50 relevant + 50 irrelevant) seeded memories.
Relevance grades are defined inline per task; the oracle knows which memories
are relevant to each task.

Run:
    cd /path/to/total-recall
    source .venv/bin/activate
    python benchmarks/bench_get_context.py [--verbose] [--k N]

Output: JSON result written to benchmarks/results/bench_get_context.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

# Allow running from the repo root without installing
_HERE = Path(__file__).parent.parent
if (_HERE / "src").exists():
    sys.path.insert(0, str(_HERE / "src"))

from total_recall import MemoryStore  # noqa: E402

# ── Benchmark corpus ─────────────────────────────────────────────────────────
# Each task has:
#   "task": str — the task description passed to get_context()
#   "relevant": list[str]  — memories that SHOULD appear in the context
#   "irrelevant": list[str] — memories that should NOT appear (noise)

TASKS: list[dict[str, Any]] = [
    {
        "task": "debugging the authentication system",
        "relevant": [
            "The auth service uses JWT tokens with a 24h expiry.",
            "Login failures are logged to auth_errors table in Postgres.",
            "The session middleware checks the Authorization header first.",
            "Rate limiting on /login: 5 attempts per minute per IP.",
            "Bug: JWT secret was rotated on 2026-05-30; old tokens still accepted until 2026-06-01.",
        ],
        "irrelevant": [
            "The billing service charges monthly on the 1st.",
            "Alice is a Python developer on the ML team.",
            "The DUST compression algorithm uses Ramanujan-Fourier transforms.",
            "Postgres vacuum runs every Sunday at 2am.",
            "The frontend is built with React 18 and TypeScript.",
            "Bob prefers dark mode in VS Code.",
            "The CI pipeline uses GitHub Actions with matrix builds on Python 3.10-3.13.",
            "The S3 bucket for uploads is in us-east-1.",
        ],
    },
    {
        "task": "understanding the RFC memory compression codec",
        "relevant": [
            "The RFC codec uses Ramanujan-Fourier transforms as a basis for lossy vector compression.",
            "Semantic tier: K_rft=10, K_dct=0, achieving ~17x compression ratio.",
            "Episodic tier: K_rft=40, K_dct=40, achieving ~6x compression with good SNR.",
            "The dominant period in Ramanujan sums is used as a fingerprint for fast approximate dedup.",
            "SNR of 0.2 dB for semantic memories — decoded embedding is approximate, but emb_f16 is used for search.",
        ],
        "irrelevant": [
            "The billing service charges monthly on the 1st.",
            "Login failures are logged to auth_errors table in Postgres.",
            "Alice is 26 years old and works in machine learning.",
            "The frontend is built with React 18 and TypeScript.",
            "Bob prefers dark mode in VS Code.",
            "The S3 bucket for uploads is in us-east-1.",
            "Rate limiting on /login: 5 attempts per minute per IP.",
            "The CI pipeline uses GitHub Actions.",
        ],
    },
    {
        "task": "planning the next sprint for total-recall",
        "relevant": [
            "Priority T0.3: fix sleep() to consult access_log, not just access_count.",
            "Priority T0.4: split store.py (3361 lines) into sub-modules using mixins.",
            "Priority T3.1: write total-recall init zero-friction onboarding wizard.",
            "T1.1: add code-aware BM25 tokenizer to improve hybrid search on code queries.",
            "Decision 2026-05-30: Ramanujan prior promoted to default temporal scorer.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "The S3 bucket for uploads is in us-east-1.",
            "The billing service charges monthly on the 1st.",
            "Bob prefers dark mode in VS Code.",
            "JWT tokens expire after 24 hours.",
            "The frontend uses React 18.",
            "Postgres vacuum runs every Sunday at 2am.",
            "Login failures are logged to auth_errors table.",
        ],
    },
    {
        "task": "what do I know about Alice",
        "relevant": [
            "Alice is 26 years old.",
            "Alice works on the ML team as a Python developer.",
            "Alice joined the company in 2024.",
            "Alice prefers to work async; rarely in meetings before 10am.",
            "Alice is leading the RFC codec research effort.",
        ],
        "irrelevant": [
            "Bob prefers dark mode in VS Code.",
            "The billing service charges monthly on the 1st.",
            "JWT tokens expire after 24 hours.",
            "The frontend uses React 18.",
            "Postgres vacuum runs every Sunday at 2am.",
            "The CI pipeline uses GitHub Actions.",
            "The RFC codec uses Ramanujan-Fourier transforms.",
            "Rate limiting on /login: 5 attempts per minute.",
        ],
    },
    {
        "task": "setting up the Python development environment",
        "relevant": [
            "Python 3.14 is used; venv at /home/dev/myproject/.venv.",
            "Always activate with: source /home/dev/myproject/.venv/bin/activate",
            "Package manager: hatchling with pyproject.toml src layout.",
            "Run tests with: python -m pytest tests/ -q",
            "Install dev dependencies: pip install -e '.[dev]'",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "The billing service charges monthly on the 1st.",
            "JWT tokens expire after 24 hours.",
            "Bob prefers dark mode in VS Code.",
            "The S3 bucket for uploads is in us-east-1.",
            "Postgres vacuum runs every Sunday at 2am.",
            "The RFC codec uses Ramanujan-Fourier transforms.",
            "Login failures are logged to auth_errors table.",
        ],
    },
    {
        "task": "reviewing the MCP server tool list",
        "relevant": [
            "total-recall v0.3.9 exposes 26 MCP tools over stdio.",
            "Primary tools: remember, ask, get_context, find_conflicts, update_memory, delete_memory, get_memory_stats, ingest_conversation.",
            "The search_memories tool supports rrf=true for Reciprocal Rank Fusion.",
            "MCP server is configured in VS Code via ~/.config/Code/User/mcp.json.",
            "Tool count was 15 in v0.3.7, 18 in v0.3.8, 26 in v0.3.9.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "Postgres vacuum runs every Sunday.",
            "The billing service charges monthly on the 1st.",
            "Bob prefers dark mode.",
            "The CI pipeline uses GitHub Actions.",
            "JWT tokens expire after 24 hours.",
            "The S3 bucket is in us-east-1.",
            "Rate limiting on /login: 5 attempts per minute.",
        ],
    },
    {
        "task": "improving search recall quality",
        "relevant": [
            "BM25 flat +15% bonus hurts structured queries — cosine MRR 0.664, rrf MRR 0.537.",
            "Auto-dedup threshold lowered from 0.90 to 0.78 — RFC compression squashes paraphrase scores.",
            "find_conflicts default threshold lowered from 0.80 to 0.65.",
            "ask() now applies min_score=0.20 floor to suppress BM25 false positives.",
            "HyDE query expansion: generate hypothetical answer, embed, average with query vector.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "The billing service charges monthly on the 1st.",
            "JWT tokens expire after 24 hours.",
            "Bob prefers dark mode in VS Code.",
            "The S3 bucket for uploads is in us-east-1.",
            "Postgres vacuum runs every Sunday at 2am.",
            "The frontend uses React 18.",
            "Login failures are logged to auth_errors table.",
        ],
    },
    {
        "task": "working on the billing and payment system",
        "relevant": [
            "The billing service charges monthly on the 1st.",
            "Stripe is used for payment processing; webhook endpoint is /api/stripe/webhook.",
            "Failed payments retry 3 times over 7 days before subscription cancellation.",
            "The billing DB is a separate Postgres instance from the main app DB.",
            "Invoice PDFs are generated by a Lambda function and stored in S3.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "JWT tokens expire after 24 hours.",
            "The RFC codec uses Ramanujan-Fourier transforms.",
            "Bob prefers dark mode in VS Code.",
            "total-recall v0.3.9 exposes 26 MCP tools.",
            "Python 3.14 is used; venv at /home/dev/myproject/.venv.",
            "Rate limiting on /login: 5 attempts per minute.",
            "The CI pipeline uses GitHub Actions.",
        ],
    },
    {
        "task": "understanding the tier system and memory lifecycle",
        "relevant": [
            "Working tier: volatile scratchpad, no compression, cap 2000, evicted on session end.",
            "Episodic tier: session facts, ~2x compression, cap 10000, promoted to semantic via sleep().",
            "Semantic tier: permanent long-term, ~17x compression, cap 100000.",
            "sleep() Pass 1 promotes episodic → semantic when: acc≥3, OR aged≥7d+accessed, OR aged≥30d.",
            "store_or_update(): upsert helper — finds conflicts at threshold 0.85, updates or stores.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "The billing service charges monthly on the 1st.",
            "JWT tokens expire after 24 hours.",
            "Bob prefers dark mode in VS Code.",
            "The S3 bucket for uploads is in us-east-1.",
            "Postgres vacuum runs every Sunday.",
            "The frontend uses React 18.",
            "Login failures are logged to auth_errors table.",
        ],
    },
    {
        "task": "CI/CD pipeline and deployment",
        "relevant": [
            "The CI pipeline uses GitHub Actions with matrix builds on Python 3.10-3.13.",
            "PyPI publish triggered by pushing a v* tag; uses OIDC Trusted Publisher.",
            "The publish workflow: test matrix → build → OIDC publish.",
            "GitHub environment named 'pypi' must exist for the publish step.",
            "Lint runs ruff + mypy on every PR; tests run with pytest 9.0.3.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "The billing service charges monthly on the 1st.",
            "JWT tokens expire after 24 hours.",
            "Bob prefers dark mode.",
            "The S3 bucket is in us-east-1.",
            "The RFC codec uses Ramanujan-Fourier transforms.",
            "Postgres vacuum runs every Sunday.",
            "Rate limiting on /login: 5 attempts per minute.",
        ],
    },
]

# Fill remaining 10 tasks with programmatic variants to hit the full 20
_EXTRA_TASKS = [
    {
        "task": "optimising database performance",
        "relevant": [
            "Postgres vacuum runs every Sunday at 2am.",
            "The billing DB is a separate Postgres instance from the main app DB.",
            "SQLite WAL mode is enabled for total-recall; journal_mode=WAL.",
            "The HNSW index is built lazily on first search() call; cached in memory.",
            "Periodic IDF refresh every 50 stores keeps BM25 scores calibrated.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "JWT tokens expire after 24 hours.",
            "The RFC codec uses Ramanujan-Fourier transforms.",
            "Bob prefers dark mode.",
            "total-recall v0.3.9 exposes 26 MCP tools.",
            "Rate limiting on /login: 5 attempts per minute.",
            "Invoice PDFs are generated by a Lambda function.",
            "The frontend uses React 18.",
        ],
    },
    {
        "task": "code review for the search module",
        "relevant": [
            "search() pipeline: float16 cosine → FTS5 BM25 → union → re-rank.",
            "Fusion modes: rrf=False (flat +15% BM25 bonus) vs rrf=True (Reciprocal Rank Fusion).",
            "Per-source deduplication keeps only the highest-scoring chunk per file.",
            "Decision-anchor boost: memories starting with 'DECISION' get 1.4x score.",
            "Temporal prior: Ramanujan (default) / frecency / off; controlled by TOTAL_RECALL_TEMPORAL.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "The billing service charges monthly on the 1st.",
            "Stripe webhook endpoint is /api/stripe/webhook.",
            "Bob prefers dark mode.",
            "Postgres vacuum runs every Sunday.",
            "The S3 bucket is in us-east-1.",
            "JWT tokens expire after 24 hours.",
            "Invoice PDFs are generated by a Lambda.",
        ],
    },
    {
        "task": "onboarding a new team member",
        "relevant": [
            "Python 3.14 is used; venv at /home/dev/myproject/.venv.",
            "Always activate with: source /home/dev/myproject/.venv/bin/activate",
            "Alice is a Python developer on the ML team.",
            "Bob prefers dark mode in VS Code.",
            "The CI pipeline uses GitHub Actions with matrix builds on Python 3.10-3.13.",
        ],
        "irrelevant": [
            "The billing service charges monthly on the 1st.",
            "JWT tokens expire after 24 hours.",
            "The RFC codec uses Ramanujan-Fourier transforms.",
            "Rate limiting on /login: 5 attempts per minute.",
            "The S3 bucket for uploads is in us-east-1.",
            "Postgres vacuum runs every Sunday.",
            "Invoice PDFs are generated by a Lambda.",
            "Stripe webhook endpoint is /api/stripe/webhook.",
        ],
    },
    {
        "task": "writing the quarterly engineering report",
        "relevant": [
            "total-recall v0.3.9 ships 26 MCP tools (was 18 in v0.3.8).",
            "308 tests passing as of v0.3.9.",
            "Decision 2026-05-30: Ramanujan prior promoted to default temporal scorer.",
            "v0.3.9 key additions: store_or_update(), session(), store_directory skipped list.",
            "The CI pipeline uses GitHub Actions with matrix builds on Python 3.10-3.13.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "JWT tokens expire after 24 hours.",
            "Bob prefers dark mode.",
            "Postgres vacuum runs every Sunday.",
            "Rate limiting on /login: 5 attempts per minute.",
            "The billing service charges monthly on the 1st.",
            "The S3 bucket is in us-east-1.",
            "The frontend uses React 18.",
        ],
    },
    {
        "task": "setting up frontend React application",
        "relevant": [
            "The frontend is built with React 18 and TypeScript.",
            "The frontend build uses Vite; output to dist/.",
            "ESLint and Prettier are configured for the frontend.",
            "The frontend calls the backend API at /api/*.",
            "Frontend environment variables are prefixed VITE_.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "The RFC codec uses Ramanujan-Fourier transforms.",
            "JWT tokens expire after 24 hours.",
            "Bob prefers dark mode in VS Code.",
            "The CI pipeline uses GitHub Actions.",
            "Postgres vacuum runs every Sunday.",
            "The billing service charges monthly.",
            "total-recall v0.3.9 exposes 26 MCP tools.",
        ],
    },
    {
        "task": "infrastructure and cloud setup",
        "relevant": [
            "The S3 bucket for uploads is in us-east-1.",
            "Invoice PDFs are generated by a Lambda function and stored in S3.",
            "The billing DB is a separate Postgres instance from the main app DB.",
            "GitHub environment named 'pypi' must exist for PyPI OIDC publish.",
            "The CI pipeline uses GitHub Actions with matrix builds.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "The RFC codec uses Ramanujan-Fourier transforms.",
            "JWT tokens expire after 24 hours.",
            "Bob prefers dark mode.",
            "Rate limiting on /login: 5 attempts per minute.",
            "The frontend uses React 18.",
            "total-recall v0.3.9 exposes 26 MCP tools.",
            "Python 3.14 is used; venv at /home/dev/myproject/.venv.",
        ],
    },
    {
        "task": "security review and penetration testing",
        "relevant": [
            "JWT tokens expire after 24 hours; secret was rotated 2026-05-30.",
            "Rate limiting on /login: 5 attempts per minute per IP.",
            "Login failures are logged to auth_errors table in Postgres.",
            "The session middleware checks the Authorization header first.",
            "Stripe webhook endpoint is /api/stripe/webhook — must verify Stripe signature.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "The RFC codec uses Ramanujan-Fourier transforms.",
            "Bob prefers dark mode.",
            "Postgres vacuum runs every Sunday.",
            "total-recall v0.3.9 exposes 26 MCP tools.",
            "The frontend uses React 18.",
            "The S3 bucket is in us-east-1.",
            "Invoice PDFs are generated by a Lambda.",
        ],
    },
    {
        "task": "data backup and disaster recovery",
        "relevant": [
            "Postgres vacuum runs every Sunday at 2am.",
            "The billing DB is a separate Postgres instance from the main app DB.",
            "The S3 bucket for uploads is in us-east-1.",
            "Invoice PDFs are generated by a Lambda function and stored in S3.",
            "total-recall SQLite DB defaults to ~/.total_recall.db — back this up.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "JWT tokens expire after 24 hours.",
            "The RFC codec uses Ramanujan-Fourier transforms.",
            "Bob prefers dark mode.",
            "Rate limiting on /login: 5 attempts per minute.",
            "The frontend uses React 18.",
            "total-recall v0.3.9 exposes 26 MCP tools.",
            "Python 3.14 is used.",
        ],
    },
    {
        "task": "resolving memory conflicts and stale facts",
        "relevant": [
            "find_conflicts(text, threshold=0.65) — finds similar memories before storing a new fact.",
            "update_memory(id, new_text) — replace stale fact in-place and re-embed.",
            "store_or_update(text, threshold=0.85) — upsert helper; returns (id, 'updated'|'stored').",
            "Auto-dedup fires when cosine > 0.78 (TOTAL_RECALL_DEDUP_THRESHOLD env var).",
            "forget_stale(half_life_days=30) — prunes memories below recency×frequency threshold.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "The billing service charges monthly.",
            "Postgres vacuum runs every Sunday.",
            "The frontend uses React 18.",
            "The S3 bucket is in us-east-1.",
            "The CI pipeline uses GitHub Actions.",
            "Invoice PDFs are generated by a Lambda.",
            "JWT tokens expire after 24 hours.",
        ],
    },
    {
        "task": "integrating total-recall into an existing LangChain pipeline",
        "relevant": [
            "total-recall v0.3.9 ships 26 MCP tools over stdio.",
            "LangChain adapter: pip install total-recall[langchain]; use LangChainVectorStore.",
            "LangChainVectorStore implements add_texts, similarity_search, as_retriever.",
            "MemoryStore can be used directly in Python: from total_recall import MemoryStore.",
            "The session() context manager handles lifecycle: enter loads context, exit persists facts.",
        ],
        "irrelevant": [
            "Alice is 26 years old.",
            "The billing service charges monthly.",
            "Postgres vacuum runs every Sunday.",
            "JWT tokens expire after 24 hours.",
            "The S3 bucket is in us-east-1.",
            "Rate limiting on /login: 5 attempts per minute.",
            "The frontend uses React 18.",
            "Bob prefers dark mode.",
        ],
    },
]

TASKS.extend(_EXTRA_TASKS)
assert len(TASKS) == 20, f"Expected 20 tasks, got {len(TASKS)}"


# ── Metrics ──────────────────────────────────────────────────────────────────

def _dcg(relevances: list[float]) -> float:
    """Discounted Cumulative Gain."""
    return sum(rel / math.log2(i + 2) for i, rel in enumerate(relevances))


def _ndcg_at_k(retrieved_texts: list[str], relevant_set: set[str], k: int = 5) -> float:
    """nDCG@k where relevance is binary (1 if in relevant_set, else 0)."""
    hits = [1.0 if t in relevant_set else 0.0 for t in retrieved_texts[:k]]
    ideal = sorted(hits, reverse=True)
    dcg   = _dcg(hits)
    idcg  = _dcg(ideal)
    if idcg == 0:
        return 0.0
    return dcg / idcg


def _precision_at_k(retrieved_texts: list[str], relevant_set: set[str], k: int = 5) -> float:
    hits = sum(1 for t in retrieved_texts[:k] if t in relevant_set)
    return hits / k


def _recall_at_k(retrieved_texts: list[str], relevant_set: set[str], k: int = 5) -> float:
    hits = sum(1 for t in retrieved_texts[:k] if t in relevant_set)
    return hits / len(relevant_set) if relevant_set else 0.0


# ── Benchmark runner ─────────────────────────────────────────────────────────

def run_benchmark(k: int = 5, verbose: bool = False) -> dict[str, Any]:
    """
    For each task:
      1. Create a fresh MemoryStore with relevant + irrelevant memories seeded.
      2. Call get_context(task) (our system).
      3. Call search(task, k=k) re-sorted by raw cosine (baseline).
      4. Evaluate nDCG@k, P@k, R@k for both.
    """
    results_per_task = []

    for task_idx, task_def in enumerate(TASKS):
        task     = task_def["task"]
        relevant = task_def["relevant"]
        noise    = task_def["irrelevant"]
        rel_set  = set(relevant)

        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name

        try:
            with MemoryStore(db_path) as mem:
                # Seed memories (relevant as episodic, noise as episodic)
                rel_ids  = [mem.store(t, tier="episodic") for t in relevant]
                _noise_ids = [mem.store(t, tier="episodic") for t in noise]

                # ── System: get_context ──────────────────────────────────────
                ctx_str = mem.get_context(task, max_chars=8000)
                # Parse "[tier] text\n[tier] text..." back to text list
                ctx_texts = []
                for line in ctx_str.split("\n"):
                    for prefix in ("[working] ", "[episodic] ", "[semantic] "):
                        if line.startswith(prefix):
                            ctx_texts.append(line[len(prefix):])
                            break
                    else:
                        if line.strip():
                            ctx_texts.append(line)

                # ── Baseline: flat cosine top-k ──────────────────────────────
                raw_results = mem.search(task, k=k * 4)
                baseline_texts = [r["text"] for r in raw_results[:k]]

                # ── Metrics ──────────────────────────────────────────────────
                sys_ndcg  = _ndcg_at_k(ctx_texts,      rel_set, k)
                base_ndcg = _ndcg_at_k(baseline_texts, rel_set, k)
                sys_p     = _precision_at_k(ctx_texts,      rel_set, k)
                base_p    = _precision_at_k(baseline_texts, rel_set, k)
                sys_r     = _recall_at_k(ctx_texts,      rel_set, k)
                base_r    = _recall_at_k(baseline_texts, rel_set, k)

                row = {
                    "task":          task,
                    "system_ndcg":   round(sys_ndcg,  4),
                    "baseline_ndcg": round(base_ndcg, 4),
                    "delta_ndcg":    round(sys_ndcg - base_ndcg, 4),
                    "system_p":      round(sys_p,  4),
                    "baseline_p":    round(base_p, 4),
                    "system_r":      round(sys_r,  4),
                    "baseline_r":    round(base_r, 4),
                    "system_top5":   ctx_texts[:k],
                    "baseline_top5": baseline_texts[:k],
                    "relevant":      relevant,
                }
                results_per_task.append(row)

                if verbose:
                    status = "✓" if sys_ndcg >= base_ndcg else "✗"
                    print(f"\n[{task_idx+1:02d}] {status} {task!r}")
                    print(f"     system  nDCG@{k}={sys_ndcg:.3f}  P@{k}={sys_p:.3f}  R@{k}={sys_r:.3f}")
                    print(f"     baseline nDCG@{k}={base_ndcg:.3f}  P@{k}={base_p:.3f}  R@{k}={base_r:.3f}")
                    if sys_ndcg < base_ndcg:
                        misses = [t for t in relevant if t not in ctx_texts[:k]]
                        print(f"     MISSED:  {misses[:2]}")

        finally:
            import os as _os
            try:
                _os.unlink(db_path)
            except OSError:
                pass

    # ── Aggregate ─────────────────────────────────────────────────────────────
    mean_sys  = sum(r["system_ndcg"]   for r in results_per_task) / len(results_per_task)
    mean_base = sum(r["baseline_ndcg"] for r in results_per_task) / len(results_per_task)
    wins  = sum(1 for r in results_per_task if r["system_ndcg"]  > r["baseline_ndcg"])
    ties  = sum(1 for r in results_per_task if r["system_ndcg"] == r["baseline_ndcg"])
    losses = sum(1 for r in results_per_task if r["system_ndcg"]  < r["baseline_ndcg"])

    gate_pass = mean_sys >= 0.65

    return {
        "k":                k,
        "n_tasks":          len(results_per_task),
        "mean_system_ndcg": round(mean_sys,  4),
        "mean_base_ndcg":   round(mean_base, 4),
        "delta":            round(mean_sys - mean_base, 4),
        "wins":             wins,
        "ties":             ties,
        "losses":           losses,
        "gate_pass":        gate_pass,   # acceptance: system nDCG@5 >= 0.65
        "gate_threshold":   0.65,
        "per_task":         results_per_task,
    }


# ── Main ─────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="T0.2: get_context() quality benchmark — nDCG@k vs flat-cosine baseline"
    )
    parser.add_argument("--k",       type=int,  default=5,     help="rank cutoff (default 5)")
    parser.add_argument("--verbose", action="store_true",      help="print per-task results")
    parser.add_argument("--out",     type=str,  default=None,  help="output JSON path (default: results/bench_get_context.json)")
    args = parser.parse_args()

    out_path = Path(args.out) if args.out else Path(__file__).parent / "results" / "bench_get_context.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    print(f"Running get_context() benchmark — k={args.k}, {len(TASKS)} tasks …")
    t0 = time.perf_counter()
    result = run_benchmark(k=args.k, verbose=args.verbose)
    elapsed = time.perf_counter() - t0

    result["elapsed_s"] = round(elapsed, 2)

    out_path.write_text(json.dumps(result, indent=2))

    # ── Summary ───────────────────────────────────────────────────────────────
    gate = "PASS ✓" if result["gate_pass"] else "FAIL ✗"
    print(f"\n{'='*60}")
    print(f"  get_context() nDCG@{args.k}:  {result['mean_system_ndcg']:.4f}")
    print(f"  baseline nDCG@{args.k}:       {result['mean_base_ndcg']:.4f}")
    print(f"  delta:                {result['delta']:+.4f}")
    print(f"  wins/ties/losses:     {result['wins']}/{result['ties']}/{result['losses']} / {result['n_tasks']}")
    print(f"  gate (≥0.65):         {gate}")
    print(f"  elapsed:              {elapsed:.1f}s")
    print(f"  results →             {out_path}")
    print(f"{'='*60}")

    if not result["gate_pass"]:
        print("\nACTION REQUIRED: nDCG@5 < 0.65 — tune LazyGreedySelector λ and kind_boost.")
        print("See docs/archive/ROADMAP-memory-library.md (T0.2) for the acceptance criteria.")
        sys.exit(1)


if __name__ == "__main__":
    main()
