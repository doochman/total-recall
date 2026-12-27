#!/usr/bin/env python3
"""dispatch: hand a card to a cloud coding agent through a GitHub issue, so its pull request comes back to the card.

    python tools/dispatch.py <card> --repo owner/name              show the issue it would open (nothing is sent)
    python tools/dispatch.py <card> --repo owner/name --yes        open the issue, assign it to Copilot, record it on the card

The card is the only brief: its What, Do, Accept line, files and check are rendered into the issue, with the line
``card <id8>`` that tools/pr_sync.py uses to link the agent's pull request back to the card. The agent's autonomy ends at a
draft pull request: the issue says not to merge, and branch protection on main must hold. Nothing here merges anything.

Opening issues is outward-facing and spends the GitHub account's Copilot plan, so it needs --yes, and it runs as a person
(their `gh` sign-in): GitHub App tokens cannot start Copilot tasks. Decisions, person steps, closed cards and cards without an
Accept line are refused. Settings: HIVE (default http://127.0.0.1:8000), GH (the gh binary), TR_COPILOT_ASSIGNEE (default @copilot).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

ACCEPT = re.compile(r"\*\*accept\.?\*\*", re.I)


class Hive:
    def __init__(self, url: str | None = None):
        self.url = (url or os.environ.get("HIVE", "http://127.0.0.1:8000")).rstrip("/")

    def call(self, method: str, path: str, body=None):
        req = urllib.request.Request(self.url + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "X-TR-Agent": "dispatch",
                                              **({"Authorization": "Bearer " + os.environ["HIVE_TOKEN"]} if os.environ.get("HIVE_TOKEN") else {})})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)


def refusal(card: dict) -> str | None:
    meta = card.get("metadata") or {}
    if meta.get("kind") in ("decide", "you", "map", "prompt") or (card.get("title") or "").upper().startswith("YOU "):
        return "a decision, a person step or a note is never handed to an agent"
    if card.get("status") in ("done", "rejected"):
        return f"the card is {card['status']}"
    if not ACCEPT.search(card.get("description") or ""):
        return "the card has no Accept line: an agent would not know when it is done"
    if meta.get("worker") and meta.get("issue"):
        return f"the card was already handed to {meta['worker']}: {meta['issue']}"
    return None


def issue_body(card: dict, to: str = "copilot") -> str:
    meta = card.get("metadata") or {}
    short = card["id"][:8]
    files = meta.get("files") or []
    check = meta.get("accept_cmd")
    parts = [
        f"This issue is card {short} of the Total Recall backlog (project {meta.get('project') or '-'}). The card below is the whole brief.",
        "",
        card.get("description", "").strip(),
        "",
    ]
    if files:
        parts += ["**Files.** " + ", ".join(f"`{f}`" for f in files), ""]
    if check:
        parts += [f"**Check.** `{check}` must pass, and the repository's CI must be green.", ""]
    parts += [
        "**Rules for the agent.**",
        f"- Put the line `card {short}` in the pull request's description, so the board links it back.",
        "- Open the pull request as a draft. Do not merge it. Do not change files outside the ones named without saying so in the description.",
        "- No secrets, no deploys. When something is unclear, ask in the pull request instead of guessing.",
        "",
        f"card {short}",
    ]
    if to == "claude":   # claude-code-action starts on an issue that mentions it; it pushes a claude/ branch and links the PR
        parts += ["", f"@claude please work this card to its Accept line, push your branch, and link the pull request with `card {short}` and `Fixes #<this issue>` in its description."]
    return "\n".join(parts)


def dispatch(hive, card_id: str, repo: str, yes: bool = False, gh: str | None = None, assignee: str | None = None, log=print,
             to: str = "copilot") -> dict:
    card = hive.call("GET", f"/api/tasks/{card_id}")
    why = refusal(card)
    if why:
        raise SystemExit(f"Not dispatched: {why}.")
    title = f"{card['title']} (card {card['id'][:8]})"
    if to not in ("copilot", "claude"):
        raise SystemExit("--to is copilot or claude")
    body = issue_body(card, to)
    who = (assignee or os.environ.get("TR_COPILOT_ASSIGNEE", "@copilot")) if to == "copilot" else "@claude (mentioned in the issue)"
    cmd = [gh or os.environ.get("GH", "gh"), "issue", "create", "-R", repo, "--title", title, "--body", body] + (["--assignee", who] if to == "copilot" else [])
    if not yes:
        log(f"Would open in {repo}, assigned to {who}:\n\n# {title}\n\n{body}\n\n(nothing was sent: add --yes)")
        return {"sent": False, "title": title, "body": body}
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise SystemExit(f"gh issue create failed: {out.stderr.strip()[:300]}")
    url = (out.stdout.strip().splitlines() or [""])[-1]
    now = time.time()
    hive.call("PATCH", f"/api/tasks/{card['id']}", {"status": "in-progress", "metadata": {
        "worker": to, "issue": url, "dispatched_at": now, "claimed_by": to, "claimed_at": now}})
    hive.call("POST", f"/api/tasks/{card['id']}/comments", {"author": "dispatch", "kind": "event",
                                                              "body": f"Handed to **{'Copilot' if to == 'copilot' else 'Claude (GitHub Action)'}** through [{url}]({url}). Its pull request links back here (card {card['id'][:8]})."})
    log(f"opened {url}")
    return {"sent": True, "url": url, "title": title, "body": body}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("card")
    ap.add_argument("--repo", required=True, help="owner/name of the repository the agent works in")
    ap.add_argument("--to", choices=("copilot", "claude"), default="copilot", help="the cloud agent: Copilot (assigned) or claude-code-action (@claude)")
    ap.add_argument("--yes", action="store_true", help="really open the issue (outward-facing; spends the agent's plan)")
    a = ap.parse_args(argv)
    dispatch(Hive(), a.card, a.repo, a.yes, to=a.to)
    return 0


if __name__ == "__main__":
    sys.exit(main())
