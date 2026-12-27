#!/usr/bin/env python3
"""backlog_runner: work cards from a Total Recall Hive with any model, a local one included.

    python tools/backlog_runner.py --project total-recall --root ~/code/total-recall --provider ollama --model qwen2.5-coder:7b
    python tools/backlog_runner.py --project total-recall --root . --provider anthropic --model claude-haiku-5-5 --tier capable --max-cards 3

It follows docs/HARNESS.md: it claims the next card for the tier it runs (default ``local``) with a lease, lets the model work in a
small tool set, decides "done" itself by running the card's own check, and puts the evidence on the card. The model never decides
that a card is finished and never writes the evidence.

What makes a weak model safe to leave alone:

* It is only offered cards that say a local model may run them (``metadata.model_tier``), and only ones the linter accepts.
* A local card names its own check, ``metadata.accept_cmd`` (for example ``scripts/test.sh tests/test_hive.py -q -k slash``). The
  runner runs it, quotes its output as the evidence, and calls the card done only when it exits 0. The model's word counts for nothing.
* The tools are six: list, read, search, replace text, create a file, run the check. Paths stay inside ``--root``; ``.git`` is
  closed; there is no shell. The check command must start with an allowed prefix (``--allow-cmd``).
* In a git repository the work happens on a branch the runner makes (``tr/<card>``) from a clean tree and is committed there on
  success, never pushed. On failure the branch is dropped and the tree is left as it was.
* A step limit, a time limit (``--minutes``, on the Hive's clock) and a limit on invalid replies. When the model is stuck it
  releases the card with the reason, which is a good outcome: the card is then marked as needing a stronger model.

Standard library only. Providers: ``ollama`` (native chat API, so the context window can be set), ``openai`` (any
OpenAI-compatible server: llama.cpp, LM Studio, vLLM) and ``anthropic``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

DEFAULT_ALLOWED = ("scripts/test.sh", "python -m pytest", "python3 -m pytest", "pytest", "npm test", "npx vitest", "make ")
READ_LINES = 160
OUT_TAIL = 40
MAX_FILE_BYTES = 200_000

SYSTEM = """You work on one task in a code repository, using tools. Reply with ONE JSON object and nothing else, for example:
{"tool": "read_file", "path": "src/app.py", "start": 1, "end": 80}

Tools:
- list_dir {"path": "src"}                                    list a folder
- read_file {"path": "...", "start": 1, "end": 80}            read numbered lines (at most 160 at a time)
- search {"pattern": "regex", "path": "src"}                  find lines that match, in a folder or file
- replace_in_file {"path": "...", "old": "...", "new": "..."} change text: "old" must match the file exactly, once
                  add "all": true to change every match (a rename)
- create_file {"path": "...", "content": "..."}               make a NEW file (it must not exist)
- check {}                                                    run the task's check and see its output
- finish {"summary": "what you changed"}                      say you are done; the check is run for you
- give_up {"reason": "why you cannot do this"}                hand the task back

