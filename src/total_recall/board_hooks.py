"""Webhooks a team sets up on its own board (Settings › Webhooks), not in the server's environment.

A board's creator, an admin, or a lead of a team that owns the board adds a URL and the event kinds it wants. The Hive makes a
secret for that hook and shows it once. From then on every change to a card on that board (and only that board) is POSTed to
the URL as JSON, signed with that hook's own secret, exactly like the server-wide webhooks (docs/WEBHOOKS.md):

    X-TR-Signature: sha256=<hex HMAC-SHA256 of the raw body>    X-TR-Event: <kind>    X-TR-Delivery: <event id>

The Hive delivers them itself (``run_forever``, started with the Hive), so nobody has to ask whoever runs the server. Each hook
keeps its own cursor and the last 20 deliveries, which its managers see on the board. A hook that fails waits longer each time
(up to 10 minutes) and catches up in order. It can be paused, changed or removed.

Where a hook may point: a public http(s) address. A loopback, private, link-local or reserved address is refused when the hook is
added and again before every delivery (the name is looked up each time), and redirects are not followed, so a board manager cannot
make the server call inside its own network. The host opens that up with ``TR_WEBHOOK_ALLOW_PRIVATE=1`` (a desk, a tailnet).

Storage: ``hooks:<board>`` holds the hooks of a board (with their secrets: a backup carries them), ``hookstate:<id>`` the cursor and
the deliveries. Only the loop writes the state, so adding a hook and delivering never overwrite each other.
"""
from __future__ import annotations

import ipaddress
import json
import os
import secrets
import socket
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Mapping

from . import board_settings, boards, people
from .webhooks import MAX_PAUSE, sign

MAX_HOOKS = 10
KEEP_DELIVERIES = 20
MAX_URL = 500
Post = Callable[[str, bytes, dict], int]


class Refused(Exception):
    """This person may not manage this board's webhooks (403)."""


def _hooks_key(board: str) -> str:
    return f"hooks:{board}"


def _state_key(hook_id: str) -> str:
    return f"hookstate:{hook_id}"


def _who(person: Mapping[str, Any] | None) -> dict[str, Any]:
    return dict(person) if person else {"role": people.ADMIN, "projects": None, "login": "", "name": "the host"}


def _allow_private() -> bool:
    return os.environ.get("TR_WEBHOOK_ALLOW_PRIVATE", "").strip().lower() in ("1", "true", "yes")


# ── Where a hook may point ──────────────────────────────────────────────────────────────────────────────────────────

def _bad_address(host: str) -> str | None:
    """None when every address this name resolves to is public; else a sentence."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError):
        return f"{host} does not resolve to an address."
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified \
                or not ip.is_global:
            return (f"{host} is an address inside a private network ({ip}). A board's webhook goes to a public address; the "
                    "host can allow private ones with TR_WEBHOOK_ALLOW_PRIVATE=1.")
    return None


def check_url(url: Any, resolve: bool = True) -> str:
    """The URL, cleaned; ValueError with a sentence when it may not be used."""
    url = str(url or "").strip()
    if not url or len(url) > MAX_URL:
        raise ValueError(f"A webhook needs a URL of at most {MAX_URL} characters.")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("A webhook URL starts with https:// (or http://) and names a host.")
    if parts.username or parts.password:
        raise ValueError("Put no name or password in a webhook URL: the receiver checks X-TR-Signature instead.")
    if resolve and not _allow_private():
        problem = _bad_address(parts.hostname)
        if problem:
            raise ValueError(problem)
    return url


def _kinds(value: Any) -> list[str]:
    if value in (None, "", []):
        return []
    if isinstance(value, str):
        value = [v for v in value.replace(",", " ").split() if v]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("kinds is a list of event kinds or prefixes, e.g. [\"decided\", \"status\", \"comment\"].")
    out = list(dict.fromkeys(v.strip().lower() for v in value if v.strip()))
    if len(out) > 30 or any(len(v) > 61 or not all(c.isalnum() or c in "._-" for c in v) for v in out):
        raise ValueError("An event kind is lower case letters, digits, '.', '_' or '-'.")
    return out


# ── Who manages them ────────────────────────────────────────────────────────────────────────────────────────────────

def may_manage(db_path: str, person: Mapping[str, Any] | None, board: str) -> bool:
    """The board's creator, an admin, or a lead of a team that owns the board."""
    from . import teams
    who = _who(person)
    entry = next((b for b in boards.list_boards(db_path, who, archived=True) if b["name"] == board), None)
    if entry is None:
        return False
    if boards.may_change(who, entry):
        return True
    for name in teams.teams_of_board(db_path).get(board, []):
        team = teams.get(db_path, name)
        if team and teams.is_lead(team, who):
            return True
    return False


