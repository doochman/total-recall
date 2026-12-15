#!/usr/bin/env python3
"""early_riser: start the agent that reads the night and writes the morning brief. Standard library only; this script itself spends no tokens.

    python3 tools/early_riser.py                    today's night; start it through the loop service (loopd), or directly if loopd cannot take it
    python3 tools/early_riser.py --night 2026-12-14 --state-dir ~/.local/state/total-recall/nightshift
    python3 tools/early_riser.py --print-prompt     the exact prompt (tools/early_riser.md with the night filled in), and stop
    python3 tools/early_riser.py --dry-run          say what would start and how; start nothing, write nothing
    python3 tools/early_riser.py --wait-minutes 90 --alarm     (what the timer runs) wait for the night to finish; if no summary.json ever comes, file a
                                                   top-priority "Night shift did not run" card and stop

How it starts the agent, in this order:
  1. loopd (tools/loopd.py), as a prompt on project total-recall with the capable tier. loopd owns the limits: 20 minutes (LOOPD_PROMPT_MINUTES) and
     3 USD (LOOPD_PROMPT_BUDGET), one run at a time, counted in the day's minutes. The token is read from $LOOPD_STATE/token (default
     ~/.local/state/total-recall/loopd/token) and never printed. loopd is used only if it answers and reports a prompt limit of at most 20 minutes.
  2. Directly: `claude -p` in a scratch folder, --max-budget-usd 3 and a 20-minute timeout, with a settings file that allows Read, Glob, Grep, the
     tr-board command and read-only git, and refuses Edit, Write, push, merge and everything else (dontAsk mode: nothing is asked, nothing is allowed
     that is not named).

It refuses to start when there is no summary.json for the night, or its schema is not nightshift/1: an agent told to read a file that is not there
would make the morning up. What it wrote about the start goes to <state>/<night>/early-riser.json.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

RECIPE = HERE / "early_riser.md"
STATE_DEFAULT = Path(os.environ.get("TR_NIGHTSHIFT_DIR") or "~/.local/state/total-recall/nightshift").expanduser()
LOOPD_URL = os.environ.get("LOOPD_URL", "http://127.0.0.1:7340").rstrip("/")
LOOPD_STATE = Path(os.environ.get("LOOPD_STATE", Path.home() / ".local/state/total-recall/loopd"))
HIVE = os.environ.get("HIVE", "http://127.0.0.1:8000").rstrip("/")
PROJECT = "total-recall"
MINUTES = 20
BUDGET_USD = 3
PROMPT_MAX = 4000          # characters: loopd refuses a longer prompt
SCRATCH = Path(os.environ.get("EARLY_RISER_SCRATCH", "~/tr-ns-scratch/early-riser")).expanduser()
SCHEMA = "nightshift/1"

ALLOW = ["Read", "Glob", "Grep", "Bash(tr-board:*)", "Bash(git -C * log*)", "Bash(git -C * show*)", "Bash(git -C * diff*)", "Bash(git -C * status*)"]
DENY = ["Edit", "Write", "NotebookEdit", "Bash(git push:*)", "Bash(git -C * push*)", "Bash(git -C * commit*)", "Bash(git -C * checkout*)", "Bash(git -C * switch*)",
        "Bash(git -C * worktree*)", "Bash(git -C * branch*)", "Bash(gh:*)", "Bash(rm:*)", "Bash(sudo:*)", "Bash(ssh:*)", "Bash(curl:*)", "Bash(docker:*)",
        "Read(~/.ssh/**)", "Read(~/.config/gh/**)", "Read(~/.aws/**)", "Read(**/dev-logins*)"]


class Refused(Exception):
    """The early riser must not start; the message says why in a sentence a person can act on."""


# ---------------------------------------------------------------- the night and the prompt

def summary_path(state_dir: Path, night: str) -> Path:
    return Path(state_dir) / night / "summary.json"


def load_summary(state_dir: Path, night: str) -> dict:
    """The night's summary, or Refused. Never guesses: no file, a file that is not JSON, or another schema all refuse."""
    f = summary_path(state_dir, night)
    if not f.is_file():
        raise Refused(f"no summary.json for the night {night} ({f}): the night shift did not run, or has not finished")
    try:
        data = json.loads(f.read_text())
    except (OSError, ValueError) as exc:
        raise Refused(f"{f} cannot be read ({exc})")
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise Refused(f"{f} has schema {data.get('schema') if isinstance(data, dict) else '?'!r}, not {SCHEMA!r}: this early riser does not understand it")
    return data


