"""The Trello window: a board's decisions as Trello cards, and the answers people give there sent back as theirs.

    total-recall trello            run the loop (a minute between looks)
    total-recall trello --once     look once and stop (for a timer, or to try the settings)
    total-recall trello --check    say whether the key, the token and each Trello board answer, and change nothing

Off until a host turns it on, per board: ``TR_TRELLO_BOARDS=web=5f1c...,ops=60aa...`` maps a Total Recall project to a Trello
board's id. Only the decisions of those projects ever reach Trello. The key and token are ``TRELLO_KEY`` and ``TRELLO_TOKEN``,
sent in the ``Authorization`` header, never in a URL. The bridge reads and answers the Hive with ``HIVE`` and ``HIVE_TOKEN`` (the
operator token, because it answers as other people).

What it does on each look, for each board:

* **out**: each decision in the project's inbox becomes a card in the Trello list **Decide** (made if missing): its question, a
  checklist **Options** with the recommended option starred, how many cards an answer frees, and a link back to the board.
* **in**: a person ticks an option in Trello, or comments ``something else: ...``. The bridge maps the Trello member to a person
  with ``TR_TRELLO_MEMBERS=trello-username=board-login,...`` and applies that person's role on the board, as the board would:
  a maintainer or admin **decides** (signed "Name (Trello)"); a guest's answer is kept as a **suggestion** on the card's timeline;
  anyone else, or a member not on the list, is **refused**: the tick is undone, the Trello card says why, and the ledger records it
  (``trello.refused``). Other comments from people who may comment are copied to the card.
* **done**: when a decision is answered, here or on the board, its Trello card moves to the list **Done** with what was decided.

The record wins: an answer given on the board first stands, and a later tick in Trello is told so. Trello being down only makes
the window stale; the bridge catches up from its cursor. State (which card is which, the last action read) is kept in
``TR_TRELLO_STATE`` (default ~/.local/state/total-recall/trello.json). Standard library only.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

API = "https://api.trello.com/1"
DECIDE, DONE, OPTIONS = "Decide", "Done", "Options"
STAR = "★ "
OTHER = "something else:"

# A call: (method, path, params) -> parsed JSON. Both sides are injectable so tests run against fakes.
Call = Callable[[str, str, dict | None], Any]


class BridgeError(Exception):
    pass


# ── settings ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _pairs(value: str | None) -> dict[str, str]:
    out = {}
    for part in (value or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() and v.strip():
                out[k.strip()] = v.strip()
    return out


def boards(env: dict | None = None) -> dict[str, str]:
    """project -> Trello board id. Empty means the bridge is off."""
    return _pairs((os.environ if env is None else env).get("TR_TRELLO_BOARDS"))


def members(env: dict | None = None) -> dict[str, str]:
    """Trello username (lower case, no @) -> board login."""
    return {k.lstrip("@").lower(): v for k, v in _pairs((os.environ if env is None else env).get("TR_TRELLO_MEMBERS")).items()}


# ── the two services ─────────────────────────────────────────────────────────────────────────────────────────────────────
def trello_http(method: str, path: str, params: dict | None = None) -> Any:
    key, token = os.environ.get("TRELLO_KEY", "").strip(), os.environ.get("TRELLO_TOKEN", "").strip()
    if not key or not token:
        raise BridgeError("TRELLO_KEY and TRELLO_TOKEN are not set")
    url = API + path
    data = None
    if params and method == "GET":
        url += "?" + urllib.parse.urlencode(params)
    elif params:
        data = json.dumps(params).encode()
    headers = {"Authorization": f'OAuth oauth_consumer_key="{key}", oauth_token="{token}"', "Accept": "application/json",
               "Content-Type": "application/json"}
    with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method, headers=headers), timeout=30) as r:
        body = r.read()
    return json.loads(body) if body else None


def hive_http(method: str, path: str, params: dict | None = None) -> Any:
    base = os.environ.get("HIVE", "http://127.0.0.1:8000").rstrip("/")
    headers = {"Accept": "application/json", "Content-Type": "application/json", "X-TR-Agent": "trello"}
    if os.environ.get("HIVE_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['HIVE_TOKEN']}"
    data = json.dumps(params).encode() if params is not None and method != "GET" else None
    url = base + path + ("?" + urllib.parse.urlencode(params) if params and method == "GET" else "")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method, headers=headers), timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 409, 422):
            return {"_status": exc.code, "_detail": exc.read().decode("utf-8", "replace")[:300]}
        raise


def _link(card_id: str) -> str | None:
    board = os.environ.get("TR_BOARD_PUBLIC_URL", "").strip().rstrip("/")
    return f"{board}/board#card={card_id[:8]}" if board else None


# ── state ────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def state_path() -> Path:
    return Path(os.environ.get("TR_TRELLO_STATE") or Path.home() / ".local" / "state" / "total-recall" / "trello.json").expanduser()


def load_state() -> dict[str, Any]:
    try:
        return json.loads(state_path().read_text())
    except (OSError, ValueError):
        return {}


def save_state(st: dict[str, Any]) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(p)


# ── the bridge ───────────────────────────────────────────────────────────────────────────────────────────────────────────
class Bridge:
    def __init__(self, trello: Call = trello_http, hive: Call = hive_http, env: dict | None = None, log: Callable[[str], None] | None = None):
        self.trello, self.hive = trello, hive
        self.env = os.environ if env is None else env
        self.log = log or (lambda m: print(m, file=sys.stderr))
        self._people: dict[str, dict | None] = {}

    # lists
    def _list(self, st: dict, board: str, name: str) -> str:
        known = st.setdefault("lists", {}).setdefault(board, {})
        if name in known:
            return known[name]
        for lst in self.trello("GET", f"/boards/{board}/lists", {"filter": "open"}) or []:
            if lst.get("name") == name:
                known[name] = lst["id"]
                return lst["id"]
        known[name] = self.trello("POST", "/lists", {"name": name, "idBoard": board, "pos": "top" if name == DECIDE else "bottom"})["id"]
        return known[name]

    # out
    def _publish(self, st: dict, project: str, board: str, item: dict) -> None:
        options = [o for o in item.get("options") or [] if isinstance(o, dict) and o.get("key")]
        frees = f"Answering it frees {item['unblocks']} card{'s' if item['unblocks'] != 1 else ''}." if item.get("unblocks") else ""
        task = self.hive("GET", f"/api/tasks/{item['id']}", None) or {}
        desc = [str(task.get("description") or item.get("why") or "").strip()[:3000], frees,
                "Tick one option to answer. To answer something else, comment `something else: ` and what instead.",
                f"[Open it on the board]({_link(item['id'])})" if _link(item["id"]) else "", f"Total Recall card {item['id'][:8]} · {project}"]
        title = str(item.get("title") or "A decision").removeprefix("DECIDE:").removeprefix("Decide:").strip()
        card = self.trello("POST", "/cards", {"idList": self._list(st, board, DECIDE), "name": title[:500], "desc": "\n\n".join(d for d in desc if d)})
        rec: dict[str, Any] = {"trello": card["id"], "board": board, "project": project, "items": {}, "since": None, "closed": False}
        if options:
            cl = self.trello("POST", f"/cards/{card['id']}/checklists", {"name": OPTIONS})
            for o in options:
                name = (STAR if o["key"] == item.get("recommended") else "") + str(o.get("label") or o["key"])
                if o["key"] == item.get("recommended"):
                    name += " (recommended)"
                ci = self.trello("POST", f"/checklists/{cl['id']}/checkItems", {"name": name[:400]})
                rec["items"][ci["id"]] = o["key"]
        st.setdefault("cards", {})[item["id"]] = rec

    # who
    def person(self, username: str) -> dict | None:
        login = members(self.env).get((username or "").lstrip("@").lower())
        if not login:
            return None
        if login not in self._people:
            got = self.hive("GET", f"/api/people/{urllib.parse.quote(login, safe='')}", None)
            self._people[login] = got if isinstance(got, dict) and got.get("role") else None
        return self._people[login]

    @staticmethod
    def _may(person: dict | None, cap: str, project: str) -> bool:
        from .people import can, sees
        return bool(person) and can(person, cap) and sees(person, project)

    def _refuse(self, task_id: str, rec: dict, who: str, why: str, check_item: str | None = None) -> None:
        if check_item:
            self.trello("PUT", f"/cards/{rec['trello']}/checkItem/{check_item}", {"state": "incomplete"})
        self.trello("POST", f"/cards/{rec['trello']}/actions/comments", {"text": f"Not answered: {why}"})
        self.hive("POST", "/api/events", {"kind": "trello.refused", "card": task_id, "actor": "trello",
                                          "data": {"member": who[:80], "why": why[:200]}})
        self.log(f"trello: refused {who} on {task_id[:8]}: {why}")

    def _answer(self, task_id: str, rec: dict, member: dict, choice: str, text: str, check_item: str | None) -> None:
        """One answer from Trello: decide, suggest or refuse, by the person's role on the board."""
        username = str(member.get("username") or "")
        person = self.person(username)
        if person is None:
            return self._refuse(task_id, rec, f"@{username}", f"@{username} is not mapped to anyone on this board's team "
                                "(TR_TRELLO_MEMBERS). Ask the host to add them, or answer on the board.", check_item)
        signed = f"{person['name']} (Trello)"
        if self._may(person, "decide", rec["project"]):
            got = self.hive("POST", f"/api/tasks/{task_id}/decide", {"choice": choice, "text": text, "by": signed})
            if isinstance(got, dict) and got.get("_status"):
                task = self.hive("GET", f"/api/tasks/{task_id}", None) or {}
                done = (task.get("metadata") or {}).get("decision")
                why = (f"it was already decided on the board: {done.get('label')} ({done.get('by')})." if done
                       else f"the board did not take it: {got.get('_detail')}")
                if check_item and not (done and done.get("choice") == choice):
                    self.trello("PUT", f"/cards/{rec['trello']}/checkItem/{check_item}", {"state": "incomplete"})
                self.trello("POST", f"/cards/{rec['trello']}/actions/comments", {"text": f"Not answered: {why}"})
                return None
            self.log(f"trello: {signed} decided {task_id[:8]}: {choice}")
            return None
        if self._may(person, "suggest", rec["project"]):
            label = next((v for k, v in self._labels(task_id).items() if k == choice), "")
            body = f"Suggests {choice if choice != 'other' else 'another answer'}{': ' + label if label else ''}.{' ' + text if text else ''} (from Trello)"
            self.hive("POST", f"/api/tasks/{task_id}/comments", {"body": body, "author": signed, "kind": "note"})
            if check_item:
                self.trello("PUT", f"/cards/{rec['trello']}/checkItem/{check_item}", {"state": "incomplete"})
            self.trello("POST", f"/cards/{rec['trello']}/actions/comments",
                        {"text": f"Kept as {person['name']}'s suggestion on the board. Someone who may decide still decides."})
            return None
        return self._refuse(task_id, rec, f"@{username}", f"{person['name']}'s role on this board ({person.get('role') or 'none'}) "
                            "does not allow answering decisions.", check_item)

    def _labels(self, task_id: str) -> dict[str, str]:
        task = self.hive("GET", f"/api/tasks/{task_id}", None) or {}
        return {str(o.get("key")): str(o.get("label", "")) for o in (task.get("metadata") or {}).get("options") or [] if isinstance(o, dict)}

    # in
    def _read_actions(self, task_id: str, rec: dict) -> None:
        acts = self.trello("GET", f"/cards/{rec['trello']}/actions", {"filter": "updateCheckItemStateOnCard,commentCard", "limit": 100}) or []
        acts = sorted(acts, key=lambda a: (a.get("date") or "", a.get("id") or ""))       # Trello sends newest first
        since = rec.get("since")
        if since:
            ids = [a.get("id") for a in acts]
            acts = acts[ids.index(since) + 1:] if since in ids else [a for a in acts if (a.get("date") or "") > rec.get("since_date", "")]
        for a in acts:
            rec["since"], rec["since_date"] = a.get("id"), a.get("date") or ""
            if rec.get("closed"):
                break
            member, data = a.get("memberCreator") or {}, a.get("data") or {}
            if a.get("type") == "updateCheckItemStateOnCard":
                ci = data.get("checkItem") or {}
                if ci.get("state") != "complete" or ci.get("id") not in rec["items"]:
                    continue
                self._answer(task_id, rec, member, rec["items"][ci["id"]], "", ci["id"])
            elif a.get("type") == "commentCard":
                text = str(data.get("text") or "").strip()
                if text.lower().startswith("not answered:") or text.startswith("Kept as ") or text.startswith("Decided:"):
                    continue                                                                # the bridge's own words
                if text.lower().startswith(OTHER):
                    words = text[len(OTHER):].strip()
                    if words:
                        self._answer(task_id, rec, member, "other", words, None)
                    continue
                person = self.person(str(member.get("username") or ""))
                if self._may(person, "comment", rec["project"]):
                    self.hive("POST", f"/api/tasks/{task_id}/comments",
                              {"body": f"{text[:4000]} (from Trello)", "author": f"{person['name']} (Trello)", "kind": "note"})
            task = self.hive("GET", f"/api/tasks/{task_id}", None) or {}
            if (task.get("metadata") or {}).get("decision"):
                break

    # done
    def _close(self, task_id: str, rec: dict) -> None:
        task = self.hive("GET", f"/api/tasks/{task_id}", None) or {}
        if task.get("_status") == 404:
            text = "Removed from the board."
        else:
            d = (task.get("metadata") or {}).get("decision")
            if d:
                text = f"Decided: {d.get('label')}" + (f". {d['text']}" if d.get("text") else "") + f" (by {d.get('by')})."
            elif task.get("status") in ("done", "rejected"):
                text = f"Closed on the board ({task.get('status')})."
            else:
                return                                                                      # still open, just not in the inbox now
        self.trello("POST", f"/cards/{rec['trello']}/actions/comments", {"text": text})
        self.trello("PUT", f"/cards/{rec['trello']}", {"idList": self._list(self._st, rec["board"], DONE)})
        rec["closed"] = True

    def look(self, st: dict[str, Any]) -> dict[str, int]:
        self._st = st
        counts = {"published": 0, "closed": 0}
        cards = st.setdefault("cards", {})
        for project, board in boards(self.env).items():
            inbox = self.hive("GET", "/api/inbox", {"project": project}) or {}
            items = [i for i in inbox.get("items", []) if i.get("kind") == "decide" and (i.get("project") in (None, project))]
            open_ids = {i["id"] for i in items}
            for i in items:
                if i["id"] not in cards:
                    self._publish(st, project, board, i)
                    counts["published"] += 1
            for task_id, rec in list(cards.items()):
                if rec.get("closed") or rec.get("project") != project:
                    continue
                if task_id in open_ids:
                    self._read_actions(task_id, rec)
                self._close(task_id, rec)                                           # a no-op while it is still open
                counts["closed"] += int(bool(rec.get("closed")))
        return counts

    def check(self) -> list[tuple[str, bool, str]]:
        rows: list[tuple[str, bool, str]] = []
        try:
            me = self.trello("GET", "/members/me", {"fields": "username"})
            rows.append(("Trello key and token", True, f"signed in as @{me.get('username')}"))
        except Exception as exc:                                                            # noqa: BLE001 - reported, not raised
            rows.append(("Trello key and token", False, str(exc)[:200]))
            return rows
        for project, board in boards(self.env).items():
            try:
                b = self.trello("GET", f"/boards/{board}", {"fields": "name"})
                rows.append((f"{project} -> Trello board", True, str(b.get("name"))))
            except Exception as exc:                                                        # noqa: BLE001
                rows.append((f"{project} -> Trello board {board}", False, str(exc)[:200]))
        for user, login in members(self.env).items():
            p = self.person(user)
            rows.append((f"@{user} -> {login}", bool(p), f"{p['name']}, {p['role']}" if p else "not on the board's People page"))
        return rows


def main(args: Any) -> int:
    from . import squad
    squad.apply_env(getattr(args, "squad", None))
    if not boards():
        print("trello: no board is mapped. Set TR_TRELLO_BOARDS=project=trello-board-id (see https://doochman.github.io/total-recall/docs/trello.html).", file=sys.stderr)
        return 2
    bridge = Bridge()
    if args.check:
        rows = bridge.check()
        for name, ok, note in rows:
            print(f"  {'ok ' if ok else 'BAD'}  {name}: {note}")
        return 0 if all(ok for _, ok, _ in rows) else 1
    st = load_state()
    while True:
        try:
            c = bridge.look(st)
            if c["published"] or c["closed"]:
                print(f"trello: {c['published']} published, {c['closed']} moved to Done", flush=True)
        except (urllib.error.URLError, OSError, ValueError, BridgeError) as exc:
            print(f"trello: {exc}", file=sys.stderr)
        save_state(st)
        if args.once:
            return 0
        time.sleep(max(20, int(os.environ.get("TR_TRELLO_EVERY", "60"))))
