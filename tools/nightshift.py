#!/usr/bin/env python3
"""nightshift: a deterministic control arm for Total Recall. Standard library only, no model, no tokens.

    python3 tools/nightshift.py                      run every suite in nightshift.toml (state in ~/.local/state/total-recall/nightshift)
    python3 tools/nightshift.py --only tr-tests      only these suite ids (comma or space separated)
    python3 tools/nightshift.py --dry-run            print the plan and what --post would send; run and write nothing
    python3 tools/nightshift.py --no-fetch           use the local origin/main as it is
    python3 tools/nightshift.py --post               also write cards to the Hive (off by default; nothing here posts unless asked)
    python3 tools/nightshift.py --post-only          post an existing night's summary.json again (cards by fingerprint, so nothing doubles)
    python3 tools/nightshift.py --post --dry-run     print the cards, closes and note a post would make, change nothing

What one night does (design: docs/research/NIGHT-SHIFT.md, measurements: docs/research/NIGHT-SHIFT-PROTOTYPE.md):

  1. Preflight: free disk (refuses below min_free_gb), docker answers, Hive /health answers.
  2. For each suite: a throwaway `git worktree add --detach` of the repo's origin/main (git fetch first, never prompting;
     if the fetch fails the local origin/main is used and that is recorded), run the command with a timeout, read the
     counts from the output, rerun once if it is red (red then green is "flaky"), remove the worktree.
  3. Write <state_dir>/<night>/summary.json (schema nightshift/1), one .log per suite and attempt, and resources.json.

The log is written through a pipe, never by pointing the child's stdout at a file: the snap docker client exits 1,
silently, when its stdout is a regular file.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import zlib
try:
    import tomllib                      # Python 3.11 and later
except ModuleNotFoundError:             # Python 3.10: the same parser, as the tomli package
    import tomli as tomllib             # type: ignore[no-redef]
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # nightshift_post.py sits beside this file, wherever it is started from

SCHEMA = "nightshift/1"
PARSERS = ("exit-code", "pytest-summary", "regress-tsv", "junit", "verify-summary")
VERIFY_GLOB = ".verify/runs/*/summary.json"
QUARANTINE_DAYS = 14
DEFAULT_STATE = Path("~/.local/state/total-recall/nightshift").expanduser()
DEFAULTS = {
    "min_free_gb": 15.0,
    "hive_url": "http://127.0.0.1:8000",
    "scratch_dir": "~/tr-ns-scratch/wt",
    "max_night_minutes": 225,
    "fetch_timeout": 30,
}


class ConfigError(ValueError):
    pass


# ---------------------------------------------------------------- config

def load_config(path) -> dict:
    """Read nightshift.toml. Returns {"settings": {...}, "suites": [ {...}, ... ]}; raises ConfigError on a bad file."""
    try:
        raw = tomllib.loads(Path(path).read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}")
    settings = dict(DEFAULTS)
    settings.update(raw.get("nightshift", {}))
    suites, seen = [], set()
    for i, s in enumerate(raw.get("suite", [])):
        for key in ("id", "repo", "command"):
            if not s.get(key):
                raise ConfigError(f"suite #{i + 1}: '{key}' is required")
        if s["id"] in seen:
            raise ConfigError(f"suite id '{s['id']}' appears twice")
        seen.add(s["id"])
        parser = s.get("parser", "exit-code")
        if parser not in PARSERS:
            raise ConfigError(f"suite {s['id']}: parser '{parser}' is not one of {', '.join(PARSERS)}")
        timeout = s.get("timeout", 1800)
        if not isinstance(timeout, int) or timeout <= 0:
            raise ConfigError(f"suite {s['id']}: timeout must be a positive number of seconds")
        rotate = s.get("rotate") or {}
        if rotate and (not isinstance(rotate.get("parts", 4), int) or rotate.get("parts", 4) < 1):
            raise ConfigError(f"suite {s['id']}: rotate.parts must be a whole number of at least 1")
        repo_path = str(Path(s["repo"]).expanduser())
        suites.append({
            "id": s["id"], "repo": repo_path, "command": s["command"],
            "project": s.get("project") or Path(repo_path).name.replace("_", "-"),   # a folder my_app is the project my-app unless the suite names one
            "rotate": {"parts": int(rotate.get("parts", 4)), "env": rotate.get("env", "ONLY"),
                       "makefile": rotate.get("makefile", "Makefile"), "var": rotate.get("var", "PRODUCTS")} if rotate else None,
            "repro": s.get("repro", ""),
            "timeout": timeout, "parser": parser, "rerun_on_red": bool(s.get("rerun_on_red", True)),
            "env": {str(k): str(v) for k, v in (s.get("env") or {}).items()},
            "ref": s.get("ref", "origin/main"), "needs_docker": bool(s.get("needs_docker", False)),
            "junit": s.get("junit", ""), "setup": s.get("setup", ""),
            "enabled": bool(s.get("enabled", True)), "note": s.get("note", ""),
        })
    host_only = []
    for i, h in enumerate(raw.get("host_only", [])):
        if not h.get("match") or not h.get("reason"):
            raise ConfigError(f"host_only #{i + 1}: 'match' and 'reason' are required (a known failure needs a reason)")
        host_only.append({"suite": h.get("suite", ""), "match": h["match"], "reason": h["reason"]})
    return {"settings": settings, "suites": suites, "host_only": host_only}


def pick_suites(suites, only):
    if not only:
        return [s for s in suites if s["enabled"]]
    want = [x for chunk in only for x in re.split(r"[,\s]+", chunk) if x]
    known = {s["id"] for s in suites}
    missing = [w for w in want if w not in known]
    if missing:
        raise ConfigError(f"unknown suite id(s): {', '.join(missing)} (known: {', '.join(sorted(known))})")
    return [s for s in suites if s["id"] in want]


# ---------------------------------------------------------------- preflight

def disk_free_gb(path) -> float:
    p = Path(path).expanduser()
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free / 2**30


def docker_answers(timeout=30) -> bool:
    try:
        return subprocess.run(["docker", "info"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def hive_answers(url, timeout=3) -> bool:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=timeout) as r:
            return r.status == 200
    except (OSError, urllib.error.URLError, ValueError):
        return False


def preflight(settings, suites, state_dir=None, *, disk_fn=disk_free_gb, docker_fn=docker_answers, hive_fn=hive_answers) -> dict:
    """ok is False when the machine must not run the night at all (disk). Docker down blocks only the suites that need it."""
    free = round(disk_fn(settings.get("scratch_dir", "~")), 1)
    docker = bool(docker_fn())
    hive = bool(hive_fn(settings["hive_url"]))
    notes, ok = [], True
    if free < settings["min_free_gb"]:
        ok = False
        notes.append(f"disk: {free} GB free is below the {settings['min_free_gb']} GB minimum; the night is refused")
    if not docker:
        blocked = [s["id"] for s in suites if s["needs_docker"]]
        notes.append("docker does not answer" + (f"; blocked: {', '.join(blocked)}" if blocked else ""))
    if not hive:
        notes.append("Hive does not answer: the files are the record, --post would fail")
    return {"ok": ok, "disk_free_gb": free, "docker": docker, "hive": hive, "notes": notes}


# ---------------------------------------------------------------- parsers

PYTEST_LINE = re.compile(r"(\d+)\s+(passed|failed|skipped|error|errors|xfailed|xpassed|deselected|warnings?)")
PYTEST_FAILED = re.compile(r"^(?:FAILED|ERROR)\s+(\S+?)(?:\s+-\s+(.*))?$", re.M)
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def parse_pytest_summary(text: str) -> dict:
    """The last pytest summary line, e.g. '3 failed, 120 passed, 2 skipped in 41.2s'. Returns counts and failures."""
    text = ANSI.sub("", text)
    counts, found = {"passed": 0, "failed": 0, "skipped": 0, "quarantined": 0}, False
    for line in reversed(text.splitlines()):
        hits = PYTEST_LINE.findall(line)
        if hits and re.search(r"\bin\s+[\d.]+s", line):
            for n, word in hits:
                word = {"error": "failed", "errors": "failed"}.get(word, word)
                if word in counts:
                    counts[word] += int(n)
            found = True
            break
    failures = []
    for m in PYTEST_FAILED.finditer(text):
        failures.append({"id": m.group(1), "message": (m.group(2) or "")[:300]})
    return {"counts": counts if found else None, "failures": failures}


def parse_regress_tsv(path: Path) -> dict:
    """tower-products out/regress/<stamp>/results.tsv, one row per step: pass, product, step, PASS|FAIL, seconds ("line" is the line's own steps).

    Returns counts, failures (id "product::step", so the fingerprint is suite|product|step), and extra["products"]: {product: "PASS"|"FAIL"} and
    extra["passed_ids"]: the ids of every step that passed (a card closes on a step that passed, not on one that was not run)."""
    counts, failures, products, passed = {"passed": 0, "failed": 0, "skipped": 0, "quarantined": 0}, [], {}, []
    for line in path.read_text().splitlines():
        cols = line.split("\t")
        if len(cols) < 4 or cols[3] not in ("PASS", "FAIL"):
            continue
        pid = f"{cols[1]}::{cols[2]}"
        if cols[3] == "PASS":
            counts["passed"] += 1
            passed.append(pid)
            products.setdefault(cols[1], "PASS")
        else:
            counts["failed"] += 1
            products[cols[1]] = "FAIL"
            failures.append({"id": pid, "message": f"pass {cols[0]} {cols[4] if len(cols) > 4 else ''}".strip()})
    return {"counts": counts, "failures": failures, "extra": {"products": products, "passed_ids": passed}}


VERIFY_COUNT = re.compile(r"([\d,]+)\s+(passed|failed|skipped)")
VERIFY_TIMING = re.compile(r"\s*\(?\d+(?:\.\d+)?\s?m?s\)?$")


def _verify_name(raw: str) -> str:
    return VERIFY_TIMING.sub("", " ".join(str(raw).split())).strip()


def parse_verify_summary(path: Path) -> dict:
    """Command Center ./verify: <worktree>/.verify/runs/<id>/summary.json (scripts/verify/verify.py, write_artifacts).

    One entry per stage: name, status (pass | fail | skip | cached), seconds, summary text ("17,739 passed . 14 failed . 761 skipped"), failures
    [[name, message], ...]. Counts are the sums of the numbers in the stage summaries. A failed stage with no failure lines becomes one failure named
    after the stage, so a red run is never nameless. The frontend stage lists each failed test twice (once short, once as file > suite > test): the short
    ones are dropped when the long form exists. extra["stages"] is {stage: status}."""
    data = json.loads(path.read_text())
    counts, failures, stages = {"passed": 0, "failed": 0, "skipped": 0, "quarantined": 0}, [], {}
    for st in data.get("stages", []):
        name, status = str(st.get("name", "?")), str(st.get("status", ""))
        stages[name] = status
        for n, word in VERIFY_COUNT.findall(str(st.get("summary", ""))):
            counts[word] += int(n.replace(",", ""))
        if status not in ("fail", "error", "timeout"):
            continue
        raw = [(_verify_name(f[0] if isinstance(f, (list, tuple)) and f else f), str(f[1] if isinstance(f, (list, tuple)) and len(f) > 1 else "")) for f in st.get("failures", [])]
        longform = [n for n, _ in raw if " > " in n]
        seen = set()
        for n, msg in raw:
            if " > " not in n and any(n in long for long in longform):
                continue
            if n and n not in seen:
                seen.add(n)
                failures.append({"id": f"{name}::{n}", "message": msg[:300] or str(st.get("summary", ""))[:300], "stage": name})
        if not any(f["stage"] == name for f in failures):
            failures.append({"id": f"{name}::stage failed", "message": str(st.get("summary", ""))[:300], "stage": name})
    if not any(stages.values()):
        counts = None  # type: ignore[assignment]
    return {"counts": counts, "failures": failures, "extra": {"stages": stages, "verify_exit": data.get("exit"), "verify_sha": data.get("sha", "")}}


def parse_junit(path: Path) -> dict:
    counts, failures = {"passed": 0, "failed": 0, "skipped": 0, "quarantined": 0}, []
    root = ET.parse(path).getroot()
    for case in root.iter("testcase"):
        name = f"{case.get('classname', '')}::{case.get('name', '')}".strip(":")
        bad = case.find("failure") if case.find("failure") is not None else case.find("error")
        if bad is not None:
            counts["failed"] += 1
            failures.append({"id": name, "message": (bad.get("message") or (bad.text or ""))[:300]})
        elif case.find("skipped") is not None:
            counts["skipped"] += 1
        else:
            counts["passed"] += 1
    return {"counts": counts, "failures": failures}


def parse_output(parser: str, log_text: str, workdir: Path, junit_glob: str = "") -> dict:
    """Returns {"counts": {...}|None, "failures": [...], "extra": {...}}. A parser that finds nothing returns counts None."""
    out = {"counts": None, "failures": [], "extra": {}}
    try:
        if parser == "pytest-summary":
            out.update(parse_pytest_summary(log_text))
        elif parser == "regress-tsv":
            files = sorted(workdir.glob("out/regress/*/results.tsv"))
            if files:
                parsed = parse_regress_tsv(files[-1])
                out["extra"].update(parsed.pop("extra"))
                out.update(parsed)
                out["extra"]["results_tsv"] = files[-1]
        elif parser == "verify-summary":
            files = sorted(workdir.glob(junit_glob or VERIFY_GLOB), key=lambda f: f.stat().st_mtime)
            if files:
                parsed = parse_verify_summary(files[-1])
                out["extra"].update(parsed.pop("extra"))
                out.update(parsed)
                out["extra"]["verify_json"] = files[-1]
        elif parser == "junit":
            files = sorted(workdir.glob(junit_glob or "**/junit*.xml"))
            if files:
                out.update(parse_junit(files[-1]))
                out["extra"]["junit"] = files[-1]
    except (OSError, ET.ParseError, ValueError, KeyError, TypeError) as exc:
        out["extra"]["parse_error"] = str(exc)
    return out


def fingerprint(suite_id: str, failure_id: str) -> str:
    """Stable text: never a line number, timestamp or id. File, then test name; parametrize ids and numbers stripped."""
    name = re.sub(r"\[[^\]]*\]", "", failure_id)
    name = re.sub(r":\d+\b", "", name)
    return f"{suite_id}|" + name.replace("::", "|")


# ---------------------------------------------------------------- known failures and quarantine

def load_quarantine(state_dir: Path, night: str) -> dict:
    """state_dir/quarantine.json (schema quarantine/1). Returns {"active": {fingerprint: entry}, "listed": n, "expired": n, "file": name}.

    An entry expires on its `expires` date (14 days after it was added unless it says otherwise) and then counts again: a quarantine cannot hide a bug for ever.
    Nothing here adds an entry; quarantine is a decision, so only a person edits the file."""
    f = Path(state_dir) / "quarantine.json"
    out = {"active": {}, "listed": 0, "expired": 0, "file": f.name}
    try:
        entries = json.loads(f.read_text()).get("entries", [])
    except (OSError, ValueError, AttributeError):
        return out
    day = night[:10]
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict) or not e.get("fingerprint"):
            continue
        out["listed"] += 1
        expires = str(e.get("expires") or "")
        if not expires and e.get("added"):
            try:
                expires = (datetime.fromisoformat(str(e["added"])[:10]) + timedelta(days=QUARANTINE_DAYS)).strftime("%Y-%m-%d")
            except ValueError:
                expires = ""
        if expires and expires < day:
            out["expired"] += 1
        else:
            out["active"][e["fingerprint"]] = e
    return out


def known_kind(suite_id: str, failure: dict, host_only: list, quarantine: dict) -> dict | None:
    """Is this failure known? {"known_host_only": True, "reason": ...} or {"quarantined": True, "reason": ...} or None.
    A host-only entry matches when its suite is the suite (or empty) and its `match` is a substring of the failure id."""
    for h in host_only:
        if h["suite"] in ("", suite_id) and h["match"] in failure["id"]:
            return {"known_host_only": True, "reason": h["reason"]}
    q = quarantine["active"].get(failure["fingerprint"])
    if q:
        return {"quarantined": True, "reason": q.get("reason", "quarantined"), "quarantine_expires": q.get("expires", "")}
    return None


# ---------------------------------------------------------------- rotation of a long suite (the tower regress)

def parse_products(makefile_text: str, var: str = "PRODUCTS") -> list[str]:
    """The words after `PRODUCTS :=` in a Makefile, joining backslash-continued lines. Order is kept: it is the rotation's order."""
    text = makefile_text.replace("\\\n", " ")
    m = re.search(rf"^{re.escape(var)}\s*:?=\s*(.*)$", text, re.M)
    return m.group(1).split("#")[0].split() if m else []


def night_number(night: str) -> int:
    """A whole number that goes up by one a day, from the night label's date (a label like 2026-12-14-h counts as 2026-12-14)."""
    try:
        return date.fromisoformat(night[:10]).toordinal()
    except ValueError:
        return zlib.crc32(night.encode())


def tonight_slice(products: list[str], night: str, parts: int) -> list[str]:
    """Chunk number (night_number mod parts) of `parts` equal consecutive chunks. Every product is covered once in `parts` nights."""
    if not products or parts <= 1:
        return list(products)
    size = -(-len(products) // parts)
    k = night_number(night) % parts
    return products[k * size:(k + 1) * size]


def product_of_path(path: str) -> str | None:
    """products/<p>/... and releases/<env>/<p>.json belong to product p; nothing else is a product's source."""
    parts = path.split("/")
    if len(parts) >= 3 and parts[0] == "products":
        return parts[1]
    if len(parts) == 3 and parts[0] == "releases" and parts[2].endswith(".json"):
        return parts[2][:-5]
    return None


def changed_products(products: list[str], history: dict, new_sha: str, diff_names) -> dict:
    """{product: reason} for every product that must run tonight beyond its slice.

    history is {product: {"status", "sha"}}: its newest earlier record. A product whose last record is not green (red, or started and never finished) runs
    again ("not green last time"); one whose last record is green runs when `diff_names(old_sha, new_sha)` (the paths that changed, or None when
    git could not say) touches its folder or its pins ("changed since its last green night"). A product with no record is left to the slice."""
    out, cache = {}, {}
    for p in products:
        rec = history.get(p)
        if not rec:
            continue
        if rec.get("status") != "green":
            out[p] = f"not green last time ({rec.get('status', '?')} on {rec.get('night', '?')})"
            continue
        old = rec.get("sha", "")
        if not old or old == new_sha:
            continue
        if old not in cache:
            names = diff_names(old, new_sha)
            cache[old] = None if names is None else {product_of_path(n) for n in names}
        if cache[old] is None:
            out[p] = f"cannot compare with {old}: run it to be safe"
        elif p in cache[old]:
            out[p] = f"changed since its last green night ({old})"
    return out


def product_history(state_dir: Path, night: str, suite_id: str, limit: int = 40) -> dict:
    """{product: {"status", "sha", "night"}}: for each product the newest record in an earlier night's summary.json (suite entry's `products`)."""
    hist = {}
    for n, prev in enumerate(previous_summaries(state_dir, night)):
        if n >= limit:
            break
        entry = next((e for e in prev.get("suites", []) if e.get("id") == suite_id), None)
        for p, rec in ((entry or {}).get("products") or {}).items():
            hist.setdefault(p, {**rec, "night": prev.get("night", "")})
    return hist


def rotation_plan(suite, workdir: Path, night: str, state_dir: Path, sha: str) -> dict:
    """What tonight's rotation suite runs: {"products", "parts", "index", "slice", "changed" {product: reason}, "run" [...], "night_number"}."""
    rot = suite["rotate"]
    mk = workdir / rot["makefile"]
    products = parse_products(mk.read_text(), rot["var"]) if mk.is_file() else []
    if not products:
        raise ConfigError(f"no {rot['var']} list found in {mk}")
    sl = tonight_slice(products, night, rot["parts"])

    def diff_names(old, new):
        try:
            rc, out = git(suite["repo"], "diff", "--name-only", old, new, timeout=120)
        except subprocess.TimeoutExpired:
            return None
        return out.splitlines() if rc == 0 else None

    extra = changed_products(products, product_history(state_dir, night, suite["id"]), sha, diff_names)
    run = [p for p in products if p in set(sl) or p in extra]
    return {"products": len(products), "parts": rot["parts"], "index": night_number(night) % rot["parts"], "night_number": night_number(night),
            "slice": sl, "changed": extra, "run": run}


# ---------------------------------------------------------------- running things

def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _meminfo_used_gb() -> float:
    kv = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        k, _, v = line.partition(":")
        kv[k] = int(v.split()[0])
    return (kv["MemTotal"] - kv["MemAvailable"]) / 2**20


class Sampler(threading.Thread):
    """Machine-wide RAM used and 1-minute load, every few seconds. Docker containers count: rusage of the child does not see them."""

    def __init__(self, every=5.0):
        super().__init__(daemon=True)
        self.every, self.stop_ev = every, threading.Event()
        self.mem_min, self.mem_max, self.load_max, self.samples = 1e9, 0.0, 0.0, 0

    def run(self):
        while not self.stop_ev.is_set():
            try:
                used = _meminfo_used_gb()
                load = float(Path("/proc/loadavg").read_text().split()[0])
                self.mem_min, self.mem_max = min(self.mem_min, used), max(self.mem_max, used)
                self.load_max = max(self.load_max, load)
                self.samples += 1
            except (OSError, ValueError, KeyError):
                pass
            self.stop_ev.wait(self.every)

    def result(self) -> dict:
        self.stop_ev.set()
        if not self.samples:
            return {}
        return {"ram_used_gb_min": round(self.mem_min, 1), "ram_used_gb_peak": round(self.mem_max, 1),
                "ram_rise_gb": round(self.mem_max - self.mem_min, 1), "load1_peak": self.load_max, "samples": self.samples}


def run_command(command: str, cwd: Path, log_path: Path, timeout: float, env_extra=None) -> dict:
    """Run a shell command in its own process group, write its output to log_path through a pipe, kill the group on timeout.

    Returns {"rc", "timed_out", "seconds", "cpu_seconds", "resources"}. rc is 124 on timeout, as `timeout(1)` does."""
    env = dict(os.environ)
    env.update(env_extra or {})
    env.update({"CI": "1", "TERM": "dumb", "NO_COLOR": "1", "GIT_TERMINAL_PROMPT": "0"})
    before = _children_cpu()
    sampler = Sampler()
    sampler.start()
    t0 = time.monotonic()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    timed_out = False
    with open(log_path, "wb") as logf:
        try:
            proc = subprocess.Popen(["bash", "-c", command], cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as exc:
            logf.write(f"[nightshift] cannot start: {exc}\n".encode())
            sampler.result()
            return {"rc": 127, "timed_out": False, "seconds": 0.0, "cpu_seconds": 0.0, "resources": {}}

        def pump():
            for chunk in iter(lambda: proc.stdout.read(8192), b""):
                logf.write(chunk)
                logf.flush()

        t = threading.Thread(target=pump, daemon=True)
        t.start()
        try:
            rc = proc.wait(timeout=max(1.0, timeout))
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_group(proc)
            rc = 124
        except BaseException:  # Ctrl-C or SIGTERM to the runner: take the command's whole group with us, then let it propagate
            _kill_group(proc)
            sampler.result()
            raise
        t.join(timeout=10)
        if timed_out:
            logf.write(f"\n[nightshift] timed out after {int(timeout)}s; process group killed\n".encode())
    secs = round(time.monotonic() - t0, 1)
    cpu = round(_children_cpu() - before, 1)
    res = sampler.result()
    res["cpu_seconds"] = cpu
    res["cpu_cores_avg"] = round(cpu / secs, 2) if secs else 0
    return {"rc": rc, "timed_out": timed_out, "seconds": secs, "cpu_seconds": cpu, "resources": res}


def _children_cpu() -> float:
    import resource
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return r.ru_utime + r.ru_stime


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=10)
    except (ProcessLookupError, PermissionError):
        pass


def git(repo, *args, timeout=60, env=None):
    e = dict(os.environ)
    e.update({"GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=10"})
    e.update(env or {})
    p = subprocess.run(["git", "-C", str(repo), *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout, env=e)
    return p.returncode, p.stdout.strip()


def make_worktree(suite, scratch: Path, night: str, fetch: bool, fetch_timeout: int) -> dict:
    """A clean detached worktree at the suite's ref. Returns {"path", "sha", "branch", "fetched", "note"} or {"error"}."""
    repo = Path(suite["repo"])
    info = {"fetched": False, "note": ""}
    remote = suite["ref"].split("/")[0] if "/" in suite["ref"] else "origin"
    if fetch:
        try:
            rc, out = git(repo, "fetch", "--quiet", remote, timeout=fetch_timeout)
        except subprocess.TimeoutExpired:
            rc, out = 124, "fetch timed out"
        info["fetched"] = rc == 0
        if rc != 0:
            info["note"] = f"fetch failed ({out.splitlines()[-1][:120] if out else rc}); used the local {suite['ref']}"
    else:
        info["note"] = f"no fetch; used the local {suite['ref']}"
    rc, sha = git(repo, "rev-parse", "--short=8", suite["ref"])
    if rc != 0:
        return {"error": f"{suite['ref']} not found in {repo}: {sha}", **info}
    path = scratch / f"{suite['id']}-{night}"
    if path.exists():
        git(repo, "worktree", "remove", "--force", str(path))
        shutil.rmtree(path, ignore_errors=True)
    scratch.mkdir(parents=True, exist_ok=True)
    rc, out = git(repo, "worktree", "add", "--detach", "--quiet", str(path), suite["ref"], timeout=300)
    if rc != 0:
        return {"error": f"git worktree add failed: {out[-200:]}", **info}
    info.update({"path": path, "sha": sha, "branch": suite["ref"].split("/", 1)[-1]})
    return info


def remove_worktree(suite, path: Path):
    repo = Path(suite["repo"])
    try:
        git(repo, "worktree", "remove", "--force", str(path), timeout=300)
    except subprocess.TimeoutExpired:
        pass
    shutil.rmtree(path, ignore_errors=True)
    git(repo, "worktree", "prune")


def classify(a1_green: bool, a2_green: bool | None) -> str:
    """The flaky rule: green first time is green; red then green is flaky; red then red is red (a2 None: no rerun)."""
    if a1_green:
        return "green"
    if a2_green is None:
        return "red"
    return "flaky" if a2_green else "red"


def attempt(suite, workdir: Path, log_path: Path, timeout: float, env_extra=None) -> dict:
    res = run_command(suite["command"], workdir, log_path, timeout, {**suite["env"], **(env_extra or {})})
    text = log_path.read_text(errors="replace") if log_path.exists() else ""
    parsed = parse_output(suite["parser"], text, workdir, suite["junit"])
    counts = parsed["counts"]
    if res["timed_out"]:
        green = False
    elif suite["parser"] == "exit-code" or counts is None:
        green = res["rc"] == 0
    else:
        green = res["rc"] == 0 and counts["failed"] == 0
    res.update({"green": green, "counts": counts, "failures": parsed["failures"], "extra": parsed["extra"], "log_lines": text.count("\n")})
    return res


COPIED = {"results_tsv": "results.tsv", "junit": "junit.xml", "verify_json": "verify.json"}


def settle_known(entry, fails, ctx):
    """Flag known failures (host-only, quarantined) and return (real failures, counts adjusted). A known failure is reported, never carded."""
    for f in fails:
        k = known_kind(entry["id"], f, ctx["host_only"], ctx["quarantine"])
        if k:
            f.update(k)
    return [f for f in fails if not f.get("known_host_only") and not f.get("quarantined")]


def run_suite(suite, ctx) -> tuple[dict, dict]:
    """Returns (summary entry, resources entry)."""
    entry = {"id": suite["id"], "repo": Path(suite["repo"]).name, "repo_path": suite["repo"], "project": suite["project"], "command": suite["command"],
             "status": "blocked", "started": now_iso(), "seconds": 0, "attempts": 0}
    resources = {"attempts": []}
    if suite["needs_docker"] and not ctx["preflight"]["docker"]:
        entry["note"] = "docker does not answer"
        return entry, resources
    remaining = ctx["deadline"] - time.monotonic()
    if remaining <= 30:
        entry.update(status="skipped", note="the night's time window was used up before this suite")
        return entry, resources
    wt = make_worktree(suite, ctx["scratch"], ctx["night"], ctx["fetch"], ctx["settings"]["fetch_timeout"])
    if "error" in wt:
        entry["note"] = wt["error"]
        return entry, resources
    entry.update({"sha": wt["sha"], "branch": wt["branch"], "fetched": wt["fetched"]})
    if wt["note"]:
        entry["note"] = wt["note"]
    t0 = time.monotonic()
    nightdir: Path = ctx["nightdir"]
    try:
        rot, env_extra = None, {}
        if suite["rotate"]:
            try:
                rot = rotation_plan(suite, wt["path"], ctx["night"], ctx["state_dir"], wt["sha"])
            except (ConfigError, OSError) as exc:
                entry["note"] = f"rotation failed: {exc}"
                return entry, resources
            entry["rotation"] = rot
            env_extra = {suite["rotate"]["env"]: " ".join(rot["run"])}
        if suite["setup"]:
            setup = run_command(suite["setup"], wt["path"], nightdir / f"{suite['id']}.setup.log", min(suite["timeout"], remaining), suite["env"])
            resources["setup"] = {"seconds": setup["seconds"], "rc": setup["rc"], **setup["resources"]}
            if setup["rc"] != 0:
                entry.update(status="blocked", note=f"setup failed (rc {setup['rc']}); see {suite['id']}.setup.log")
                return entry, resources
        attempts = []
        a1 = attempt(suite, wt["path"], nightdir / f"{suite['id']}.log", min(suite["timeout"], remaining), env_extra)
        attempts.append(a1)
        a2 = None
        if not a1["green"] and not a1["timed_out"] and suite["rerun_on_red"]:
            left = ctx["deadline"] - time.monotonic()
            if left > 30:
                env2 = dict(env_extra)
                if rot is not None:  # a rotation suite reruns only what failed, not the whole slice
                    bad = sorted({f["id"].split("::")[0] for f in a1["failures"]} - {"line"})
                    env2[suite["rotate"]["env"]] = " ".join(bad or rot["run"])
                a2 = attempt(suite, wt["path"], nightdir / f"{suite['id']}.rerun.log", min(suite["timeout"], left), env2)
                attempts.append(a2)
        status = "timeout" if a1["timed_out"] else classify(a1["green"], None if a2 is None else a2["green"])
        last = attempts[-1]
        entry.update({"status": status, "attempts": len(attempts), "log": f"{suite['id']}.log"})
        counts = dict(last["counts"]) if last["counts"] is not None else None
        for key, ext in COPIED.items():
            if key in last["extra"]:
                dest = nightdir / f"{suite['id']}.{ext}"
                shutil.copyfile(last["extra"][key], dest)
                entry[key] = dest.name
        if "stages" in last["extra"]:
            entry["stages"] = last["extra"]["stages"]
        if rot is not None:
            seen = {}
            for a in attempts:
                seen.update(a["extra"].get("products") or {})
            entry["products"] = {p: {"status": {"PASS": "green", "FAIL": "red"}.get(seen.get(p, ""), "unrun"), "sha": wt["sha"]} for p in rot["run"]}
        if status in ("red", "timeout"):
            fails = [{"id": f["id"], "result": "failed_twice" if a2 is not None else ("timeout" if status == "timeout" else "failed"),
                      "fingerprint": fingerprint(suite["id"], f["id"]), "message": f["message"], "log": entry["log"],
                      **({"stage": f["stage"]} if f.get("stage") else {})} for f in last["failures"]][:200]
            if status == "timeout":
                entry["note"] = (entry.get("note", "") + f"; timed out after {int(min(suite['timeout'], remaining))}s").strip()
            elif not fails:
                entry["note"] = (entry.get("note", "") + f"; red with exit code {last['rc']} and no parsable failure lines").strip()
            if not fails:  # a red suite is never nameless: one failure for the whole suite, so a card and a fingerprint exist
                fails = [{"id": "suite", "result": "timeout" if status == "timeout" else "failed", "fingerprint": f"{suite['id']}|suite", "log": entry["log"],
                          "message": (entry.get("note") or f"{suite['id']} is {status}").lstrip("; ")[:300]}]
            real = settle_known(entry, fails, ctx)
            known = len(fails) - len(real)
            if known and counts is not None:
                counts["quarantined"] += known
                counts["failed"] = max(0, counts["failed"] - known)
            if status == "red" and known and not real:
                entry["status"] = "green"
                entry["note"] = (entry.get("note", "") + f"; {known} known failure(s) (host-only or quarantined) reported, not counted").lstrip("; ")
            entry["failures"] = fails
        elif status == "flaky":
            second = {f["id"] for f in a2["failures"]}
            entry["failures"] = []
            entry["flaky"] = [{"id": f["id"], "fingerprint": fingerprint(suite["id"], f["id"]), "note": "failed pass 1, passed on rerun"}
                              for f in a1["failures"] if f["id"] not in second][:50] or \
                             [{"id": suite["id"], "fingerprint": f"{suite['id']}|suite", "note": "red on pass 1 (exit " + str(a1["rc"]) + "), green on rerun"}]
        else:
            entry["failures"] = []
        if counts is not None:
            entry["counts"] = counts
        resources["attempts"] = [{"seconds": a["seconds"], "rc": a["rc"], "log_lines": a["log_lines"], **a["resources"]} for a in attempts]
    finally:
        entry["seconds"] = round(time.monotonic() - t0, 1)
        remove_worktree(suite, wt["path"])
    return entry, resources


# ---------------------------------------------------------------- the night

def previous_summaries(state_dir: Path, night: str):
    for d in sorted((p for p in state_dir.glob("*/summary.json") if p.parent.name < night), reverse=True):
        try:
            yield json.loads(d.read_text())
        except (OSError, ValueError):
            continue


def previous_entry(state_dir: Path, night: str, suite_id: str):
    """(summary, entry) for each earlier night where this suite ran to a verdict, newest first."""
    for prev in previous_summaries(state_dir, night):
        e = next((x for x in prev.get("suites", []) if x.get("id") == suite_id), None)
        if e and e.get("status") in ("green", "flaky", "red", "timeout"):
            yield prev, e


def real_fingerprints(entry) -> set:
    return {f["fingerprint"] for f in entry.get("failures", []) if not f.get("known_host_only") and not f.get("quarantined")}


def commits_between(repo, old: str, new: str, limit=10) -> dict:
    try:
        rc, out = git(repo, "log", "--oneline", f"{old}..{new}", timeout=60)
    except subprocess.TimeoutExpired:
        return {}
    if rc != 0:
        return {}
    lines = out.splitlines()
    return {"commit_count": len(lines), "commits": lines[:limit]}


def compare_to_last_green(entry, state_dir: Path, night: str, repo=None):
    """Fill compared_to_last_green from the newest earlier summary where this suite was green or flaky: its sha and night, how many of tonight's
    failures are new against the last night the suite ran, still failing, or fixed, and (given the repo) the commits in between."""
    last = next(((prev, old) for prev, old in previous_entry(state_dir, night, entry["id"]) if old["status"] in ("green", "flaky")), None)
    if not last:
        return
    prev, old = last
    now = real_fingerprints(entry)
    before = next((real_fingerprints(e) for _, e in previous_entry(state_dir, night, entry["id"])), set())
    cmp = {"sha": old.get("sha", ""), "night": prev.get("night", ""), "new_failures": len(now - before), "still_failing": len(now & before), "fixed": len(before - now)}
    if repo and old.get("sha") and entry.get("sha") and old["sha"] != entry["sha"]:
        cmp.update(commits_between(repo, old["sha"], entry["sha"]))
    entry["compared_to_last_green"] = cmp


def add_history(entry, state_dir: Path, night: str):
    """first_seen_night and nights_failing on each real failure: the run of earlier nights, back from last night, where the same fingerprint failed.
    A night where a rotation suite did not run that product does not break the run."""
    for f in entry.get("failures", []):
        if f.get("known_host_only") or f.get("quarantined"):
            continue
        parts = f["fingerprint"].split("|")
        streak, first = 0, night
        for prev, e in previous_entry(state_dir, night, entry["id"]):
            if e.get("products") is not None and len(parts) > 1 and parts[1] not in e["products"] and parts[1] != "line":
                continue
            if f["fingerprint"] not in real_fingerprints(e):
                break
            streak, first = streak + 1, prev.get("night", first)
        f["first_seen_night"], f["nights_failing"] = first, streak + 1


def night_status(entries, pre) -> str:
    if not pre["ok"]:
        return "blocked"
    sts = [e["status"] for e in entries]
    if any(s == "skipped" for s in sts):
        return "partial"
    if sts and all(s == "blocked" for s in sts):
        return "blocked"
    if any(s in ("red", "timeout", "blocked") for s in sts):
        return "red"
    return "green"


def build_summary(night, started, finished, host, pre, entries, quarantine=None) -> dict:
    count = lambda st: sum(1 for e in entries if e["status"] == st)  # noqa: E731
    out = {
        "schema": SCHEMA, "night": night, "started": started, "finished": finished, "host": host,
        "status": night_status(entries, pre), "preflight": pre,
        "totals": {"suites": len(entries), "green": count("green"), "red": count("red") + count("timeout"), "flaky": count("flaky"),
                   "skipped": count("skipped"), "blocked": count("blocked")},
        "tokens_used": 0, "suites": entries,
    }
    if quarantine is not None:
        out["quarantine"] = {k: quarantine[k] for k in ("listed", "expired", "file")}
    return out


def sweep_stale(settings, suites, log=print):
    """A runner killed with SIGKILL leaves a worktree behind (and, under snap docker, possibly a container). Remove ours from the scratch folder."""
    scratch = Path(settings["scratch_dir"]).expanduser()
    for s in suites:
        git(s["repo"], "worktree", "prune")
        for old in scratch.glob(f"{s['id']}-*") if scratch.exists() else []:
            log(f"sweeping a leftover worktree: {old}")
            remove_worktree(s, old)


def latest_night(state_dir: Path):
    found = sorted((p for p in Path(state_dir).glob("*/summary.json")), key=lambda p: p.parent.name)
    return found[-1].parent.name if found else None


def post_summary(summary, settings, nightdir: Path, *, dry=False, log=print, http=None):
    """Write the night to the Hive (cards for new reds, closes for green fingerprints, one note). Never raises: the files are the record."""
    try:
        import nightshift_post
        http = http or nightshift_post.hive_http(os.environ.get("HIVE", settings["hive_url"]))
        result = nightshift_post.post_night(summary, http, nightdir, dry=dry, log=log)
    except (OSError, urllib.error.URLError, ValueError) as exc:
        log(f"post failed ({exc}); the files are the record")
        return None
    log(f"{'would post' if dry else 'posted'}: {len(result['created'])} card(s), {len(result['commented'])} still-red comment(s), {len(result['closed'])} closed, note on {result['note']}")
    return result


def run_night(cfg, only, state_dir: Path, *, night=None, dry_run=False, fetch=True, post=False, preflight_fn=preflight, log=print, http=None) -> dict:
    settings = cfg["settings"]
    suites = pick_suites(cfg["suites"], only)
    night = night or datetime.now().strftime("%Y-%m-%d")
    pre = preflight_fn(settings, suites, state_dir)
    log(f"preflight: {json.dumps(pre)}")
    quarantine = load_quarantine(state_dir, night)
    if dry_run:
        log(f"dry run: night {night}, state {state_dir / night}")
        for s in suites:
            extra = f", rotation 1/{s['rotate']['parts']} of the products plus the changed ones" if s["rotate"] else ""
            log(f"  would run {s['id']}: {s['command']!r} in a worktree of {s['repo']} at {s['ref']} (timeout {s['timeout']}s, parser {s['parser']}, rerun {s['rerun_on_red']}{extra})")
        if post:
            log("  would post (only with --post): a card for each new red, a close for each fingerprint that went green, one note on the NIGHT SHIFT card;")
            log("  to see them for a night that ran: tools/nightshift.py --post-only --dry-run --night <night>")
        return build_summary(night, now_iso(), now_iso(), socket.gethostname(), pre, [], quarantine)
    nightdir = state_dir / night
    nightdir.mkdir(parents=True, exist_ok=True)
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    lock = open(state_dir / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit("another night shift holds the lock; refusing to overlap")
    sweep_stale(settings, suites, log)
    started = now_iso()
    entries, resources = [], {}
    ctx = {"preflight": pre, "scratch": Path(settings["scratch_dir"]).expanduser(), "night": night, "nightdir": nightdir, "fetch": fetch,
           "settings": settings, "deadline": time.monotonic() + settings["max_night_minutes"] * 60, "state_dir": state_dir,
           "host_only": cfg.get("host_only", []), "quarantine": quarantine}
    if pre["ok"]:
        for s in suites:
            log(f"[{now_iso()}] suite {s['id']}: start")
            entry, res = run_suite(s, ctx)
            entry["repro"] = s["repro"]
            compare_to_last_green(entry, state_dir, night, s["repo"])
            add_history(entry, state_dir, night)
            entries.append(entry)
            resources[s["id"]] = res
            log(f"[{now_iso()}] suite {s['id']}: {entry['status']} in {entry['seconds']}s (attempts {entry['attempts']})")
    else:
        for s in suites:
            entries.append({"id": s["id"], "repo": Path(s["repo"]).name, "project": s["project"], "command": s["command"], "status": "blocked", "started": now_iso(),
                            "seconds": 0, "attempts": 0, "note": "preflight refused the night"})
    summary = build_summary(night, started, now_iso(), socket.gethostname(), pre, entries, quarantine)
    (nightdir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (nightdir / "resources.json").write_text(json.dumps({"schema": "nightshift-resources/0", "suites": resources}, indent=2) + "\n")
    log(f"wrote {nightdir / 'summary.json'}: {summary['status']}")
    if post:
        post_summary(summary, settings, nightdir, log=log, http=http)
    else:
        log("not posting (--post writes cards for new reds, closes the ones that went green, and one note to the Hive)")
    lock.close()
    return summary


def default_config() -> str:
    """Your own suites live outside the repository: $TR_NIGHTSHIFT_CONFIG, then ~/.config/total-recall/nightshift.toml, then the repo's example."""
    if os.environ.get("TR_NIGHTSHIFT_CONFIG"):
        return os.environ["TR_NIGHTSHIFT_CONFIG"]
    own = Path("~/.config/total-recall/nightshift.toml").expanduser()
    return str(own if own.exists() else Path(__file__).resolve().parent.parent / "nightshift.toml")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config", default=default_config(), help="default: $TR_NIGHTSHIFT_CONFIG, ~/.config/total-recall/nightshift.toml, the repo's example")
    ap.add_argument("--state-dir", default=os.environ.get("TR_NIGHTSHIFT_DIR") or str(DEFAULT_STATE))
    ap.add_argument("--only", nargs="+", default=[], help="suite ids (comma or space separated)")
    ap.add_argument("--dry-run", action="store_true", help="run nothing and write nothing; with --post or --post-only, print what a post would do (the Hive is only read)")
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--post", action="store_true", help="write cards to the Hive (off by default)")
    ap.add_argument("--post-only", action="store_true", help="do not run anything: post the summary.json of --night (default: the newest night)")
    ap.add_argument("--night", help="override the night label (default: today's date)")
    a = ap.parse_args(argv)
    state_dir = Path(a.state_dir).expanduser()
    try:
        cfg = load_config(a.config)
        if a.post_only:
            night = a.night or latest_night(state_dir)
            f = state_dir / (night or "") / "summary.json"
            if not night or not f.is_file():
                print(f"no summary.json to post: {f}", file=sys.stderr)
                return 2
            summary = json.loads(f.read_text())
            post_summary(summary, cfg["settings"], f.parent, dry=a.dry_run)
            return 0
        summary = run_night(cfg, a.only, state_dir, night=a.night, dry_run=a.dry_run, fetch=not a.no_fetch, post=a.post)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    return {"green": 0, "red": 1, "blocked": 3, "partial": 4}.get(summary["status"], 1)


if __name__ == "__main__":
    sys.exit(main())