def recipe_text() -> str:
    """The prompt below the '---' line of tools/early_riser.md (the comment above it is for people)."""
    text = RECIPE.read_text()
    return text.split("\n---\n", 1)[1].strip() if "\n---\n" in text else text.strip()


def build_prompt(night: str, summary: Path, card_id: str = "") -> str:
    text = recipe_text().replace("{night}", night).replace("{summary}", str(summary)).replace("{card}", card_id or "(not given: find it with `tr-board find NIGHT SHIFT`)")
    if len(text) > PROMPT_MAX:
        raise ValueError(f"the early riser prompt is {len(text)} characters; the loop service takes at most {PROMPT_MAX}")
    return text


def standing_card_id(timeout=5) -> str:
    """The id of the NIGHT SHIFT card, or "" when the Hive does not answer or has none (the agent then finds it itself)."""
    try:
        import nightshift_post
        card = nightshift_post.find_standing(nightshift_post.hive_http(HIVE, timeout))
        return (card or {}).get("id", "")
    except (OSError, urllib.error.URLError, ValueError):
        return ""


# ---------------------------------------------------------------- starting it

def loopd_token() -> str:
    try:
        return (LOOPD_STATE / "token").read_text().strip()
    except OSError:
        return ""


def _request(method, url, token="", body=None, timeout=10):
    req = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}", "X-Loopd": "1"} if token else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def loopd_can_take_it(request=_request) -> tuple[bool, str]:
    """(yes, reason). loopd must answer, we must hold its token, prompts must be on, and its prompt limit must be at most 20 minutes."""
    token = loopd_token()
    if not token:
        return False, f"no loopd token at {LOOPD_STATE / 'token'}"
    try:
        st = request("GET", LOOPD_URL + "/api/status", token)
    except (OSError, urllib.error.URLError, ValueError) as exc:
        return False, f"loopd does not answer ({exc})"
    p = st.get("prompts") or {}
    if not p.get("on"):
        return False, "loopd has prompts turned off"
    if PROJECT not in (p.get("projects") or []):
        return False, f"loopd does not run prompts for the project {PROJECT}"
    if float(p.get("minutes", MINUTES)) > MINUTES:
        return False, f"loopd's prompt limit is {p.get('minutes')} minutes, more than {MINUTES}"
    return True, "loopd answers; limits are its own (LOOPD_PROMPT_MINUTES, LOOPD_PROMPT_BUDGET)"


def start_via_loopd(prompt: str, request=_request) -> dict:
    """Queue the prompt. loopd starts it when its run slot is free; the answer is {"id", "state", "card"}."""
    return request("POST", LOOPD_URL + "/api/prompt", loopd_token(), {"text": prompt, "project": PROJECT, "tier": "capable"})


def direct_settings() -> dict:
    return {"permissions": {"allow": ALLOW, "deny": DENY, "defaultMode": "dontAsk"}}


def direct_command(prompt: str, settings: Path, state_dir: Path) -> list[str]:
    return ["claude", "-p", prompt, "--model", "sonnet", "--permission-mode", "dontAsk", "--settings", str(settings), "--max-budget-usd", str(BUDGET_USD),
            "--output-format", "text", "--add-dir", str(state_dir)]


def start_direct(prompt: str, state_dir: Path, popen=subprocess.Popen) -> dict:
    """`claude -p` in the scratch folder, with a hard 20-minute timeout enforced by a detached `timeout` wrapper. Returns {"pid", "log"}."""
    SCRATCH.mkdir(parents=True, exist_ok=True)
    settings = SCRATCH / "settings.json"
    settings.write_text(json.dumps(direct_settings(), indent=1))
    log = SCRATCH / f"run-{time.strftime('%Y%m%dT%H%M%S')}.log"
    cmd = ["timeout", "--kill-after=30", f"{MINUTES}m", *direct_command(prompt, settings, state_dir)]
    with open(log, "wb") as out:
        proc = popen(cmd, cwd=str(SCRATCH), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True,
                     env={**os.environ, "TR_AGENT": "early-riser"})
    return {"pid": proc.pid, "log": str(log)}


