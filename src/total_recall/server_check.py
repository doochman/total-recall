"""The host's doctor: is this squad server set up safely, and is it healthy? Each line green or red, with the fix for each red one.

    total-recall server-check                 HIVE, HIVE_TOKEN (the operator token) and TR_BOARD_URL from the environment
    total-recall server-check --board URL     the board's address, if it is not in TR_BOARD_URL

Run it on the server (it then also checks the backups in TR_BACKUP_DIR) or from anywhere that reaches the Hive and the board.
It changes nothing. Exit 1 when anything is red. Standard library only.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

Row = tuple[str, bool | None, str]          # (what, ok: True / False / None for "not checked here", the detail or the fix)
Fetch = Callable[[str, dict], tuple[int, Any]]


def http(url: str, headers: dict) -> tuple[int, Any]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json", **headers}), timeout=15) as r:
            body = r.read()
            try:
                return r.status, json.loads(body)
            except ValueError:
                return r.status, None
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except (urllib.error.URLError, OSError):
        return 0, None


def _gb(n: float) -> str:
    return f"{n / (1 << 30):.1f} GB"


def check(hive: str, token: str, board: str = "", backup_dir: str = "", copy_to: str = "", fetch: Fetch = http,
          now: float | None = None) -> list[Row]:
    now = time.time() if now is None else now
    hive = hive.rstrip("/")
    rows: list[Row] = []
    code, _ = fetch(hive + "/health", {})
    rows.append(("The Hive answers", code == 200, hive if code == 200 else f"no answer from {hive}/health: is the hive container up?"))
    if code != 200:
        return rows
    code, _ = fetch(hive + "/api/tasks?project=x&limit=1", {})
    rows.append(("The Hive refuses a caller without a token", code in (401, 403),
                 "yes" if code in (401, 403) else "it answered without a token: set HIVE_SECRET and restart it"))
    auth = {"Authorization": f"Bearer {token}"} if token else {}
    code, s = fetch(hive + "/api/server", auth)
    if code != 200 or not isinstance(s, dict):
        rows.append(("The operator token works", False, f"/api/server answered {code}: set HIVE_TOKEN to the server's HIVE_SECRET"))
        return rows
    rows.append(("The operator token works", True, f"Total Recall {s.get('version')}"))
    rows.append(("Server mode is on", bool(s.get("server_mode")),
                 "a caller with no identity is nobody" if s.get("server_mode") else "set TR_SERVER_MODE=1 for the hive and the board"))
    if s["people"]:
        rows.append(("Someone is an admin on the People page", s["admins"] > 0 or None,
                     f"{s['admins']} admin{'s' if s['admins'] != 1 else ''} of {s['people']} people" if s["admins"]
                     else "no admin on the People page: TR_BOARD_OWNERS must name you, or one person loses the board"))
        rows.append(("Personal links expire", s["links_never_expire"] == 0,
                     "every link has an end date" if not s["links_never_expire"] else
                     f"{s['links_never_expire']} link(s) never expire: set TR_LINK_DAYS (e.g. 90) and make each a new link"))
        soon = s["links_expire_within_7_days"] + s["links_expired"]
        rows.append(("No link about to stop", soon == 0 or None,
                     "none in the next 7 days" if not soon else
                     f"{s['links_expired']} expired, {s['links_expire_within_7_days']} within 7 days: make them new links (Team & access)"))
    else:
        rows.append(("People are invited", None, "nobody on the People page yet: add the squad in Team & access"))
    disk = s.get("disk") or {}
    if disk.get("total"):
        free = disk["free"] / disk["total"]
        rows.append(("The data disk has room", free >= 0.1, f"{_gb(disk['free'])} free of {_gb(disk['total'])} ({free:.0%}), "
                     f"store {_gb(s.get('db_bytes', 0))}" + ("" if free >= 0.1 else ": grow the disk before writes fail")))
    if board:
        board = board.rstrip("/")
        code, _ = fetch(board + "/health", {})
        rows.append(("The board answers", code == 200, board if code == 200 else f"no answer from {board}/health"))
        if code == 200:
            code, me = fetch(board + "/whoami", {"X-Forwarded-For": "203.0.113.9"})
            known = isinstance(me, dict) and bool(me.get("login") or (me.get("name") and me.get("role")))
            if code == 200 and known and me.get("login"):
                # Through tailscale serve (or a sign-in proxy) this machine is someone: the check cannot act as a stranger here.
                rows.append(("The board shows nothing to a stranger", None,
                             f"not checked from here: this machine reaches the board as {me.get('login')}; run it from outside your network"))
            else:
                rows.append(("The board shows nothing to a stranger", code in (401, 403),
                             "a caller with no link is refused" if code in (401, 403) else
                             "a stranger reached /whoami: set TR_SERVER_MODE=1 on the board"))
    else:
        rows.append(("The board", None, "not checked: give --board or TR_BOARD_URL"))
    rows += _backups(backup_dir, copy_to, now)
    return rows


def _backups(backup_dir: str, copy_to: str, now: float) -> list[Row]:
    d = Path(backup_dir).expanduser() if backup_dir else None
    if not d or not d.is_dir():
        return [("Backups", None, "not checked here: run this on the server, with TR_BACKUP_DIR set")]
    runs = sorted(p for p in d.glob("hive-*") if (p / "manifest.json").exists())
    if not runs:
        return [("A recent backup", False, f"no backup in {d}: run scripts/tr-backup (in a clone of total-recall), and check its nightly timer")]
    m = json.loads((runs[-1] / "manifest.json").read_text())
    hours = (now - m.get("taken_at", 0)) / 3600
    rows: list[Row] = [("A recent backup", hours <= 26, f"{runs[-1].name}, {hours:.0f} h old, {m.get('tasks', '?')} cards" +
                        ("" if hours <= 26 else ": is the nightly cron running? tail /var/log/total-recall-backup.log"))]
    if copy_to:
        copied = (runs[-1] / "copied.json").exists()
        rows.append(("The newest backup is off this machine", copied, f"in {copy_to}" if copied else "not copied: run scripts/tr-backup copy (in a clone of total-recall)"))
    else:
        rows.append(("A copy off this machine", None, "none set: deploy/gcp/deploy.sh bucket, or TR_BACKUP_COPY_TO"))
    return rows


def main(args: Any) -> int:
    rows = check(os.environ.get("HIVE", "http://127.0.0.1:8000"), os.environ.get("HIVE_TOKEN", ""),
                 args.board or os.environ.get("TR_BOARD_URL", ""), os.environ.get("TR_BACKUP_DIR", ""),
                 os.environ.get("TR_BACKUP_COPY_TO", ""))
    for name, ok, note in rows:
        mark = "ok  " if ok else ("--  " if ok is None else "RED ")
        print(f"  {mark}{name}: {note}")
    red = [r for r in rows if r[1] is False]
    print(f"\n{'All green.' if not red else f'{len(red)} red.'} ({sum(1 for r in rows if r[1] is None)} not checked here)")
    return 1 if red else 0
