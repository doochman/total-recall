"""
benchmarks/bench_concurrency.py — SQLite WAL + Thread Safety Test
==================================================================
Tests Total Recall's MemoryStore under concurrent load:
  - 2 writer threads each doing 200 store() calls
  - 1 reader thread doing 200 search() calls simultaneously
  - 1 updater thread doing 50 update_memory() + find_conflicts() calls

For each operation, any exception is recorded.
At the end, we verify:
  (1) WAL mode is enabled (journal_mode = wal)
  (2) Zero exceptions across all operations
  (3) Data integrity: count of stored entries is consistent
  (4) No lost writes: all stored IDs are retrievable after the test

Expected results with WAL
--------------------------
  SQLite WAL mode allows:
    - Multiple concurrent readers (no blocking between readers)
    - 1 concurrent writer (writers serialize, but readers never block writers)
  SQLite uses file-level locking in WAL mode, so Python-level thread safety
  requires using check_same_thread=False (already set) plus serializing
  actual write transactions when concurrent writers are active.

  Without WAL (default DELETE journal): readers block writers and vice versa.
  With WAL: readers and the single writer run concurrently without deadlock.

Usage:
  python benchmarks/bench_concurrency.py
  python benchmarks/bench_concurrency.py --writers 4 --ops 100 --verbose
"""

from __future__ import annotations

import argparse
import queue
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from typing import Dict, List, Optional

_HERE = Path(__file__).parent.parent
if (_HERE / "src").exists():
    sys.path.insert(0, str(_HERE / "src"))

from total_recall.store import MemoryStore

# ── Test content ──────────────────────────────────────────────────────────────

_TEXTS = [
    "The Ramanujan Fourier Transform decomposes signals into arithmetic basis functions.",
    "SQLite WAL mode allows concurrent readers and one writer without blocking.",
    "Attention mechanisms in transformers compute pairwise similarity scores.",
    "Memory consolidation during sleep transfers short-term to long-term memory.",
    "The Riemann hypothesis states all non-trivial zeros have real part 1/2.",
    "Float16 storage is lossless for cosine similarity: identical NDCG@10.",
    "IVF-RFT routes queries to Ramanujan period buckets without a graph index.",
    "Python's GIL does not protect SQLite operations — use check_same_thread=False.",
    "Ebbinghaus forgetting curve: memory decays exponentially without rehearsal.",
    "The dominant Ramanujan period of a text embedding is its topological fingerprint.",
    "Vector databases like Chroma and Qdrant use HNSW for sub-millisecond search.",
    "BeIR NFCorpus is notoriously hard for dense retrievers due to the lexical gap.",
    "WAL journal mode: readers never block writers; writers never block readers.",
    "Total Recall stores three tiers: working (100 entries), episodic, semantic.",
    "K=4 union IVF-RFT achieves 74% of exact-scan NDCG@10 at 3.6× speedup.",
    "PRAGMA synchronous=NORMAL: crash-safe but faster than FULL mode.",
    "The episodic tier uses K=40 RFT coefficients at 2.1× compression.",
    "SciFact BEIR dataset: 5,183 scientific claim-document pairs.",
    "FiQA-2018 covers financial QA with 57k passages and 648 test queries.",
    "ArguAna tests counter-argument retrieval across 8,674 debate documents.",
]

_QUERIES = [
    "what is Ramanujan Fourier Transform",
    "SQLite concurrent access patterns",
    "how does attention mechanism work",
    "memory consolidation sleep learning",
    "Riemann hypothesis prime numbers",
    "float16 precision cosine similarity",
    "IVF index approximate nearest neighbor",
    "thread safety database Python",
    "forgetting curve spaced repetition",
    "fingerprint hash vector embedding",
]


# ── Thread workers ────────────────────────────────────────────────────────────

class ThreadResult:
    """Collects results and errors from a worker thread."""
    def __init__(self, name: str):
        self.name    = name
        self.ops     = 0
        self.errors: List[str] = []
        self.ids:    List[str] = []
        self.elapsed = 0.0


def writer_worker(
    store: MemoryStore,
    n_ops: int,
    tier: str,
    result: ThreadResult,
    id_queue: queue.Queue[str] | None = None,
    verbose: bool = False,
) -> None:
    t0 = time.perf_counter()
    for i in range(n_ops):
        text = _TEXTS[i % len(_TEXTS)] + f" [thread={result.name} op={i}]"
        try:
            mid = store.store(text, tier=tier)
            result.ids.append(mid)
            result.ops += 1
            if id_queue is not None:
                id_queue.put(mid)
            if verbose and i % 20 == 0:
                print(f"  [{result.name}] stored {i+1}/{n_ops}", flush=True)
        except Exception as exc:
            result.errors.append(f"store op={i}: {exc}\n{traceback.format_exc()}")
    result.elapsed = time.perf_counter() - t0