def alarm_card(night: str, why: str, http=None) -> str:
    """The silence alarm: one top-priority card, never two for the same night. Returns its id, or "" if the Hive does not answer."""
    import nightshift_post
    http = http or nightshift_post.hive_http(HIVE)
    fp = f"night|missing|{night}"
    try:
        for t in http("GET", f"/api/tasks?project={PROJECT}&limit=10000").get("results", []):
            ns = (t.get("metadata") or {}).get("nightshift") or {}
            if ns.get("fingerprint") == fp and t.get("status") not in ("done", "rejected"):
                return t["id"]
        made = http("POST", "/api/tasks", {
            "title": f"Night shift did not run {night}", "project": PROJECT, "priority": 1,
            "description": (f"**What is wrong.** There is no summary.json for the night {night} in the state folder, and the early riser waited for it. {why}\n\n"
                            "**Do.** `systemctl --user status total-recall-nightshift.timer total-recall-nightshift.service`, then "
                            "`journalctl --user -u total-recall-nightshift -n 80 --no-pager`. Common causes: the timer is not enabled, the machine was off or asleep, the disk "
                            "is below the 15 GB floor, another run holds the lock.\n\n"
                            "**Accept.** `scripts/leave-desk doctor` shows the night shift with a last night of green or red, and tomorrow's summary.json exists by 05:30.\n\n"
                            "**Not proven.** Which of the causes it was."),
            "metadata": {"badge": "bug", "model_tier": "frontier", "size": "S", "sprint": "S1", "source": "nightshift", "blocked_by": [],
                         "nightshift": {"fingerprint": fp, "night": night, "first_seen_night": night, "nights_failing": 1}}})
        return made.get("id", "")
    except (OSError, urllib.error.URLError, ValueError):
        return ""


def wait_for_summary(state_dir: Path, night: str, minutes: float, sleep=time.sleep, now=time.monotonic, every=30.0) -> bool:
    """Wait up to `minutes` for the night's summary.json to appear (the night may still be running at 04:00). True if it is there."""
    deadline = now() + minutes * 60
    while not summary_path(state_dir, night).is_file():
        if now() >= deadline:
            return False
        sleep(every)
    return True


def record(state_dir: Path, night: str, data: dict) -> None:
    d = Path(state_dir) / night
    if d.is_dir():
        (d / "early-riser.json").write_text(json.dumps({"schema": "early-riser/1", "at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), **data}, indent=1) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--night", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--state-dir", default=str(STATE_DEFAULT))
    ap.add_argument("--via", choices=("auto", "loopd", "direct"), default="auto")
    ap.add_argument("--print-prompt", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--wait-minutes", type=float, default=0, help="wait this long for summary.json (the night may still be running)")
    ap.add_argument("--alarm", action="store_true", help="when no summary.json ever comes, file a top-priority card")
    a = ap.parse_args(argv)
    state_dir = Path(a.state_dir).expanduser()
    if a.wait_minutes and not summary_path(state_dir, a.night).is_file():
        print(f"waiting up to {a.wait_minutes:g} minutes for {summary_path(state_dir, a.night)}")
        wait_for_summary(state_dir, a.night, a.wait_minutes)
    try:
        load_summary(state_dir, a.night)
    except Refused as exc:
        print(f"refusing to start: {exc}", file=sys.stderr)
        if a.alarm and not a.dry_run:
            print(f"filed the alarm card {alarm_card(a.night, str(exc)) or '(the Hive did not answer)'}", file=sys.stderr)
        return 3
    card = standing_card_id()
    prompt = build_prompt(a.night, summary_path(state_dir, a.night), card)
    if a.print_prompt:
        print(prompt)
        return 0
    via, why = a.via, ""
    if via in ("auto", "loopd"):
        ok, why = loopd_can_take_it()
        via = "loopd" if ok else ("direct" if a.via == "auto" else "refused")
    if via == "refused":
        print(f"loopd cannot take it: {why}", file=sys.stderr)
        return 4
    print(f"early riser for {a.night}: via {via} ({why or 'asked for'}); {len(prompt)} characters; {MINUTES} minutes, {BUDGET_USD} USD")
    if a.dry_run:
        return 0
    if via == "loopd":
        try:
            r = start_via_loopd(prompt)
        except (OSError, urllib.error.URLError, ValueError) as exc:
            print(f"loopd refused or did not answer ({exc})", file=sys.stderr)
            return 4
        record(state_dir, a.night, {"via": "loopd", "prompt": r.get("id"), "state": r.get("state"), "card": r.get("card"), "minutes": MINUTES, "budget_usd": BUDGET_USD})
        print(f"queued in loopd: prompt {r.get('id')} ({r.get('state')}); it starts when loopd's run slot is free")
        return 0
    r = start_direct(prompt, state_dir)
    record(state_dir, a.night, {"via": "direct", "pid": r["pid"], "log": r["log"], "minutes": MINUTES, "budget_usd": BUDGET_USD})
    print(f"started claude -p, pid {r['pid']}, log {r['log']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