Rules: look before you change. Change as little as you can. Do not guess file contents: read them. When the check passes, call finish.
If the task needs more than you can do, call give_up with the reason. That is fine."""


# ── the Hive ──────────────────────────────────────────────────────────────────────────────────────────────────────────
class Hive:
    """The few Hive calls the loop needs. Replaceable in tests."""

    def __init__(self, url: str, token: str | None = None):
        self.url, self.token = url.rstrip("/"), token
        self.agent = self.ai = ""       # who the cards say did it: the runner's name and the model it drives

    def call(self, method: str, path: str, body: Any = None) -> Any:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        headers.update({k: v for k, v in (("X-TR-Agent", self.agent), ("X-TR-AI", self.ai), ("X-TR-Person", os.environ.get("TR_PERSON", ""))) if v and v.isascii()})
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"{e.code} {method} {path}: {e.read().decode('utf8', 'replace')[:200]}") from None

    def claim(self, project: str, agent: str, tier: str) -> dict | None:
        q = f"project={urllib.parse.quote(project)}&agent={urllib.parse.quote(agent)}&tier={tier}"
        return self.call("POST", f"/api/tasks/next?{q}").get("task")

    def heartbeat(self, tid: str, agent: str) -> None:
        self.call("POST", f"/api/tasks/{tid}/heartbeat?agent={urllib.parse.quote(agent)}")

    def release(self, tid: str, agent: str, reason: str) -> None:
        # A give-back that asks a person something must offer a choice (the Hive refuses it otherwise); a runner's model cannot,
        # so its question goes back as a statement, which reaches the person with the give-back's own choices.
        reason = reason[:400].rstrip()
        if reason.endswith("?"):
            reason = "Asked without options: " + reason.rstrip(" ?") + "."
        self.call("POST", f"/api/tasks/{tid}/release?agent={urllib.parse.quote(agent)}&reason={urllib.parse.quote(reason)}")

    def note(self, tid: str, agent: str, kind: str, body: str) -> None:
        self.call("POST", f"/api/tasks/{tid}/comments", {"author": agent, "kind": kind, "body": body[:19000]})

    def done(self, tid: str) -> None:
        self.call("PATCH", f"/api/tasks/{tid}", {"status": "done"})

    def attach(self, tid: str, agent: str, name: str, data: bytes) -> None:
        url = f"{self.url}/api/tasks/{tid}/attachments?name={urllib.parse.quote(name)}&by={urllib.parse.quote(agent)}"
        urllib.request.urlopen(urllib.request.Request(url, data=data, method="POST"), timeout=60).read()

    def minutes_left(self, timer: str) -> float | None:
        try:
            return float(self.call("GET", f"/api/timers/{urllib.parse.quote(timer)}")["remaining_minutes"])
        except Exception:
            return None


# ── the models ────────────────────────────────────────────────────────────────────────────────────────────────────────
def _load_llm():
    """The shared model client, loaded from its file so this script stays light: importing the package would pull in everything the Hive needs."""
    from importlib import util
    path = Path(__file__).resolve().parent.parent / "src" / "total_recall" / "llm.py"
    if path.is_file():
        spec = util.spec_from_file_location("total_recall_llm", path)
        mod = util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        return mod
    from total_recall import llm  # installed without the repository around it
    return llm


_llm = _load_llm()
extract_json, make_model = _llm.extract_json, _llm.make_model


# ── trust: a card's check runs only after a person on this machine has read it and said yes ────────────────────────────
def trust_file() -> Path:
    return Path(os.environ.get("TR_TRUST_FILE", "~/.config/total-recall/trusted-checks")).expanduser()


def check_hash(cmd: str) -> str:
    import hashlib
    return hashlib.sha256(cmd.strip().encode()).hexdigest()


def is_trusted(cmd: str) -> bool:
    """True when this exact command text was trusted with `tr trust`. Anyone who can write a card can write a command, so a
    command from the board never runs until a person at this machine has read it; one changed character asks again."""
    try:
        lines = trust_file().read_text().splitlines()
    except OSError:
        return False
    h = check_hash(cmd)
    return any(line.split(maxsplit=1)[:1] == [h] for line in lines)


# ── the tools ─────────────────────────────────────────────────────────────────────────────────────────────────────────
class Sandbox:
    """What the model may touch: files under one root, and one command, the card's own check."""

    def __init__(self, root: Path, accept_cmd: str, allowed: tuple[str, ...], timeout: int = 600):
        self.root, self.accept_cmd, self.allowed, self.timeout = root.resolve(), accept_cmd, allowed, timeout
        self.changed: set[str] = set()

    def path(self, rel: Any) -> Path:
        if not isinstance(rel, str) or not rel.strip():
            raise ValueError("path is required")
        p = (self.root / rel).resolve()
        if p != self.root and self.root not in p.parents:
            raise ValueError("that path is outside the working folder")
        if ".git" in p.relative_to(self.root).parts:
            raise ValueError("the .git folder is closed")
        return p

    def check_allowed(self) -> str | None:
        """Why the card's check may not be run, or None when it may."""
        cmd = (self.accept_cmd or "").strip()
        if not cmd:
            return "the card names no check (metadata.accept_cmd)"
        if not any(cmd.startswith(a) for a in self.allowed):
            return f"the card's check does not start with an allowed command ({', '.join(self.allowed)})"
        if any(x in cmd for x in ("&&", "||", ";", "|", "`", "$(", ">", "<")):
            return "the card's check must be one plain command, with no pipes, redirects or chaining"
        if not is_trusted(cmd):
            return f"the card's check is not trusted on this machine yet: a person reads it and runs `tr-board trust <card>` ({cmd[:120]})"
        return None

    def run_check(self) -> tuple[int, str]:
        bad = self.check_allowed()
        if bad:
            return 2, bad
        try:
            r = subprocess.run(shlex.split(self.accept_cmd), cwd=self.root, capture_output=True, text=True, timeout=self.timeout)
            out = (r.stdout + r.stderr).strip().splitlines()
            return r.returncode, "\n".join(out[-OUT_TAIL:])
        except subprocess.TimeoutExpired:
            return 124, f"the check ran longer than {self.timeout} seconds"
        except OSError as e:
            return 127, f"the check could not run: {e}"

    def tool(self, name: str, a: dict) -> str:
        if name == "list_dir":
            p = self.path(a.get("path", "."))
            if not p.is_dir():
                raise ValueError("not a folder")
            return "\n".join(sorted(f"{c.name}{'/' if c.is_dir() else ''}" for c in p.iterdir() if c.name != ".git")[:200]) or "(empty)"
        if name == "read_file":
            p = self.path(a.get("path"))
            if not p.is_file() or p.stat().st_size > MAX_FILE_BYTES:
                raise ValueError("not a readable text file")
            lines = p.read_text(errors="replace").splitlines()
            start = max(1, int(a.get("start") or 1))
            end = min(len(lines), int(a.get("end") or start + READ_LINES - 1), start + READ_LINES - 1)
            body = "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))
            return f"{p.relative_to(self.root)} lines {start}-{end} of {len(lines)}\n{body}"
        if name == "search":
            rx = re.compile(str(a.get("pattern", "")))
            base = self.path(a.get("path", "."))
            files = [base] if base.is_file() else [f for f in base.rglob("*") if f.is_file() and ".git" not in f.parts and "node_modules" not in f.parts and f.stat().st_size < MAX_FILE_BYTES]
            hits = []
            for f in files:
                try:
                    for i, line in enumerate(f.read_text(errors="strict").splitlines(), 1):
                        if rx.search(line):
                            hits.append(f"{f.relative_to(self.root)}:{i}: {line.strip()[:160]}")
                            if len(hits) >= 25:
                                return "\n".join(hits) + "\n(first 25 matches)"
                except (UnicodeDecodeError, OSError):
                    continue
            return "\n".join(hits) or "no match"
        if name == "replace_in_file":
            p = self.path(a.get("path"))
            old, new = a.get("old"), a.get("new")
            if not p.is_file() or not isinstance(old, str) or not old or not isinstance(new, str):
                raise ValueError("replace_in_file needs a file, a non-empty old text and a new text")
            text = p.read_text()
            n = text.count(old)
            every = a.get("all") is True
            if n == 0 or (n > 1 and not every):
                raise ValueError(f"\"old\" matches {n} times; it must match exactly once (or add \"all\": true to change every match). "
                                 "Read the file again and copy the text exactly.")
            p.write_text(text.replace(old, new) if every else text.replace(old, new, 1))
            self.changed.add(str(p.relative_to(self.root)))
            return f"changed {p.relative_to(self.root)}" + (f" ({n} places)" if n > 1 else "")
        if name == "create_file":
            p = self.path(a.get("path"))
            if p.exists() or not isinstance(a.get("content"), str):
                raise ValueError("create_file makes a new file: it must not exist, and content is required")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(a["content"])
            self.changed.add(str(p.relative_to(self.root)))
            return f"created {p.relative_to(self.root)}"
        if name == "check":
            code, out = self.run_check()
            return f"check exit {code}\n{out}"
        raise ValueError(f"no tool called {name}")