def _guard(db_path: str, person: Mapping[str, Any] | None, board: str) -> None:
    who = _who(person)
    if not any(b["name"] == board for b in boards.list_boards(db_path, who, archived=True)):
        raise KeyError(board)
    if not may_manage(db_path, who, board):
        raise Refused("Only the board's creator, an admin or a lead of its team sets up its webhooks.")


def _raw(db_path: str, board: str) -> list[dict[str, Any]]:
    hooks = board_settings.get(db_path, _hooks_key(board), [])
    return [h for h in hooks if isinstance(h, dict)] if isinstance(hooks, list) else []


def _state(db_path: str, hook_id: str) -> dict[str, Any]:
    st = board_settings.get(db_path, _state_key(hook_id), {})
    return st if isinstance(st, dict) else {}


def _public(db_path: str, hook: Mapping[str, Any]) -> dict[str, Any]:
    st = _state(db_path, hook["id"])
    deliveries = st.get("deliveries") or []
    return {"id": hook["id"], "url": hook["url"], "kinds": hook.get("kinds") or [], "paused": bool(hook.get("paused")),
            "created_by": hook.get("created_by"), "created_at": hook.get("created_at"),
            "secret_hint": "…" + str(hook.get("secret", ""))[-4:], "failing": int(st.get("fails") or 0),
            "retry_at": st.get("next") or None, "deliveries": deliveries[-KEEP_DELIVERIES:][::-1]}


def _newest_event(db_path: str) -> int:
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        from . import task_events
        task_events.ensure(conn)
        row = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()
    finally:
        conn.close()
    return int(row[0] or 0)


def list_hooks(db_path: str, person: Mapping[str, Any] | None, board: str) -> list[dict[str, Any]]:
    _guard(db_path, person, board)
    return [_public(db_path, h) for h in _raw(db_path, board)]


def add(db_path: str, person: Mapping[str, Any] | None, board: str, url: Any, kinds: Any = None) -> dict[str, Any]:
    """A new hook. Its secret is in the answer, and never again."""
    who = _who(person)
    _guard(db_path, who, board)
    url, kinds = check_url(url), _kinds(kinds)
    hooks = _raw(db_path, board)
    if len(hooks) >= MAX_HOOKS:
        raise ValueError(f"A board has at most {MAX_HOOKS} webhooks.")
    if any(h["url"] == url for h in hooks):
        raise ValueError("This board already sends to that URL: change that hook instead.")
    hook = {"id": secrets.token_hex(6), "url": url, "kinds": kinds, "paused": False, "secret": "whsec_" + secrets.token_urlsafe(24),
            "created_by": who.get("login") or "host", "created_at": time.time()}
    board_settings.put(db_path, _state_key(hook["id"]), {"since": _newest_event(db_path), "fails": 0, "next": 0, "deliveries": []},
                       hook["created_by"])     # it starts now: no flood of the past
    board_settings.put(db_path, _hooks_key(board), [*hooks, hook], hook["created_by"])
    return {**_public(db_path, hook), "secret": hook["secret"]}


