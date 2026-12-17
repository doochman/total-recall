"""Routines: cards made on a schedule, or when a command's output changes (``tr routines``).

Recurring work should not wait for someone to notice it (the Forge 0.48 release broke every Command Center PR for a day before anyone
adopted it). A routine is one entry in ``~/.config/total-recall/routines.json`` (``$TR_ROUTINES_FILE``), a list of::

    {"name": "forge-release", "project": "command-center",
     "title": "Adopt forge-cli {output}", "body": "**Accept.** ...",
     "trigger": "gh release view -R Agenticstiger/forge-cli --json tagName",       # optional: a command, run without a shell
     "schedule": "daily" | "weekly:mon" | "monthly:15",                            # optional
     "metadata": {"sprint": "later", "badge": "no-regret"}}                         # optional, copied to the card

A routine with a ``schedule`` is due once per period. A routine with a ``trigger`` is due when the command's output differs from
the last time it ran; the first run only records the output (a baseline), so a routine never opens a card for what already was.
With both, either makes it due. Never a duplicate: while a card made by a routine is still open (not done or rejected), the
routine makes no other. What was last seen lives in ``~/.local/state/total-recall/routines.json`` (``$TR_ROUTINES_STATE``).
``{output}`` and ``{date}`` in the title and body are replaced by the trigger's output (first line, 80 characters) and today's date.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any, Callable

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
CLOSED = ("done", "rejected")


def routines_path() -> Path:
    return Path(os.environ.get("TR_ROUTINES_FILE", "~/.config/total-recall/routines.json")).expanduser()


def state_path() -> Path:
    return Path(os.environ.get("TR_ROUTINES_STATE", "~/.local/state/total-recall/routines.json")).expanduser()


def load_routines(path: Path | None = None) -> list[dict[str, Any]]:
    try:
        raw = json.loads((path or routines_path()).read_text())
    except (OSError, ValueError):
        return []
    raw = raw.get("routines") if isinstance(raw, dict) else raw
    return [r for r in raw or [] if isinstance(r, dict) and r.get("name") and r.get("project") and r.get("title")]


def load_state(path: Path | None = None) -> dict[str, Any]:
    try:
        s = json.loads((path or state_path()).read_text())
    except (OSError, ValueError):
        return {}
    return s if isinstance(s, dict) else {}


def save_state(state: dict[str, Any], path: Path | None = None) -> None:
    p = path or state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    tmp.replace(p)


def period_key(schedule: str, today: dt.date) -> str | None:
    """The date of the most recent scheduled occurrence on or before today, so a missed one is caught up once."""
    kind, _, arg = (schedule or "").strip().lower().partition(":")
    if kind == "daily":
        return today.isoformat()
    if kind == "weekly" and arg[:3] in DAYS:
        back = (today.weekday() - DAYS.index(arg[:3])) % 7
        return (today - dt.timedelta(days=back)).isoformat()
    if kind == "monthly" and arg.isdigit() and 1 <= int(arg) <= 31:
        n = int(arg)
        y, m = today.year, today.month
        for _ in range(2):
            last = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)).day
            d = dt.date(y, m, min(n, last))
            if d <= today:
                return d.isoformat()
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return None


def run_trigger(cmd: str, timeout: int = 60) -> str | None:
    """The command's output (no shell), or None when it failed: a failing command is not a change."""
    try:
        r = subprocess.run(shlex.split(cmd), capture_output=True, text=True, timeout=timeout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def fill(text: str, output: str, today: dt.date) -> str:
    return text.replace("{output}", (output.splitlines() or [""])[0][:80]).replace("{date}", today.isoformat())


def run(routines: list[dict[str, Any]], state: dict[str, Any], call: Callable[..., Any], today: dt.date | None = None,
        trigger: Callable[[str], str | None] = run_trigger, agent: str = "routines", dry: bool = False) -> list[str]:
    """Make the cards that are due. ``call(method, path, body)`` talks to the Hive. Mutates ``state``; returns what happened."""
    today = today or dt.date.today()
    said: list[str] = []
    open_by_routine: dict[str, dict[str, Any]] = {}
    for project in sorted({r["project"] for r in routines}):
        for t in call("GET", f"/api/tasks?limit=2000&project={project}")["results"]:
            name = (t.get("metadata") or {}).get("routine")
            if name and t.get("status") not in CLOSED:
                open_by_routine[f"{project}/{name}"] = t
    for r in routines:
        name, project = r["name"], r["project"]
        mine = state.setdefault(name, {})
        why, output = None, ""
        if r.get("trigger"):
            out = trigger(r["trigger"])
            if out is None:
                said.append(f"{name}: the trigger failed; nothing changed")
            else:
                output = out
                if "output" not in mine:
                    said.append(f"{name}: baseline recorded ({out.splitlines()[0][:60] if out else 'empty'})")
                elif out != mine["output"]:
                    why = "output changed"
                mine["output"] = out
        key = period_key(r.get("schedule", ""), today) if r.get("schedule") else None
        if key and mine.get("key") != key:
            why = why or f"scheduled {key}"
            mine["key"] = key
        if not why:
            continue
        held = open_by_routine.get(f"{project}/{name}")
        if held:
            said.append(f"{name}: due ({why}) but card {held['id'][:8]} is still open")
            continue
        meta = {**(r.get("metadata") or {}), "routine": name, "created_by": agent}
        body = {"title": fill(r["title"], output, today), "project": project, "description": fill(r.get("body", ""), output, today),
                "priority": int(r.get("priority", 260)), "metadata": meta}
        if dry:
            said.append(f"{name}: would make '{body['title']}' ({why})")
            continue
        t = call("POST", "/api/tasks", body)
        open_by_routine[f"{project}/{name}"] = t
        said.append(f"{name}: made {t['id'][:8]} '{body['title']}' ({why})")
    return said
