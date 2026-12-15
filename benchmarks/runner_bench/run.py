#!/usr/bin/env python3
"""Runner benchmark: how much of a Total Recall card can a local model do, graded only by each task's check?

    python benchmarks/runner_bench/run.py --model qwen2.5-coder:7b --hive http://127.0.0.1:18600
    python benchmarks/runner_bench/run.py --selfcheck            # prove every task is solvable and fails before the change
    python benchmarks/runner_bench/run.py --report               # table from results/results.jsonl

Editing tasks go through tools/backlog_runner.py unchanged: a fresh card is created in a THROWAWAY Hive (never the live one),
the fixture is copied to a scratch folder, committed, and the runner claims the card and works it on a tr/<card> branch.
Pass means: the runner finished, and the card's own accept_cmd then passes on that branch with the original tests restored
(a model that edits the test to make it pass is marked "tampered", not passed). Non-editing tasks are one direct Ollama
call graded by a checker in tasks.py. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))
import tasks as T  # noqa: E402

RESULTS = HERE / "results" / "results.jsonl"


def http(method: str, url: str, body=None, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def sh(cmd: list[str], cwd: Path, timeout=120) -> tuple[int, str]:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout + r.stderr).strip()


def trust_env(scratch: Path) -> dict:
    """The runner refuses a card's check until a person has trusted that exact command (tr trust). The bench's checks are the
    fixed commands in tasks.py, reviewed with this repo, so the bench trusts them in its OWN scratch trust file and leaves the
    person's real one (~/.config/total-recall/trusted-checks) alone."""
    import hashlib
    import os
    f = scratch / "trusted-checks"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("".join(hashlib.sha256(t["accept_cmd"].strip().encode()).hexdigest() + "  " + t["accept_cmd"] + "\n" for t in T.EDITING))
    return {**os.environ, "TR_TRUST_FILE": str(f)}


def fresh_repo(dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(HERE / "fixture", dest, ignore=shutil.ignore_patterns("__pycache__"))
    sh(["git", "init", "-q", "-b", "main"], dest)
    sh(["git", "add", "-A"], dest)
    sh(["git", "-c", "user.name=bench", "-c", "user.email=bench@localhost", "commit", "-q", "-m", "fixture"], dest)


def apply_solution(root: Path, task: dict) -> None:
    for rel, old, new in task["solution"]:
        p = root / rel
        text = p.read_text()
        assert text.count(old) == 1, f"{task['id']}: solution text not unique in {rel}: {old!r}"
        p.write_text(text.replace(old, new, 1))


def selfcheck() -> int:
    bad = 0
    scratch = Path.home() / "tr-bench-scratch" / "selfcheck"
    for t in T.EDITING:
        root = scratch / t["id"]
        fresh_repo(root)
        before = sh(shlex.split(t["accept_cmd"]), root)[0]
        apply_solution(root, t)
        after = sh(shlex.split(t["accept_cmd"]), root)[0]
        ok = before != 0 and after == 0
        bad += not ok
        print(f"{t['id']} {t['kind']:8} fails before: {before != 0}  passes after reference solution: {after == 0}  {'OK' if ok else 'BAD'}")
    log = T.make_log()
    print("T09 checker accepts the key:", T.check_classify(json.dumps([{"n": i, "tier": c[1], "badge": c[2]} for i, c in enumerate(T.CARDS, 1)]))[0])
    print("T10 checker accepts a good summary:", T.check_summary("The test_push_batch test failed.\nKeyError: 'tenant_id' raised in sync/worker.py line 112.\nThe other warnings were retried and recovered.")[0],
          "| rejects a lazy one:", not T.check_summary("Tests failed with some errors.")[0], "| log lines:", len(log.splitlines()))
    return 1 if bad else 0


# ── editing tasks: through backlog_runner.py ──────────────────────────────────────────────────────────────────────────
def run_editing(t: dict, args, attempt: int) -> dict:
    slug = re.sub(r"\W+", "-", args.model)
    project = f"bench-{slug}"
    root = Path(args.scratch) / slug / f"{t['id']}-{attempt}"
    fresh_repo(root)
    for old in http("GET", f"{args.hive}/api/tasks?project={project}&limit=1000")["results"]:  # nothing stale to be claimed instead
        http("DELETE", f"{args.hive}/api/tasks/{old['id']}")
    card = http("POST", f"{args.hive}/api/tasks", {
        "title": t["title"], "description": t["description"], "project": project, "priority": 10,
        "metadata": {"badge": "no-regret", "model_tier": "local", "model_why": "benchmark task", "size": "S", "sprint": "S1",
                     "accept_cmd": t["accept_cmd"], "files": t["files"]}})
    cmd = [sys.executable, str(REPO / "tools" / "backlog_runner.py"), "--project", project, "--root", str(root), "--hive", args.hive,
           "--provider", "ollama", "--model", args.model, "--tier", "local", "--max-cards", "1", "--max-steps", str(args.max_steps),
           "--minutes", str(args.minutes), "--allow-cmd", "python3 -m unittest"]
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=args.minutes * 60 + 240,
                           env=trust_env(Path(args.scratch)))
        out, code = p.stdout + p.stderr, p.returncode
    except subprocess.TimeoutExpired as e:
        out, code = (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or ""), 124
    wall = time.time() - t0
    steps = [int(m) for m in re.findall(r"step (\d+):", out)]
    rec = {"task": t["id"], "kind": t["kind"], "model": args.model, "attempt": attempt, "wall_s": round(wall, 1), "steps": max(steps or [0]),
           "runner_exit": code}
    done = '"results": ["done"]' in out
    reason = ""
    m = re.search(r"released: (.*)", out)
    if m:
        reason = m.group(1).strip()
    tools = re.findall(r"step \d+: (\w+)", out)
    rec["tools"] = {k: tools.count(k) for k in sorted(set(tools))}
    rec["tool_errors"] = 0
    if done:
        branch = "tr/" + card["id"][:8]
        sh(["git", "checkout", "-q", branch], root)
        changed = sh(["git", "diff", "--name-only", "main", branch], root)[1].split()
        tampered = any(c.startswith("tests/") for c in changed)
        sh(["git", "checkout", "-q", "main", "--", "tests"], root)  # original tests back, whatever the model did
        verified = sh(shlex.split(t["accept_cmd"]), root)[0] == 0
        rec.update(changed=changed, tampered=tampered, verified=verified, pass_=bool(verified and not tampered))
        rec["failure"] = "" if rec["pass_"] else ("edited the tests" if tampered else "runner said done but the check fails on the branch")
        sh(["git", "checkout", "-q", "-f", "main"], root)
    else:
        rec.update(changed=[], pass_=False)
        rec["failure"] = reason or ("runner timed out" if code == 124 else f"no result (exit {code})")
    rec["log"] = out[-6000:]
    try:  # one card per attempt: a released card left in the Hive would be claimed by the next attempt
        http("DELETE", f"{args.hive}/api/tasks/{card['id']}")
    except Exception:  # noqa: BLE001
        pass
    return rec