# ── git ───────────────────────────────────────────────────────────────────────────────────────────────────────────────
def git(root: Path, *args: str) -> tuple[int, str]:
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    return r.returncode, (r.stdout + r.stderr).strip()


class Branch:
    """The runner's own branch for one card, from a clean tree. A folder that is not a git repository is worked in place."""

    def __init__(self, root: Path, tid: str):
        self.root, self.name = root, f"tr/{tid[:8]}"
        self.active = git(root, "rev-parse", "--is-inside-work-tree")[0] == 0
        self.origin = ""

    def open(self) -> str | None:
        if not self.active:
            return None
        if git(self.root, "status", "--porcelain")[1]:
            return "the working tree is not clean (commit or stash first): the runner starts from a clean tree so it can undo itself"
        self.origin = git(self.root, "rev-parse", "--abbrev-ref", "HEAD")[1]
        git(self.root, "branch", "-D", self.name)
        code, out = git(self.root, "checkout", "-b", self.name)
        return None if code == 0 else out

    def keep(self, message: str) -> str:
        if not self.active:
            return ""
        git(self.root, "add", "-A")
        git(self.root, "-c", "user.name=tr-backlog-runner", "-c", "user.email=runner@localhost", "commit", "-q", "-m", message)
        sha = git(self.root, "rev-parse", "--short", "HEAD")[1]
        stat = git(self.root, "show", "--stat", "--format=", "HEAD")[1]
        self.diff = git(self.root, "show", "--format=", "HEAD")[1]
        git(self.root, "checkout", "-q", self.origin)
        return f"branch `{self.name}` commit `{sha}`\n```\n{stat}\n```"

    def drop(self) -> None:
        if not self.active:
            return
        git(self.root, "reset", "-q", "--hard")
        git(self.root, "clean", "-fdq")
        git(self.root, "checkout", "-q", self.origin)
        git(self.root, "branch", "-D", self.name)


