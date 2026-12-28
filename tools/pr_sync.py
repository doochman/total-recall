#!/usr/bin/env python3
"""pr_sync: keep the pull requests on Total Recall cards current, from GitHub, so the inbox and the merge queue are never hand-kept.

    python tools/pr_sync.py                 one pass: link new PRs to cards, refresh linked ones, write what changed
    python tools/pr_sync.py --dry-run       say what it would write, write nothing
    python tools/pr_sync.py --every 300     keep going, a pass every five minutes (for a user service)

Standard library and the `gh` command only (it uses your GitHub sign-in; nothing else is stored). A PR is linked to a card when its
branch is ``tr/<first 8 characters of the card id>`` or its title or body says ``card <8 characters>``. A change of state becomes
one event on the card's timeline; a card in needs-review whose pull requests are all merged is closed, with an event saying so.
A card that waits for a pull request (``waits_for_pr``) stops waiting, with a note, when that one is merged or closed. Each merge or
close is also a line on the ledger (pr.merged, pr.closed), which is what ``tr-board news`` tells. Every open pull request, with a card or
without, goes to the merge queue (POST /api/prs), which the board and ``tr-board queue`` show.

Settings: HIVE (default http://127.0.0.1:8000), HIVE_TOKEN, TR_PR_REPOS (comma list; default below), GH (the gh binary).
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

# owner/name of each GitHub repository to read, comma-separated (in ~/.config/total-recall/loopd.env for the service)
REPOS = os.environ.get("TR_PR_REPOS", "")
FIELDS = "number,title,url,state,isDraft,mergeable,reviewDecision,statusCheckRollup,baseRefName,headRefName,mergedAt,body"
CARD_IN_BRANCH = re.compile(r"(?:^|/)tr/([0-9a-f]{8})")
CARD_IN_TEXT = re.compile(r"\bcard[ :#=]+([0-9a-f]{8})\b", re.I)
CLOSES_ISSUE = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)\b", re.I)
WORDS = {"red": "checks failed", "conflict": "has a merge conflict", "review": "waits for a review", "green": "is green: ready to merge",
         "open": "is open, checks running", "draft": "is a draft", "merged": "was merged", "closed": "was closed without merging"}


def classify(pr: dict) -> str:
    """One word for a pull request, from gh's JSON."""
    st = str(pr.get("state") or "").upper()
    if st == "MERGED" or pr.get("mergedAt"):
        return "merged"
    if st == "CLOSED":
        return "closed"
    if pr.get("isDraft"):
        return "draft"
    if str(pr.get("mergeable") or "").upper() == "CONFLICTING":
        return "conflict"
    checks = pr.get("statusCheckRollup") or []
    outcome = [str(c.get("conclusion") or c.get("state") or "").upper() for c in checks if isinstance(c, dict)]
    names = [str(c.get("name") or c.get("context") or "") for c in checks if isinstance(c, dict)]
    # A failing check that only asks for a contributor signature is not the code's fault.
    failing = [n for n, o in zip(names, outcome) if o in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED") and "cla" not in n.lower()]
    if failing:
        return "red"
    if any(o in ("PENDING", "QUEUED", "IN_PROGRESS", "EXPECTED", "") for o in outcome):
        return "open"
    if str(pr.get("reviewDecision") or "").upper() in ("REVIEW_REQUIRED", "CHANGES_REQUESTED"):
        return "review"
    return "green"


def summary(pr: dict, repo: str) -> dict:
    return {"repo": repo, "number": int(pr["number"]), "url": pr.get("url") or f"https://github.com/{repo}/pull/{pr['number']}",
            "title": (pr.get("title") or "")[:160], "state": classify(pr), "base": pr.get("baseRefName"), "head": pr.get("headRefName"),
            "merged_at": pr.get("mergedAt"), "checked_at": round(time.time())}


class GH:
    def __init__(self, binary: str | None = None):
        self.bin = binary or os.environ.get("GH", "gh")

    def _run(self, *args) -> object:
        out = subprocess.run([self.bin, *args], capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            raise RuntimeError(f"gh {' '.join(args[:3])}: {out.stderr.strip()[:200]}")
        return json.loads(out.stdout or "null")

    def open_prs(self, repo: str) -> list[dict]:
        return self._run("pr", "list", "-R", repo, "--state", "open", "--limit", "100", "--json", FIELDS) or []

    def pr(self, repo: str, number: int) -> dict:
        return self._run("pr", "view", str(number), "-R", repo, "--json", FIELDS) or {}


class Hive:
    def __init__(self, url: str | None = None, token: str | None = None):
        self.url = (url or os.environ.get("HIVE", "http://127.0.0.1:8000")).rstrip("/")
        self.token = token if token is not None else os.environ.get("HIVE_TOKEN", "")

    def call(self, method: str, path: str, body=None):
        req = urllib.request.Request(self.url + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "X-TR-Agent": "pr-sync", **({"Authorization": f"Bearer {self.token}"} if self.token else {})})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)

    def cards(self) -> list[dict]:
        return self.call("GET", "/api/tasks?limit=10000")["results"]