def change(db_path: str, person: Mapping[str, Any] | None, board: str, hook_id: str, paused: Any = None, kinds: Any = None,
           url: Any = None) -> dict[str, Any]:
    who = _who(person)
    _guard(db_path, who, board)
    hooks = _raw(db_path, board)
    hook = next((h for h in hooks if h["id"] == hook_id), None)
    if hook is None:
        raise KeyError(hook_id)
    if paused is not None:
        hook["paused"] = bool(paused)
    if kinds is not None:
        hook["kinds"] = _kinds(kinds)
    if url is not None:
        hook["url"] = check_url(url)
    board_settings.put(db_path, _hooks_key(board), hooks, who.get("login") or "host")
    return _public(db_path, hook)


def remove(db_path: str, person: Mapping[str, Any] | None, board: str, hook_id: str) -> bool:
    who = _who(person)
    _guard(db_path, who, board)
    hooks = _raw(db_path, board)
    left = [h for h in hooks if h["id"] != hook_id]
    if len(left) == len(hooks):
        raise KeyError(hook_id)
    board_settings.put(db_path, _hooks_key(board), left, who.get("login") or "host")
    conn = board_settings._db(db_path)
    try:
        conn.execute("DELETE FROM board_settings WHERE key = ?", (_state_key(hook_id),))
        conn.commit()
    finally:
        conn.close()
    return True