# ── non-editing tasks: one direct Ollama call ─────────────────────────────────────────────────────────────────────────
def run_direct(t: dict, args, attempt: int) -> dict:
    prompt = t["prompt"] if t["prompt"] is not None else "Here is the log:\n\n" + T.make_log()
    body = {"model": args.model, "stream": False, "messages": [{"role": "system", "content": t["system"]}, {"role": "user", "content": prompt}],
            "options": {"num_ctx": 8192, "temperature": 0}}
    if t["json"]:
        body["format"] = "json"
    t0 = time.time()
    try:
        text = http("POST", f"{args.ollama}/api/chat", body, timeout=600)["message"]["content"]
    except Exception as e:  # noqa: BLE001
        return {"task": t["id"], "kind": t["kind"], "model": args.model, "attempt": attempt, "wall_s": round(time.time() - t0, 1), "pass_": False,
                "failure": f"call failed: {e}", "output": ""}
    wall = time.time() - t0
    ok, why = (T.check_classify if t["kind"] == "classify" else T.check_summary)(text)
    return {"task": t["id"], "kind": t["kind"], "model": args.model, "attempt": attempt, "wall_s": round(wall, 1), "pass_": ok,
            "failure": "" if ok else why, "detail": why, "output": text[:1500]}


def report() -> None:
    rows = [json.loads(line) for line in RESULTS.read_text().splitlines() if line.strip()]
    models = sorted({r["model"] for r in rows})
    kinds = ["exact", "bugfix", "twofile", "rename", "classify", "summarise"]
    print("| kind | " + " | ".join(models) + " |\n|---|" + "---|" * len(models))
    for k in kinds + ["ALL"]:
        cells = []
        for m in models:
            rs = [r for r in rows if r["model"] == m and (k == "ALL" or r["kind"] == k)]
            cells.append(f"{sum(r['pass_'] for r in rs)}/{len(rs)}" if rs else "-")
        print(f"| {k} | " + " | ".join(cells) + " |")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", action="append", help="repeatable")
    ap.add_argument("--hive", default="http://127.0.0.1:18600", help="a THROWAWAY Hive; the runner creates and claims cards in it")
    ap.add_argument("--ollama", default="http://127.0.0.1:11434")
    ap.add_argument("--attempts", type=int, default=2)
    ap.add_argument("--tasks", help="comma list, e.g. T01,T04,T09 (default: all)")
    ap.add_argument("--max-steps", type=int, default=14)
    ap.add_argument("--minutes", type=float, default=8, help="time limit per editing attempt")
    ap.add_argument("--scratch", default=str(Path.home() / "tr-bench-scratch" / "repos"))
    ap.add_argument("--selfcheck", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()
    if args.selfcheck:
        return selfcheck()
    if args.report:
        report()
        return 0
    if "127.0.0.1:8000" in args.hive or ":8000" in args.hive:
        sys.exit("refusing to run against port 8000: use a throwaway Hive")
    if not args.model:
        sys.exit("--model is required")
    wanted = set(args.tasks.split(",")) if args.tasks else None
    RESULTS.parent.mkdir(exist_ok=True)
    for model in args.model:
        args.model_cur = model
        a = argparse.Namespace(**{**vars(args), "model": model})
        for t in T.TASKS:
            if wanted and t["id"] not in wanted:
                continue
            for attempt in (1, 2, 3)[:args.attempts]:
                rec = (run_editing if t["editing"] else run_direct)(t, a, attempt)
                with RESULTS.open("a") as f:
                    f.write(json.dumps(rec) + "\n")
                print(f"{model:22} {t['id']} {t['kind']:9} #{attempt} {'PASS' if rec['pass_'] else 'fail'} {rec['wall_s']:6.1f}s  {rec.get('failure', '')[:100]}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
