#!/usr/bin/env python3
"""
tools/autonomous_run.py — 4-hour autonomous improvement driver
==============================================================
Runs in the background (mode=async) and continuously exercises and
improves Total Recall.  Safe to interrupt at any time.

Phase 1  (0 :00 – 0:10)  Sanity: run full test suite, fail loudly if broken.
Phase 2  (0 :10 – 0:20)  Bench: temporal, RRF live (if DB has queries),
                          codec (if NFCorpus cached).
Phase 3  (0 :20 – 0:30)  Dog-food: ingest the entire rfc-memory source tree
                          into a fresh shadow DB and smoke-search it.
Phase 4  (0 :30 – 3:30)  Consolidation loop: run `total-recall sleep` every
                          10 minutes, checking the main DB for episodes to
                          promote; stops when 3.5 h elapsed.
Phase 5  (3 :30 – 4:00)  Report: write a structured markdown summary to
                          tools/autonomous_report_<timestamp>.md and store it
                          as a semantic memory in the main DB.

Usage:
    nohup python tools/autonomous_run.py --db ~/.total_recall.db \
        > /tmp/ar_run.log 2>&1 &
    echo "PID: $!"
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PYTHON = sys.executable

GREEN  = "\033[92m"
YELLOW = "\033[93m"
RED    = "\033[91m"
RESET  = "\033[0m"
BOLD   = "\033[1m"


def log(msg: str, color: str = "") -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"{color}{BOLD}[{ts}]{RESET} {color}{msg}{RESET}", flush=True)


def run(cmd: list[str], cwd: Path = REPO, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, check=check)


# ── Phase 1 — Tests ───────────────────────────────────────────────────────────

def phase_tests() -> dict:
    log("Phase 1: running full test suite …", YELLOW)
    t0 = time.time()
    r = run([PYTHON, "-m", "pytest", "tests/", "-v", "--tb=short", "-q"], check=False)
    elapsed = time.time() - t0
    lines = r.stdout.splitlines()
    summary = next((l for l in reversed(lines) if "passed" in l or "failed" in l), "")
    if r.returncode == 0:
        log(f"Phase 1 PASS  {summary}  ({elapsed:.1f}s)", GREEN)
    else:
        log(f"Phase 1 FAIL  {summary}", RED)
        log(r.stdout[-2000:])
    return {"returncode": r.returncode, "summary": summary, "elapsed_s": elapsed}


# ── Phase 2 — Benchmarks ─────────────────────────────────────────────────────

def phase_bench() -> dict:
    log("Phase 2: benchmarks …", YELLOW)
    results: dict = {}

    # Temporal
    t0 = time.time()
    r = run([PYTHON, "tools/benchmark_temporal.py"], check=False)
    elapsed = time.time() - t0
    if r.returncode == 0:
        # Grab the summary line
        summary = next(
            (l.strip() for l in r.stdout.splitlines() if "boost ratio" in l.lower()),
            "done",
        )
        log(f"  temporal: {summary}  ({elapsed:.1f}s)", GREEN)
        results["temporal"] = {"status": "ok", "summary": summary}
    else:
        log(f"  temporal: FAILED  ({elapsed:.1f}s)", RED)
        results["temporal"] = {"status": "failed", "stderr": r.stderr[-500:]}

    # NFCorpus codec bake-off — only if pre-computed embeddings are cached
    pkl = REPO / "benchmarks" / "data" / "nfcorpus_embs.pkl"
    if pkl.exists():
        t0 = time.time()
        r = run([PYTHON, "benchmarks/r0_codec_bakeoff.py"], check=False)
        elapsed = time.time() - t0
        status = "ok" if r.returncode == 0 else "failed"
        log(f"  codec bake-off: {status}  ({elapsed:.1f}s)", GREEN if status == "ok" else RED)
        results["codec"] = {"status": status}
    else:
        log("  codec bake-off: SKIPPED (no cached embeddings)", YELLOW)
        results["codec"] = {"status": "skipped"}

    return results


# ── Phase 3 — Dog-food ingestion ─────────────────────────────────────────────

def phase_dogfood(shadow_db: Path) -> dict:
    log("Phase 3: ingesting rfc-memory source tree into shadow DB …", YELLOW)
    t0 = time.time()
    import sys
    sys.path.insert(0, str(REPO / "src"))
    try:
        from total_recall import MemoryStore  # type: ignore
        store = MemoryStore(str(shadow_db))
        results = store.store_directory(
            str(REPO / "src"),
            extensions=[".py"],
            chunk_size=400,
            overlap=80,
            tier="semantic",
        )
        files = len(results)
        chunks = sum(len(v) for v in results.values())
        elapsed = time.time() - t0
        log(f"  ingested {files} files, {chunks} chunks  ({elapsed:.1f}s)", GREEN)

        # Smoke search
        queries = [
            "how does the submodular selector work",
            "Ramanujan temporal prior scoring",
            "store file ingestion chunking",
            "FTS5 hybrid BM25 cosine search",
        ]
        recall_ok = 0
        for q in queries:
            hits = store.search(q, k=3)
            if hits:
                recall_ok += 1
        log(f"  smoke search: {recall_ok}/{len(queries)} queries returned results", GREEN)
        return {
            "files": files,
            "chunks": chunks,
            "smoke_recall": f"{recall_ok}/{len(queries)}",
            "elapsed_s": elapsed,
        }
    except Exception as exc:  # noqa: BLE001
        log(f"  dog-food FAILED: {exc}", RED)
        return {"status": "failed", "error": str(exc)}


# ── Phase 4 — Consolidation loop ─────────────────────────────────────────────

def phase_consolidate(db_path: str, budget_hours: float = 3.0) -> dict:
    log(f"Phase 4: consolidation loop for {budget_hours:.1f} hours …", YELLOW)
    deadline = time.time() + budget_hours * 3600
    iterations = 0
    sleep_secs = 600  # 10 minutes between consolidations
    while time.time() < deadline:
        remaining = deadline - time.time()
        if remaining < sleep_secs:
            break
        t0 = time.time()
        r = run(
            [PYTHON, "-m", "total_recall", "sleep", "--db", db_path,
             "--min-episodic", "5", "--quiet"],
            check=False,
        )
        elapsed = time.time() - t0
        iterations += 1
        if r.returncode == 0:
            log(f"  sleep iteration {iterations} done  ({elapsed:.1f}s)", GREEN)
        else:
            log(f"  sleep iteration {iterations} returned {r.returncode}  ({elapsed:.1f}s)", YELLOW)
        # Sleep until next window
        to_sleep = min(sleep_secs, deadline - time.time())
        if to_sleep > 0:
            time.sleep(to_sleep)

    log(f"Phase 4: {iterations} consolidation iterations complete.", GREEN)
    return {"iterations": iterations}


# ── Phase 5 — Report ─────────────────────────────────────────────────────────

def phase_report(db_path: str, results: dict, start_ts: float) -> None:
    log("Phase 5: writing report …", YELLOW)
    duration_min = (time.time() - start_ts) / 60
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    report_path = REPO / "tools" / f"autonomous_report_{ts}.md"

    lines = [
        f"# Autonomous Run Report — {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
        f"**Duration:** {duration_min:.1f} minutes",
        "",
        "## Phase 1: Tests",
        f"```",
        json.dumps(results.get("tests", {}), indent=2),
        "```",
        "",
        "## Phase 2: Benchmarks",
        "```",
        json.dumps(results.get("bench", {}), indent=2),
        "```",
        "",
        "## Phase 3: Dog-food Ingestion",
        "```",
        json.dumps(results.get("dogfood", {}), indent=2),
        "```",
        "",
        "## Phase 4: Consolidation",
        "```",
        json.dumps(results.get("consolidate", {}), indent=2),
        "```",
        "",
        "## Summary",
        "",
        f"- Tests: {results.get('tests', {}).get('summary', 'N/A')}",
        f"- Temporal boost: {results.get('bench', {}).get('temporal', {}).get('summary', 'N/A')}",
        f"- Dog-food: {results.get('dogfood', {}).get('chunks', 'N/A')} chunks from "
        f"{results.get('dogfood', {}).get('files', 'N/A')} files",
        f"- Smoke search: {results.get('dogfood', {}).get('smoke_recall', 'N/A')}",
        f"- Consolidation iterations: {results.get('consolidate', {}).get('iterations', 0)}",
    ]

    report = "\n".join(lines)
    report_path.write_text(report, encoding="utf-8")
    log(f"  report written: {report_path}", GREEN)

    # Store report as a semantic memory
    try:
        sys.path.insert(0, str(REPO / "src"))
        from total_recall import MemoryStore  # type: ignore
        store = MemoryStore(db_path)
        store.store(
            f"Autonomous run report {datetime.now().strftime('%Y-%m-%d')}:\n{report}",
            tier="semantic",
            metadata={"tag": "autonomous_report", "timestamp": ts},
        )
        log("  stored report as semantic memory.", GREEN)
    except Exception as exc:  # noqa: BLE001
        log(f"  could not store report as memory: {exc}", YELLOW)


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="4-hour autonomous improvement runner")
    parser.add_argument(
        "--db",
        default=os.path.expanduser("~/.total_recall.db"),
        help="Path to the main Total Recall DB (default: ~/.total_recall.db)",
    )
    parser.add_argument(
        "--shadow-db",
        default="/tmp/tr_dogfood.db",
        help="Path for the shadow (dog-food) DB",
    )
    parser.add_argument(
        "--consolidate-hours",
        type=float,
        default=3.0,
        help="Hours to spend in the consolidation phase (default: 3.0)",
    )
    parser.add_argument(
        "--skip-consolidate",
        action="store_true",
        help="Skip phase 4 (consolidation) — useful for quick dry-runs",
    )
    args = parser.parse_args()

    start_ts = time.time()
    log("=" * 60, BOLD)
    log("  Total Recall — Autonomous Improvement Run", BOLD)
    log(f"  DB: {args.db}", BOLD)
    log("=" * 60, BOLD)

    all_results: dict = {}

    # Phase 1
    all_results["tests"] = phase_tests()
    if all_results["tests"]["returncode"] != 0:
        log("Test suite BROKEN — aborting autonomous run.", RED)
        sys.exit(1)

    # Phase 2
    all_results["bench"] = phase_bench()

    # Phase 3
    shadow = Path(args.shadow_db)
    shadow.unlink(missing_ok=True)
    all_results["dogfood"] = phase_dogfood(shadow)

    # Phase 4
    if args.skip_consolidate:
        log("Phase 4: SKIPPED (--skip-consolidate)", YELLOW)
        all_results["consolidate"] = {"iterations": 0, "skipped": True}
    else:
        all_results["consolidate"] = phase_consolidate(args.db, args.consolidate_hours)

    # Phase 5
    phase_report(args.db, all_results, start_ts)

    total = (time.time() - start_ts) / 60
    log(f"Autonomous run complete in {total:.1f} minutes.", GREEN)


if __name__ == "__main__":
    main()