def _waits(card: dict) -> list[dict]:
    return [p for p in (card.get("metadata") or {}).get("waits_for_pr") or [] if isinstance(p, dict) and p.get("repo") and str(p.get("number") or "").isdigit()]


def _tell(hive, card: str, pr: dict, log) -> None:
    """The merge or close on the ledger. A Hive that will not take it must not stop the pass."""
    try:
        hive.call("POST", "/api/events", {"kind": f"pr.{pr['state']}", "card": card, "actor": "pr-sync",
                                          "data": {k: pr.get(k) for k in ("repo", "number", "title", "url")}})
    except Exception as exc:
        log(f"no ledger line for {pr['repo']}#{pr['number']}: {exc}")


def clear_waits(hive, gh, cards: list[dict], fresh: dict, dry_run: bool, log) -> list[str]:
    """The cards that wait for a pull request: each request is asked for once, however many cards wait for it."""
    waiting: dict[tuple, list[str]] = {}
    name: dict[tuple, str] = {}
    for c in cards:
        if c.get("status") not in ("done", "rejected"):
            for p in _waits(c):
                k = (p["repo"].lower(), int(p["number"]))
                name.setdefault(k, p["repo"])
                waiting.setdefault(k, []).append(c["id"])
    still_open = {(repo.lower(), n) for repo, n in fresh}
    wrote = []
    for k, ids in waiting.items():
        if k in still_open:
            continue
        repo, number = name[k], k[1]
        try:
            now = summary(gh.pr(repo, number), repo)
        except Exception as exc:
            log(f"skip {repo}#{number}, which {len(ids)} card(s) wait for: {exc}")
            continue
        if now["state"] not in ("merged", "closed"):
            continue
        for cid in ids:
            try:
                card = hive.call("GET", f"/api/tasks/{cid}")              # as it is now: someone may have changed it during this pass
                was = _waits(card)
                left = [p for p in was if (p["repo"].lower(), int(p["number"])) != k]
                if len(left) == len(was) or card.get("status") in ("done", "rejected"):
                    continue
                rest = f" It still waits for {', '.join(p['repo'] + '#' + str(p['number']) for p in left)}." if left else ""
                link = f"[{repo}#{number}]({now['url']})"
                note = (f"The pull request this card waited for was merged: {link}." if now["state"] == "merged" else
                        f"The pull request this card waited for was closed **without merging**: {link}. What this card needs did not land: "
                        "check that it still makes sense, or name the pull request that replaces it, before anyone starts.") + rest
                line = f"{cid[:8]} {card.get('title', '')[:60]}: {note}"
                if not dry_run:
                    hive.call("PATCH", f"/api/tasks/{cid}", {"metadata": {"waits_for_pr": left or None}})
                    hive.call("POST", f"/api/tasks/{cid}/comments", {"author": "pr-sync", "kind": "note", "body": note})
                    _tell(hive, cid, now, log)
                wrote.append(line)
                log(("would write " if dry_run else "") + line)
            except Exception as exc:                                       # one card must not stop the others
                log(f"skip {cid[:8]}: {exc}")
    return wrote