# ── one card ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def files_block(sandbox: Sandbox, names: list) -> str:
    """The files a card names, read for the model before it starts: a weak model does better edited from what it was shown than from what it went looking for.
    A name may carry a range, ``src/app.py:480-520``, for a long file."""
    out = []
    for name in names[:3]:
        rng = re.match(r"^(.*?):(\d+)-(\d+)$", name)
        path, lo, hi = (rng.group(1), int(rng.group(2)), int(rng.group(3))) if rng else (name, 1, 220)
        try:
            lines = sandbox.path(path).read_text(errors="replace").splitlines()
            hi = min(hi, len(lines), lo + 259)
            out.append(f"--- {path} (lines {lo}-{hi} of {len(lines)})\n" + "\n".join(f"{i}: {lines[i - 1]}" for i in range(lo, hi + 1)))
        except (ValueError, OSError):
            out.append(f"--- {path}: cannot be read")
    return "\n\n".join(out)


def card_prompt(task: dict, accept_cmd: str, sandbox: Sandbox | None = None) -> str:
    meta = task.get("metadata") or {}
    names = [str(f) for f in (meta.get("files") or [])]
    shown = f"\n\nThe files the task is about:\n\n{files_block(sandbox, names)}\n" if sandbox and names else ""
    top = ""
    if sandbox:
        top = "\nTop of the repository: " + ", ".join(sorted(c.name + ("/" if c.is_dir() else "") for c in sandbox.root.iterdir() if c.name != ".git")[:30]) + "\n"
    return (f"TASK: {task['title']}\n\n{(task.get('description') or '')[:3500]}\n\n"
            f"Why this is yours: {meta.get('model_why', '')}\n"
            f"The check that decides whether you are done (the \"check\" tool runs it): {accept_cmd}\n{top}{shown}\n"
            + ("Make the change with replace_in_file, then call check." if names else "Start by finding the code the task is about with search or list_dir. Only read files that exist."))


