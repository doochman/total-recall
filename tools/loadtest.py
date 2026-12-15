#!/usr/bin/env python3
"""Load test: many agents working one Hive at once, the way a squad would. Standard library only.

    python tools/loadtest.py --hive http://127.0.0.1:8000 --token <operator token> --agents 50 --minutes 5 [--cards 600]

It makes a board of its own (``loadtest-<time>``) with ``--cards`` cards, then runs ``--agents`` agents in threads. Each agent loops:
claim the next card (a lease), heartbeat, post evidence, then close it (four in five) or give it back with a question (one in five),
and, when the board has nothing for it, waits --idle seconds (1 makes it a stress test). --people threads read the inbox every
--look seconds, as open boards do. Every call's latency and result is recorded. At the end it prints, per kind of call, the
count, errors, p50, p95 and p99 in milliseconds, the calls a second, and whether any card was claimed twice at once (a lease that
did not hold). Exit 0 when the error rate is under 1% and p95 is under --p95 (default 300 ms); a squad server's targets
(docs/ARCHITECTURE.md, "Scale").
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict


class Hive:
    def __init__(self, base: str, token: str):
        self.base, self.token = base.rstrip("/"), token

    def call(self, method: str, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)


def pct(xs, p):
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--hive", default="http://127.0.0.1:8000")
    ap.add_argument("--token", default="")
    ap.add_argument("--agents", type=int, default=50)
    ap.add_argument("--minutes", type=float, default=5)
    ap.add_argument("--cards", type=int, default=600)
    ap.add_argument("--closed", type=int, default=0, help="also put this many closed (done) cards on the board first, as a board that "
                    "has been in use for a while has: most of a big board is done")
    ap.add_argument("--p95", type=float, default=300.0, help="the p95 latency target in milliseconds")
    ap.add_argument("--idle", type=float, default=10.0, help="seconds an agent waits when the board has nothing for it (1 = a stress test)")
    ap.add_argument("--work", type=float, default=0.0, help="seconds an agent works a card, on average: a random share before the heartbeat, another after "
                    "(0 = back to back, the most the Hive can take; a real agent takes minutes)")
    ap.add_argument("--people", type=int, default=10, help="people with the board open, each reading the inbox every --look seconds")
    ap.add_argument("--look", type=float, default=30.0, help="seconds between a person's inbox reads (the board's refresh)")
    a = ap.parse_args()
    hive = Hive(a.hive, a.token)
    board = f"loadtest-{int(time.time())}"
    t0 = time.time()
    for i in range(a.cards):
        hive.call("POST", "/api/tasks", {"title": f"Load card {i}", "project": board, "priority": 100 + i % 50,
                                         "metadata": {"accept": "the load test closes it", "model_tier": "capable"}})
    if a.closed:
        t1 = time.time()

        def close_some(n0: int, n1: int):
            for i in range(n0, n1):
                cid = hive.call("POST", "/api/tasks", {"title": f"Old card {i}", "project": board, "priority": 500,
                                                       "metadata": {"accept": "it was done", "model_tier": "capable"}})["id"]
                hive.call("PATCH", f"/api/tasks/{cid}", {"status": "done"})
        step = (a.closed + 7) // 8
        ts = [threading.Thread(target=close_some, args=(k, min(a.closed, k + step))) for k in range(0, a.closed, step)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        print(f"{a.closed} closed cards made in {time.time() - t1:.1f} s", flush=True)
    print(f"board {board}: {a.cards} cards made in {time.time() - t0:.1f} s; {a.agents} agents (idle wait {a.idle:g} s) and {a.people} "
          f"people (inbox every {a.look:g} s) for {a.minutes} min", flush=True)

    lat: dict[str, list[float]] = defaultdict(list)
    errs: dict[str, int] = defaultdict(int)
    lock = threading.Lock()
    holding: dict[str, str] = {}
    double = []
    stop = time.time() + a.minutes * 60

    def timed(kind, method, path, body=None):
        s = time.perf_counter()
        try:
            out = hive.call(method, path, body)
            ok = True
        except (urllib.error.URLError, OSError, ValueError):
            out, ok = None, False
        ms = (time.perf_counter() - s) * 1000
        with lock:
            lat[kind].append(ms)
            if not ok:
                errs[kind] += 1
        return out

    def agent(n: int):
        name = f"agent-{n}"
        rnd = random.Random(n)
        while time.time() < stop:
            got = timed("claim", "POST", f"/api/tasks/next?project={board}&agent={name}&lease_seconds=600")
            task = (got or {}).get("task")
            if not task:
                time.sleep(a.idle)
                continue
            tid = task["id"]
            with lock:
                if tid in holding:
                    double.append((tid, holding[tid], name))
                holding[tid] = name
            time.sleep(rnd.random() * a.work)
            timed("heartbeat", "POST", f"/api/tasks/{tid}/heartbeat?agent={name}&lease_seconds=600")
            time.sleep(rnd.random() * a.work)
            timed("evidence", "POST", f"/api/tasks/{tid}/comments", {"body": "load test evidence", "author": name, "kind": "evidence"})
            with lock:
                holding.pop(tid, None)            # let go before giving it back: another agent may claim it the moment the Hive answers
            if rnd.random() < 0.8:
                timed("done", "PATCH", f"/api/tasks/{tid}", {"status": "done"})
            else:
                timed("release", "POST", f"/api/tasks/{tid}/release?agent={name}&reason=" + urllib.parse.quote("a question"))

    def person(n: int):
        time.sleep(random.Random(1000 + n).random() * a.look)
        while time.time() < stop:
            timed("inbox", "GET", f"/api/inbox?project={board}")
            time.sleep(a.look)

    threads = [threading.Thread(target=agent, args=(i,), daemon=True) for i in range(a.agents)]
    threads += [threading.Thread(target=person, args=(i,), daemon=True) for i in range(a.people)]
    started = time.time()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.time() - started

    total = sum(len(v) for v in lat.values())
    bad = sum(errs.values())
    print(f"\n{'call':<10} {'count':>7} {'errors':>6} {'p50 ms':>8} {'p95 ms':>8} {'p99 ms':>8}")
    for k in sorted(lat):
        xs = lat[k]
        print(f"{k:<10} {len(xs):>7} {errs[k]:>6} {statistics.median(xs):>8.1f} {pct(xs, 95):>8.1f} {pct(xs, 99):>8.1f}")
    allx = [x for v in lat.values() for x in v]
    p95 = pct(allx, 95) or 0.0
    rate = bad / total if total else 1.0
    writes = sum(len(lat[k]) for k in ("claim", "heartbeat", "evidence", "done", "release"))      # a claim is a write, even an empty one
    print(f"\n{total} calls in {wall:.0f} s ({total / wall:.1f} a second, {writes / wall:.1f} writes a second), errors {rate:.2%}, p95 {p95:.0f} ms (target {a.p95:.0f}), "
          f"a card claimed twice at once: {len(double)}")
    ok = rate < 0.01 and p95 <= a.p95 and not double
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