# ── Delivery ────────────────────────────────────────────────────────────────────────────────────────────────────────

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):     # a 3xx is an answer, never a second request somewhere else
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def http_post(url: str, data: bytes, headers: dict) -> int:
    if not _allow_private():
        problem = _bad_address(urllib.parse.urlsplit(url).hostname or "")
        if problem:
            raise ValueError(problem)
    try:
        with _OPENER.open(urllib.request.Request(url, data=data, method="POST", headers=headers), timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as exc:
        return exc.code


def _all_hooks(db_path: str) -> dict[str, list[dict[str, Any]]]:
    conn = board_settings._db(db_path)
    try:
        rows = conn.execute("SELECT key, value FROM board_settings WHERE key LIKE 'hooks:%'").fetchall()
    finally:
        conn.close()
    out: dict[str, list[dict[str, Any]]] = {}
    for k, v in rows:
        try:
            hooks = json.loads(v)
        except ValueError:
            continue
        if isinstance(hooks, list) and hooks:
            out[k.split(":", 1)[1]] = [h for h in hooks if isinstance(h, dict) and h.get("id")]
    return out


def _cards(db_path: str, ids: set[str]) -> dict[str, dict[str, Any]]:
    if not ids:
        return {}
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        q = ",".join("?" * len(ids))
        rows = conn.execute(f"SELECT id, title, status, metadata_json FROM tasks WHERE id IN ({q})", tuple(ids)).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    out = {}
    for cid, title, status, raw in rows:
        try:
            meta = json.loads(raw or "{}")
        except ValueError:
            meta = {}
        out[cid] = {"title": title, "status": status, "project": meta.get("project") if isinstance(meta, dict) else None}
    return out


def _wanted(kinds: list[str], kind: str) -> bool:
    return not kinds or any(kind == k or kind.startswith(k + ".") for k in kinds)


def payload(ev: Mapping[str, Any], card: Mapping[str, Any], board: str) -> dict[str, Any]:
    return {"id": ev["id"], "kind": ev["kind"], "at": ev["at"], "actor": ev.get("actor"), "card": ev.get("card"),
            "title": card.get("title"), "status": card.get("status"), "project": board, "data": ev.get("data") or {}}


def headers(secret: str, body: bytes, ev_id: Any, kind: str) -> dict[str, str]:
    return {"Content-Type": "application/json", "User-Agent": "total-recall-board-hooks", "X-TR-Event": kind,
            "X-TR-Delivery": str(ev_id), "X-TR-Signature": sign(secret, body)}


def _deliver(st: dict[str, Any], hook: Mapping[str, Any], ev_id: Any, kind: str, status: int, error: str, now: float) -> None:
    rows = st.setdefault("deliveries", [])
    rows.append({"at": now, "event": ev_id, "kind": kind, "status": status, **({"error": error[:200]} if error else {})})
    del rows[:-KEEP_DELIVERIES]


def look(db_path: str, post: Post = http_post, now: Callable[[], float] = time.time, limit: int = 200) -> dict[str, int]:
    """One pass: deliver what is new to every hook that is not paused. Returns {hook id: delivered}."""
    from . import task_events
    out: dict[str, int] = {}
    for board, hooks in _all_hooks(db_path).items():
        for hook in hooks:
            if hook.get("paused") or not hook.get("secret"):
                continue
            st = _state(db_path, hook["id"]) or {"since": _newest_event(db_path), "fails": 0, "next": 0, "deliveries": []}
            if now() < float(st.get("next") or 0):
                continue
            events = task_events.list_(db_path, since_id=int(st.get("since") or 0), limit=limit)
            cards = _cards(db_path, {e["card"] for e in events if e.get("card")})
            sent, changed = 0, False
            for ev in events:
                card = cards.get(ev.get("card") or "") or {}
                if card.get("project") != board or not _wanted(hook.get("kinds") or [], ev["kind"]):
                    st["since"], changed = ev["id"], True
                    continue
                body = json.dumps(payload(ev, card, board), separators=(",", ":")).encode()
                error = ""
                try:
                    status = post(hook["url"], body, headers(hook["secret"], body, ev["id"], ev["kind"]))
                except (urllib.error.URLError, OSError, ValueError) as exc:
                    status, error = 0, str(exc) or exc.__class__.__name__
                _deliver(st, hook, ev["id"], ev["kind"], status, error, now())
                changed = True
                if 200 <= status < 300:
                    st["since"], st["fails"], st["next"] = ev["id"], 0, 0
                    sent += 1
                else:
                    st["fails"] = int(st.get("fails") or 0) + 1
                    st["next"] = now() + min(MAX_PAUSE, 15 * 2 ** min(st["fails"], 6))
                    break
            if changed:
                board_settings.put(db_path, _state_key(hook["id"]), st, "board-hooks")
            out[hook["id"]] = sent
    return out


def send_test(db_path: str, person: Mapping[str, Any] | None, board: str, hook_id: str, post: Post = http_post) -> dict[str, Any]:
    """One test event to this hook now; the answer is in its deliveries."""
    _guard(db_path, person, board)
    hook = next((h for h in _raw(db_path, board) if h["id"] == hook_id), None)
    if hook is None:
        raise KeyError(hook_id)
    ev = {"id": 0, "kind": "test", "at": time.time(), "actor": "total-recall", "card": None,
          "data": {"text": f"If you can read this, the webhooks of board {board} reach this URL."}}
    body = json.dumps(payload(ev, {}, board), separators=(",", ":")).encode()
    error = ""
    try:
        status = post(hook["url"], body, headers(hook["secret"], body, "test", "test"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        status, error = 0, str(exc) or exc.__class__.__name__
    st = _state(db_path, hook_id)
    _deliver(st, hook, "test", "test", status, error, time.time())
    board_settings.put(db_path, _state_key(hook_id), st, "board-hooks")
    return {"ok": 200 <= status < 300, "status": status, **({"error": error} if error else {})}


async def run_forever(db_path: str, every: float | None = None) -> None:
    """The Hive's own delivery loop (started in its lifespan). TR_BOARD_HOOKS=0 turns it off; TR_WEBHOOK_EVERY sets the pause."""
    import asyncio
    import logging
    log = logging.getLogger("total_recall.board_hooks")
    pause = every if every is not None else max(2.0, float(os.environ.get("TR_WEBHOOK_EVERY", "15") or 15))
    while True:
        await asyncio.sleep(pause)      # first a pause: the Hive starts without waiting on anyone's receiver
        try:
            sent = await asyncio.to_thread(look, db_path)
            n = sum(sent.values())
            if n:
                log.info("board webhooks: %d event%s delivered", n, "" if n == 1 else "s")
        except Exception as exc:          # a broken hook must never stop the Hive
            log.warning("board webhooks: %s", exc)


def enabled() -> bool:
    return os.environ.get("TR_BOARD_HOOKS", "1").strip().lower() not in ("0", "false", "no", "off")