def sync(hive, gh, repos: list[str], dry_run: bool = False, log=print) -> list[str]:
    """One pass. Returns the lines it wrote (or would write)."""
    cards = hive.cards()
    by_prefix: dict[str, list[dict]] = {}
    for c in cards:
        by_prefix.setdefault(c["id"][:8], []).append(c)
    links: dict[str, dict[tuple, dict]] = {}   # card id -> (repo, number) -> link as stored
    by_issue: dict[tuple[str, int], str] = {}   # (repo, issue number) -> card, for cards handed over as an issue (tools/dispatch.py)
    for c in cards:
        m = re.search(r"github\.com/([\w.-]+/[\w.-]+)/issues/(\d+)", str((c.get("metadata") or {}).get("issue") or ""))
        if m:
            by_issue[(m.group(1).lower(), int(m.group(2)))] = c["id"]
    for c in cards:
        for p in (c.get("metadata") or {}).get("prs") or []:
            if isinstance(p, dict) and p.get("repo") and p.get("number"):
                links.setdefault(c["id"], {})[(p["repo"], int(p["number"]))] = p
    fresh: dict[tuple, dict] = {}
    read: list[str] = []
    for repo in repos:
        try:
            prs = gh.open_prs(repo)
        except Exception as exc:  # one repository out of reach must not stop the others
            log(f"skip {repo}: {exc}")
            continue
        read.append(repo)
        for pr in prs:
            fresh[(repo, int(pr["number"]))] = pr
            hits = set(CARD_IN_BRANCH.findall(pr.get("headRefName") or "")) | set(CARD_IN_TEXT.findall((pr.get("title") or "") + "\n" + (pr.get("body") or "")))
            for h in hits:
                if len(by_prefix.get(h, [])) == 1:
                    links.setdefault(by_prefix[h][0]["id"], {}).setdefault((repo, int(pr["number"])), {"repo": repo, "number": int(pr["number"])})
            for n in CLOSES_ISSUE.findall((pr.get("title") or "") + "\n" + (pr.get("body") or "")):
                cid = by_issue.get((repo.lower(), int(n)))
                if cid:
                    links.setdefault(cid, {}).setdefault((repo, int(pr["number"])), {"repo": repo, "number": int(pr["number"])})
    if not dry_run and read:
        try:                                                      # the whole queue, also the pull requests no card names
            hive.call("POST", "/api/prs", {"repos": read, "prs": [summary(pr, repo) for (repo, _n), pr in fresh.items()]})
        except Exception as exc:                                  # an older Hive has no such route: the cards are still kept
            log(f"the merge queue was not saved: {exc}")
    wrote: list[str] = []
    card_by_id = {c["id"]: c for c in cards}
    for cid, mine in links.items():
        card = card_by_id.get(cid)
        if card is None or card.get("status") == "rejected":
            continue
        new_prs, events, landed = [], [], []
        for key, old in mine.items():
            if old.get("state") in ("merged", "closed") and key not in fresh:
                new_prs.append(old)
                continue
            pr = fresh.get(key)
            if pr is None:
                try:
                    pr = gh.pr(*key)
                except Exception as exc:
                    log(f"skip {key[0]}#{key[1]}: {exc}")
                    new_prs.append(old)
                    continue
            now = summary(pr, key[0])
            if now["state"] != old.get("state"):
                events.append(f"Pull request [{key[0]}#{key[1]}]({now['url']}) {WORDS.get(now['state'], now['state'])}.")
                if now["state"] in ("merged", "closed"):
                    landed.append(now)
            new_prs.append({**old, **now})
        if not events:
            continue
        from_states = [p.get("state") for p in new_prs]
        open_states = [s for s in from_states if s not in ("merged", "closed")]
        order = ("red", "conflict", "review", "green", "open", "draft", "merged", "closed")
        pr_state = min(open_states or from_states, key=lambda s: order.index(s) if s in order else 99)
        body: dict = {"metadata": {"prs": new_prs, "pr_state": pr_state}}
        close = card.get("status") == "needs-review" and new_prs and all(p.get("state") == "merged" for p in new_prs)
        if close:
            body["status"] = "done"
        line = f"{cid[:8]} {card.get('title', '')[:60]}: " + " ".join(events) + (" Closed: every pull request is merged." if close else "")
        wrote.append(line)
        log(("would write " if dry_run else "") + line)
        if dry_run:
            continue
        hive.call("PATCH", f"/api/tasks/{cid}", body)
        hive.call("POST", f"/api/tasks/{cid}/comments", {"author": "pr-sync", "kind": "event", "body": " ".join(events)
                                                         + (" Every pull request is merged: card closed." if close else "")})
        for pr in landed:
            _tell(hive, cid, pr, log)
    return wrote + clear_waits(hive, gh, cards, fresh, dry_run, log)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Keep the pull requests on Total Recall cards current, from GitHub.")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--every", type=int, default=0, help="seconds between passes; 0 = one pass")
    a = ap.parse_args(argv)
    repos = [r.strip() for r in REPOS.split(",") if r.strip()]
    if not repos:
        print("pr_sync: no repositories to read. Set TR_PR_REPOS=owner/name,... (in ~/.config/total-recall/loopd.env for the service).", file=sys.stderr)
        return 2
    hive, gh = Hive(), GH()
    while True:
        try:
            n = len(sync(hive, gh, repos, a.dry_run))
            print(f"{time.strftime('%H:%M:%S')} pass done: {n} card(s) changed", flush=True)
        except Exception as exc:
            print(f"pass failed: {exc}", file=sys.stderr, flush=True)
            if not a.every:
                return 1
        if not a.every:
            return 0
        time.sleep(max(60, a.every))


if __name__ == "__main__":
    sys.exit(main())