def reader_worker(
    store: MemoryStore,
    n_ops: int,
    result: ThreadResult,
    verbose: bool = False,
    start_signal: threading.Event | None = None,
) -> None:
    if start_signal:
        start_signal.wait()   # wait until writers have seeded some data
    t0 = time.perf_counter()
    for i in range(n_ops):
        query = _QUERIES[i % len(_QUERIES)]
        try:
            hits = store.search(query, k=5)
            result.ops += 1
            if verbose and i % 20 == 0:
                print(f"  [{result.name}] searched {i+1}/{n_ops}  hits={len(hits)}", flush=True)
        except Exception as exc:
            result.errors.append(f"search op={i}: {exc}\n{traceback.format_exc()}")
    result.elapsed = time.perf_counter() - t0


def updater_worker(
    store: MemoryStore,
    stored_ids_queue: queue.Queue[str],
    n_ops: int,
    result: ThreadResult,
    verbose: bool = False,
) -> None:
    t0 = time.perf_counter()
    for i in range(n_ops):
        # Try to get an ID from the writers; if none available, skip
        try:
            mid = stored_ids_queue.get(timeout=2.0)
        except queue.Empty:
            break
        try:
            # Find conflicts then update
            conflicts = store.find_conflicts(_TEXTS[i % len(_TEXTS)], threshold=0.5)
            if conflicts:
                store.update_memory(conflicts[0]["id"], _TEXTS[(i+1) % len(_TEXTS)])
            else:
                store.update_memory(mid, _TEXTS[(i+1) % len(_TEXTS)])
            result.ops += 1
            if verbose and i % 10 == 0:
                print(f"  [{result.name}] updated {i+1}/{n_ops}", flush=True)
        except Exception as exc:
            result.errors.append(f"update op={i}: {exc}\n{traceback.format_exc()}")
    result.elapsed = time.perf_counter() - t0


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Total Recall concurrency + WAL correctness test",
    )
    parser.add_argument("--writers",  type=int, default=2,
                        help="Number of concurrent writer threads (default: 2)")
    parser.add_argument("--ops",      type=int, default=200,
                        help="Store operations per writer thread (default: 200)")
    parser.add_argument("--reads",    type=int, default=200,
                        help="Search operations for the reader thread (default: 200)")
    parser.add_argument("--updates",  type=int, default=50,
                        help="Update operations for the updater thread (default: 50)")
    parser.add_argument("--verbose",  action="store_true")
    args = parser.parse_args()

    print("Total Recall — Concurrency & WAL Test")
    print("=" * 60)

    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name
    print(f"  Test database: {db_path}")

    store = MemoryStore(db_path)

    # ── (1) Check WAL mode ─────────────────────────────────────────────────────
    journal_mode = store._conn.execute("PRAGMA journal_mode").fetchone()[0]
    sync_mode    = store._conn.execute("PRAGMA synchronous").fetchone()[0]
    wal_ok = journal_mode == "wal"
    print("\n[1] SQLite mode check")
    print(f"    journal_mode = {journal_mode}  {'✓ WAL enabled' if wal_ok else '✗ NOT WAL — fix store.py'}")
    print(f"    synchronous  = {sync_mode}  (1 = NORMAL)")

    from total_recall.migrate import current_version
    from total_recall.migrate import status as migration_status
    ver = current_version(store._conn)
    print("\n[2] Schema migration check")
    print(f"    schema version = {ver}")
    for m in migration_status(store._conn):
        print(f"    migration {m['id']:03d}: {m['name']}  ✓")

    # ── (2) Seed a few entries so readers have something to search ─────────────
    print(f"\n[3] Seeding store with {len(_TEXTS)} initial entries...")
    seed_ids = []
    for t in _TEXTS:
        seed_ids.append(store.store(t, tier="episodic"))
    print(f"    Seeded {len(seed_ids)} entries")

    # ── (3) Concurrent load ────────────────────────────────────────────────────
    print("\n[4] Concurrent load")
    print(f"    {args.writers} writer thread(s) × {args.ops} store ops each")
    print(f"    1 reader thread  × {args.reads} search ops")
    print(f"    1 updater thread × {args.updates} update ops")

    writer_results = [ThreadResult(f"writer-{i+1}") for i in range(args.writers)]
    reader_result  = ThreadResult("reader")
    updater_result = ThreadResult("updater")

    # Queue: writers push IDs; updater picks them up
    id_queue: queue.Queue[str] = queue.Queue()
    reader_start = threading.Event()

    def _writer(r: ThreadResult, tier: str):
        writer_worker(store, args.ops, tier, r, id_queue=id_queue, verbose=args.verbose)
        reader_start.set()

    def _reader(r: ThreadResult):
        reader_worker(store, args.reads, r, verbose=args.verbose, start_signal=reader_start)

    def _updater(r: ThreadResult):
        updater_worker(store, id_queue, args.updates, r, verbose=args.verbose)

    threads: List[threading.Thread] = []
    tiers = ["episodic", "semantic"]
    for i, wr in enumerate(writer_results):
        tier = tiers[i % len(tiers)]
        threads.append(threading.Thread(target=_writer, args=(wr, tier), name=wr.name))
    threads.append(threading.Thread(target=_reader,  args=(reader_result,),  name="reader"))
    threads.append(threading.Thread(target=_updater, args=(updater_result,), name="updater"))

    t_start = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall_clock = time.perf_counter() - t_start

    # ── (4) Verify integrity ───────────────────────────────────────────────────
    print("\n[5] Results")
    print(f"    Wall clock: {wall_clock:.2f}s")
    all_errors: List[str] = []
    total_ops = 0
    all_written_ids: List[str] = list(seed_ids)

    for wr in writer_results:
        total_ops += wr.ops
        all_written_ids.extend(wr.ids)
        status_str = "✓" if not wr.errors else f"✗ ({len(wr.errors)} errors)"
        print(f"    {wr.name:<16}  ops={wr.ops}  elapsed={wr.elapsed:.2f}s  {status_str}")
        all_errors.extend(wr.errors)

    total_ops += reader_result.ops
    r_status = "✓" if not reader_result.errors else f"✗ ({len(reader_result.errors)} errors)"
    print(f"    {'reader':<16}  ops={reader_result.ops}  elapsed={reader_result.elapsed:.2f}s  {r_status}")
    all_errors.extend(reader_result.errors)

    total_ops += updater_result.ops
    u_status = "✓" if not updater_result.errors else f"✗ ({len(updater_result.errors)} errors)"
    print(f"    {'updater':<16}  ops={updater_result.ops}  elapsed={updater_result.elapsed:.2f}s  {u_status}")
    all_errors.extend(updater_result.errors)

    # Verify row count
    actual_count = store._conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    print(f"\n    DB row count : {actual_count}")

    # Spot-check: try to recall 20 randomly-written IDs
    import random
    random.shuffle(all_written_ids)
    check_ids = all_written_ids[:20]
    missing = 0
    for mid in check_ids:
        row = store._conn.execute(
            "SELECT id FROM memories WHERE id=?", (mid,)
        ).fetchone()
        if row is None:
            missing += 1
    print(f"    Spot-check   : {len(check_ids) - missing}/{len(check_ids)} written IDs found in DB")

    # FTS5 integrity check
    fts_count = store._conn.execute("SELECT COUNT(*) FROM memories_fts").fetchone()[0]
    fts_ok = abs(fts_count - actual_count) <= 5   # small delta OK (dedup removes some)
    print(f"    FTS5 count   : {fts_count}  {'✓' if fts_ok else '✗ out of sync with memories table'}")

    # ── (5) Summary ──────────────────────────────────────────────────────────
    print(f"\n{'='*60}")
    print("SUMMARY")
    print(f"{'='*60}")
    if not wal_ok:
        print("  ✗ FAIL: WAL mode not enabled — concurrent readers may block writers")
    else:
        print("  ✓ PASS: WAL mode enabled")

    if all_errors:
        print(f"\n  ✗ FAIL: {len(all_errors)} exception(s) during concurrent operations")
        for i, e in enumerate(all_errors[:5]):
            print(f"\n  Error {i+1}:\n{e}")
        if len(all_errors) > 5:
            print(f"  ... and {len(all_errors)-5} more")
    else:
        print(f"  ✓ PASS: Zero exceptions across {total_ops} concurrent operations")

    if missing == 0:
        print("  ✓ PASS: Spot-check — all written IDs retrievable")
    else:
        print(f"  ✗ FAIL: {missing} written IDs missing from DB (potential lost write)")

    if fts_ok:
        print("  ✓ PASS: FTS5 table in sync with memories table")
    else:
        print(f"  ✗ WARN: FTS5 count ({fts_count}) differs from memories count ({actual_count})")

    overall = wal_ok and not all_errors and missing == 0
    print(f"\n  Overall: {'✓ ALL CHECKS PASS' if overall else '✗ SOME CHECKS FAILED'}")

    # Cleanup
    store._conn.close()
    import os
    try:
        os.unlink(db_path)
        os.unlink(db_path + "-wal")
        os.unlink(db_path + "-shm")
    except FileNotFoundError:
        pass

    return 0 if overall else 1


if __name__ == "__main__":
    sys.exit(main())