def work_card(hive: Hive, task: dict, ask: Callable[[list[dict]], str], root: Path, agent: str, allowed: tuple[str, ...],
              max_steps: int, timer: str | None, log: Callable[[str], None]) -> str:
    """Take one claimed card as far as it goes. Returns ``done`` or ``released``."""
    tid, meta = task["id"], task.get("metadata") or {}
    sandbox = Sandbox(root, str(meta.get("accept_cmd") or ""), allowed)
    refusal = sandbox.check_allowed()
    if refusal:
        hive.release(tid, agent, f"cannot run unattended: {refusal}")
        log(f"released: {refusal}")
        return "released"
    branch = Branch(root, tid)
    problem = branch.open()
    if problem:
        hive.release(tid, agent, f"cannot start: {problem}")
        log(f"released: {problem}")
        return "released"

    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": card_prompt(task, sandbox.accept_cmd, sandbox)}]
    invalid, steps, reason, last_check = 0, 0, "", ""
    outcome = None
    seen: dict[str, int] = {}
    edited_at, checked_at = 0, 0     # the step of the last change and of the last check, so finished work is never thrown away

    def check_now(why: str) -> bool:
        nonlocal last_check, checked_at
        code, out = sandbox.run_check()
        last_check, checked_at = f"exit {code}\n{out}", steps
        log(f"step {steps}: the runner ran the check ({why}): exit {code}")
        if code != 0:
            msgs.append({"role": "user", "content": f"The runner ran the check for you ({why}); it fails (exit {code}):\n{out}"})
        return code == 0

    while outcome is None:
        left = hive.minutes_left(timer) if timer else None
        if left is not None and left <= 0:
            reason = "the loop's time ran out"
            break
        if steps >= max_steps:
            if sandbox.changed and checked_at < edited_at and check_now("the step limit was reached"):
                outcome = "passed"
                break
            reason = f"no result after {max_steps} steps"
            break
        if sandbox.changed and edited_at > checked_at and steps - edited_at >= 2 and check_now("two steps after a change"):
            outcome = "passed"
            break
        steps += 1
        try:
            hive.heartbeat(tid, agent)
        except RuntimeError:
            reason = "the lease was lost"
            break
        reply = ask(msgs)
        action = extract_json(reply)
        msgs.append({"role": "assistant", "content": reply[:3000]})
        if not action or "tool" not in action:
            invalid += 1
            if invalid >= 3:
                reason = "the model kept replying without a tool call"
                break
            msgs.append({"role": "user", "content": 'Reply with one JSON object such as {"tool": "read_file", "path": "..."}.'})
            continue
        name = str(action["tool"])
        log(f"step {steps}: {name} {json.dumps({k: (str(v)[:60]) for k, v in action.items() if k != 'tool'})}")
        # The same call again, or the same file read from the top with a longer end, is a loop: say so, and count it against the model.
        key = json.dumps({k: v for k, v in action.items() if k not in ("end",)}, sort_keys=True)
        seen[key] = seen.get(key, 0) + 1
        if seen[key] >= 3:
            invalid += 1
            if invalid >= 3:
                if sandbox.changed and checked_at < edited_at and check_now("the model was repeating itself"):
                    outcome = "passed"
                    break
                reason = "the model repeated itself instead of making progress"
                break
            msgs.append({"role": "user", "content": "You have done this already and it did not help. Do something different: search for the code, list a folder, or call give_up."})
            continue
        if name == "give_up":
            reason = f"the model gave up: {str(action.get('reason', ''))[:300]}"
            break
        if name == "finish":
            code, out = sandbox.run_check()
            last_check, checked_at = f"exit {code}\n{out}", steps
            if code == 0:
                outcome = "passed"
                break
            msgs.append({"role": "user", "content": f"The check still fails (exit {code}):\n{out}\nKeep working, or call give_up."})
            continue
        try:
            result = sandbox.tool(name, action)
            if name in ("replace_in_file", "create_file"):
                edited_at = steps
            elif name == "check":
                checked_at = steps
        except (ValueError, OSError, re.error) as e:
            result = f"error: {e}. If you are not sure where the code is, use search or list_dir."
        msgs.append({"role": "user", "content": result[:6000]})

    if outcome == "passed":
        message = f"{task['title']}\n\nCard {tid}. Done by {agent}; the card's check passed."
        where = branch.keep(message)
        hive.attach(tid, agent, "diff.txt", getattr(branch, "diff", "").encode())
        hive.note(tid, agent, "evidence", f"**Done by `{agent}`** in {steps} steps.\n\nThe card's own check, run by the runner:\n`{sandbox.accept_cmd}`\n```\n{last_check}\n```\n"
                                          f"Changed: {', '.join(sorted(sandbox.changed)) or 'nothing'}\n{where}\n\n_Not pushed. The branch is local; review before merging._")
        hive.done(tid)
        log("done")
        return "done"
    branch.drop()
    hive.note(tid, agent, "evidence", f"**`{agent}` could not finish this** ({steps} steps): {reason}.\n\nLast check:\n```\n{last_check or '(never run)'}\n```\nThe tree was restored. "
                                      "This card probably needs a stronger model: change `model_tier` if so.")
    hive.release(tid, agent, reason)
    log(f"released: {reason}")
    return "released"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", required=True)
    ap.add_argument("--root", type=Path, default=Path("."), help="the repository the cards are about (default: here)")
    ap.add_argument("--hive", default=os.environ.get("HIVE", "http://127.0.0.1:8000"))
    ap.add_argument("--provider", choices=("ollama", "openai", "anthropic"), default="ollama")
    ap.add_argument("--model", default="qwen2.5-coder:7b")
    ap.add_argument("--endpoint", help="provider base URL (default: the provider's usual one)")
    ap.add_argument("--tier", choices=("local", "capable", "frontier"), default="local", help="the strength of this model: only cards for it or below are offered")
    ap.add_argument("--agent", help="name written on the card (default: provider:model)")
    ap.add_argument("--max-cards", type=int, default=1)
    ap.add_argument("--max-steps", type=int, default=14)
    ap.add_argument("--num-ctx", type=int, default=8192, help="context window asked of Ollama")
    ap.add_argument("--minutes", type=float, help="stop after this long, on the Hive's clock")
    ap.add_argument("--allow-cmd", action="append", help="a command prefix a card's check may start with (repeatable)")
    ap.add_argument("--dry-run", action="store_true", help="show the card that would be claimed and its prompt; claim nothing, change nothing")
    args = ap.parse_args(argv)

    hive = Hive(args.hive, os.environ.get("HIVE_TOKEN"))
    agent = args.agent or f"{args.provider}:{args.model}"
    hive.agent, hive.ai = agent, args.model
    allowed = tuple(args.allow_cmd) if args.allow_cmd else DEFAULT_ALLOWED
    log = lambda s: print(f"[{time.strftime('%H:%M:%S')}] {s}", flush=True)  # noqa: E731

    if args.dry_run:
        q = f"project={urllib.parse.quote(args.project)}&status=todo&limit=2000"
        from importlib import util as _u
        cards = [t for t in hive.call("GET", f"/api/tasks?{q}")["results"]]
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src" / "total_recall"))
        spec = _u.spec_from_file_location("task_schema", Path(__file__).resolve().parent.parent / "src" / "total_recall" / "task_schema.py")
        ts = _u.module_from_spec(spec)
        spec.loader.exec_module(ts)  # type: ignore[union-attr]
        ok = [t for t in sorted(cards, key=lambda t: t["priority"]) if ts.tier_may_run(args.tier, t) and not any(p["level"] == "error" for p in ts.lint(t))
              and (t.get("metadata") or {}).get("kind") not in ("decide", "map")]
        for t in ok[:5]:
            print(f"{t['id'][:8]} p{t['priority']} {(t.get('metadata') or {}).get('model_tier')}  {t['title'][:90]}  check: {(t.get('metadata') or {}).get('accept_cmd', '(none)')}")
        print(f"{len(ok)} cards a {args.tier} model may take")
        return 0

    try:
        ask = make_model(args.provider, args.model, args.endpoint, args.num_ctx)
    except RuntimeError as exc:
        sys.exit(str(exc))
    timer = None
    if args.minutes:
        timer = f"runner-{int(time.time())}"
        hive.call("POST", f"/api/timers/{timer}?minutes={args.minutes}&owner={urllib.parse.quote(agent)}")
    results = []
    for _ in range(args.max_cards):
        task = hive.claim(args.project, agent, args.tier)
        if not task:
            log("nothing this model may take")
            break
        log(f"claimed {task['id'][:8]}: {task['title']}")
        results.append(work_card(hive, task, ask, args.root.resolve(), agent, allowed, args.max_steps, timer, log))
    if timer:  # the timer was this run's own: do not leave it on the board
        try:
            hive.call("DELETE", f"/api/timers/{timer}")
        except RuntimeError:
            pass
    print(json.dumps({"agent": agent, "results": results}))
    return 0 if all(r == "done" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
