"""Webhooks out: every change on the board, as a signed POST to a team's own tools (a CI job, a chat bot, a dashboard).

    total-recall webhooks            run the loop (a look every 15 seconds)
    total-recall webhooks --once     deliver what is new and stop
    total-recall webhooks --test     send one test event to every URL

It reads the ledger (``/api/events``) from a cursor with ``HIVE`` and ``HIVE_TOKEN`` (the operator token), and POSTs each event as
JSON to every URL in ``TR_WEBHOOKS`` (comma-separated). Each URL has its own cursor: one that is down is retried with a growing
pause (up to 10 minutes) and catches up in order when it answers, and never holds the others back. Delivery is at least once:
use ``X-TR-Delivery`` to drop a repeat.

Signed with ``TR_WEBHOOK_SECRET``: ``X-TR-Signature: sha256=<hex HMAC-SHA256 of the raw body>``, as GitHub does. Without a secret
the loop refuses to start, unless ``TR_WEBHOOK_UNSIGNED=1``. Filters: ``TR_WEBHOOK_PROJECTS`` (boards) and ``TR_WEBHOOK_KINDS``
(event kinds or prefixes, e.g. ``decided,claimed,trello``). State is kept in ``TR_WEBHOOK_STATE`` (default
~/.local/state/total-recall/webhooks.json); the first run starts at the newest event, so it never floods. Standard library only.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

Get = Callable[[str], Any]
Post = Callable[[str, bytes, dict], int]
MAX_PAUSE = 600


def _list(v: str | None) -> list[str]:
    return [x.strip() for x in (v or "").split(",") if x.strip()]


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify(secret: str, body: bytes, header: str) -> bool:
    """For receivers: is this body signed with this secret? (constant-time)"""
    return hmac.compare_digest(sign(secret, body), header or "")


def hive_get(path: str) -> Any:
    base = os.environ.get("HIVE", "http://127.0.0.1:8000").rstrip("/")
    headers = {"Accept": "application/json"}
    if os.environ.get("HIVE_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['HIVE_TOKEN']}"
    with urllib.request.urlopen(urllib.request.Request(base + path, headers=headers), timeout=30) as r:
        return json.load(r)


def http_post(url: str, data: bytes, headers: dict) -> int:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, method="POST", headers=headers), timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as exc:
        return exc.code


def state_path() -> Path:
    return Path(os.environ.get("TR_WEBHOOK_STATE") or Path.home() / ".local" / "state" / "total-recall" / "webhooks.json").expanduser()


def load_state() -> dict[str, Any]:
    try:
        return json.loads(state_path().read_text())
    except (OSError, ValueError):
        return {}


def save_state(st: dict[str, Any]) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st))
    tmp.replace(p)


class Deliverer:
    def __init__(self, get: Get = hive_get, post: Post = http_post, env: dict | None = None, log: Callable[[str], None] | None = None,
                 now: Callable[[], float] = time.time):
        self.get, self.post, self.now = get, post, now
        self.env = os.environ if env is None else env
        self.log = log or (lambda m: print(m, file=sys.stderr))
        self.urls = _list(self.env.get("TR_WEBHOOKS"))
        self.secret = (self.env.get("TR_WEBHOOK_SECRET") or "").strip()
        self.projects = set(_list(self.env.get("TR_WEBHOOK_PROJECTS")))
        self.kinds = _list(self.env.get("TR_WEBHOOK_KINDS"))
        self._cards: dict[str, dict] = {}

    def _card(self, card_id: str | None) -> dict:
        if not card_id:
            return {}
        if card_id not in self._cards:
            try:
                t = self.get(f"/api/tasks/{urllib.parse.quote(card_id)}")
                self._cards[card_id] = {"title": t.get("title"), "project": (t.get("metadata") or {}).get("project"), "status": t.get("status")}
            except (urllib.error.URLError, OSError, ValueError):
                self._cards[card_id] = {}
        return self._cards[card_id]

    def _wanted(self, ev: dict, card: dict) -> bool:
        if self.kinds and not any(ev["kind"] == k or ev["kind"].startswith(k + ".") for k in self.kinds):
            return False
        return not self.projects or card.get("project") in self.projects

    def payload(self, ev: dict) -> dict:
        card = self._card(ev.get("card"))
        return {"id": ev["id"], "kind": ev["kind"], "at": ev["at"], "actor": ev.get("actor"), "card": ev.get("card"),
                "title": card.get("title"), "project": card.get("project"), "data": ev.get("data") or {}}

    def headers(self, body: bytes, ev_id: Any, kind: str) -> dict:
        h = {"Content-Type": "application/json", "User-Agent": "total-recall-webhooks", "X-TR-Event": kind, "X-TR-Delivery": str(ev_id)}
        if self.secret:
            h["X-TR-Signature"] = sign(self.secret, body)
        return h

    def newest(self) -> int:
        since, last = 0, 0
        while True:
            page = self.get(f"/api/events?since={since}&limit=10000").get("events", [])
            if not page:
                return last
            last = since = page[-1]["id"]
            if len(page) < 10000:
                return last

    def look(self, st: dict[str, Any]) -> dict[str, int]:
        """Deliver what is new to each URL from its own cursor. Returns {url: delivered}."""
        cur = st.setdefault("cursors", {})
        self._cards.clear()                                             # titles change: read them fresh each look
        if not self.urls:
            return {}
        missing = [u for u in self.urls if u not in cur]
        if missing:
            start = self.newest()                                       # a new URL starts now: no flood of the past
            for u in missing:
                cur[u] = {"since": start, "fails": 0, "next": 0}
        out: dict[str, int] = {}
        for u in self.urls:
            c = cur[u]
            if self.now() < c.get("next", 0):
                continue
            sent = 0
            events = self.get(f"/api/events?since={c['since']}&limit=500").get("events", [])
            for ev in events:
                card = self._card(ev.get("card"))
                if not self._wanted(ev, card):
                    c["since"] = ev["id"]
                    continue
                body = json.dumps(self.payload(ev), separators=(",", ":")).encode()
                try:
                    status = self.post(u, body, self.headers(body, ev["id"], ev["kind"]))
                except (urllib.error.URLError, OSError, ValueError) as exc:
                    status = 0
                    self.log(f"webhooks: {u} did not answer: {exc}")
                if 200 <= status < 300:
                    c["since"], c["fails"], c["next"] = ev["id"], 0, 0
                    sent += 1
                else:
                    c["fails"] = c.get("fails", 0) + 1
                    c["next"] = self.now() + min(MAX_PAUSE, 15 * 2 ** min(c["fails"], 6))
                    self.log(f"webhooks: {u} answered {status or 'nothing'} for event {ev['id']}; trying again in {int(c['next'] - self.now())} s")
                    break
            out[u] = sent
        return out


def main(args: Any) -> int:
    from . import squad
    squad.apply_env(getattr(args, "squad", None))
    d = Deliverer()
    if not d.urls:
        print("webhooks: no URL is set. Set TR_WEBHOOKS=https://... (see https://doochman.github.io/total-recall/docs/webhooks.html).", file=sys.stderr)
        return 2
    if not d.secret and os.environ.get("TR_WEBHOOK_UNSIGNED", "").strip() not in ("1", "true", "yes"):
        print("webhooks: set TR_WEBHOOK_SECRET, so receivers can tell these posts are yours (or TR_WEBHOOK_UNSIGNED=1).", file=sys.stderr)
        return 2
    if args.test:
        body = json.dumps({"id": 0, "kind": "test", "at": time.time(), "actor": "total-recall", "card": None, "title": None,
                           "project": None, "data": {"text": "If you can read this, webhooks reach this URL."}}).encode()
        bad = [u for u in d.urls if not 200 <= d.post(u, body, d.headers(body, "test", "test")) < 300]
        print("sent to every URL" if not bad else f"not taken by: {', '.join(bad)}")
        return 1 if bad else 0
    st = load_state()
    while True:
        try:
            for u, n in d.look(st).items():
                if n:
                    print(f"webhooks: {n} event{'s' if n != 1 else ''} to {u}", flush=True)
        except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
            print(f"webhooks: the Hive did not answer: {exc}", file=sys.stderr)
        save_state(st)
        if args.once:
            return 0
        time.sleep(max(5, int(os.environ.get("TR_WEBHOOK_EVERY", "15"))))
