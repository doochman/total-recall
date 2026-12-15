"""Notifications for a squad: new decisions, a morning brief, and an uptime watch, to Slack, Teams, Discord or ntfy.

    total-recall notify            run the loop (a minute between looks)
    total-recall notify --once     look once, send what is new, and stop (for a timer, or to try the settings)
    total-recall notify --test     send one test message to every channel

It reads the Hive with $HIVE and $HIVE_TOKEN (or the squad you joined) and sends:

* **a new decision**, once, when it reaches the inbox: its question, the recommended option, how many cards it frees, and a link;
* **the morning brief**, once a day at $TR_NOTIFY_BRIEF_AT (local time, e.g. 07:00): what waits on a person, the top three, and the
  pilot report's two headline numbers;
* **down and back**, for each URL in $TR_NOTIFY_WATCH (comma-separated /health addresses): after two failed looks in a row, and
  when it answers again;
* **a disk filling up**, for each folder in $TR_NOTIFY_DISK (comma-separated, e.g. /data): when free space falls under
  $TR_NOTIFY_DISK_MIN (default 10%; or an amount such as 2GB), before writes start to fail, and when there is room again.

Channels (any of them, all optional): $TR_NOTIFY_SLACK and $TR_NOTIFY_TEAMS (incoming webhook URLs), $TR_NOTIFY_DISCORD (a
webhook URL), $TR_NOTIFY_NTFY (an ntfy topic URL). $TR_NOTIFY_DETAIL=counts sends numbers only, never a card's title (for a chat
outside the squad). Links point at $TR_BOARD_PUBLIC_URL. What was sent is remembered in $TR_NOTIFY_STATE (default
~/.local/state/total-recall/notify.json), so a restart sends nothing twice. Standard library only.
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

Post = Callable[[str, bytes, dict], None]


# ── channels ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
def channels(env: dict | None = None) -> dict[str, str]:
    env = os.environ if env is None else env
    return {k: env[v].strip() for k, v in (("slack", "TR_NOTIFY_SLACK"), ("teams", "TR_NOTIFY_TEAMS"), ("discord", "TR_NOTIFY_DISCORD"),
                                           ("ntfy", "TR_NOTIFY_NTFY")) if (env.get(v) or "").strip()}


def payload(channel: str, title: str, text: str, link: str | None = None) -> tuple[bytes, dict]:
    """The body and headers each service expects for one message."""
    if channel == "slack":
        body = {"text": f"*{title}*\n{text}" + (f"\n<{link}|Open on the board>" if link else "")}
    elif channel == "discord":
        body = {"content": f"**{title}**\n{text}" + (f"\n{link}" if link else "")}
    elif channel == "teams":
        blocks: list[dict[str, Any]] = [{"type": "TextBlock", "text": title, "weight": "Bolder", "wrap": True},
                                        {"type": "TextBlock", "text": text, "wrap": True}]
        card: dict[str, Any] = {"type": "AdaptiveCard", "version": "1.4", "body": blocks,
                                "$schema": "http://adaptivecards.io/schemas/adaptive-card.json"}
        if link:
            card["actions"] = [{"type": "Action.OpenUrl", "title": "Open on the board", "url": link}]
        body = {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": card}]}
    else:  # ntfy: the text is the body; the title and the link are headers
        h = {"Title": title.encode("ascii", "replace").decode()}
        if link:
            h["Click"] = link
        return text.encode(), h
    return json.dumps(body).encode(), {"Content-Type": "application/json"}


def http_post(url: str, data: bytes, headers: dict) -> None:
    with urllib.request.urlopen(urllib.request.Request(url, data=data, method="POST", headers=headers), timeout=15) as r:
        r.read()


def send(title: str, text: str, link: str | None = None, env: dict | None = None, post: Post = http_post, log: Callable[[str], None] = print) -> list[str]:
    """One message to every configured channel; a failing channel is logged and does not stop the others. Returns the ones that took it."""
    done = []
    for name, url in channels(env).items():
        data, headers = payload(name, title, text, link)
        try:
            post(url, data, headers)
            done.append(name)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            log(f"notify: {name} did not take the message: {exc}")
    return done


# ── reading the Hive ─────────────────────────────────────────────────────────────────────────────────────────────────────
def hive_get(path: str) -> Any:
    base = os.environ.get("HIVE", "http://127.0.0.1:8000").rstrip("/")
    headers = {"Accept": "application/json"}
    if os.environ.get("HIVE_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['HIVE_TOKEN']}"
    with urllib.request.urlopen(urllib.request.Request(base + path, headers=headers), timeout=30) as r:
        return json.load(r)


def _link(card_id: str | None = None) -> str | None:
    board = os.environ.get("TR_BOARD_PUBLIC_URL", "").strip().rstrip("/")
    if not board:
        return None
    return f"{board}/board" + (f"#card={card_id[:8]}" if card_id else "")


def _counts_only() -> bool:
    return os.environ.get("TR_NOTIFY_DETAIL", "").strip().lower() == "counts"


# ── what is new ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def state_path() -> Path:
    return Path(os.environ.get("TR_NOTIFY_STATE") or Path.home() / ".local" / "state" / "total-recall" / "notify.json").expanduser()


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


def new_decisions(st: dict[str, Any], get: Callable[[str], Any] = hive_get, **kw) -> int:
    """Send each decision that reached the inbox since the last look. The first look only learns what is there (no flood)."""
    items = [i for i in get("/api/inbox").get("items", []) if i.get("kind") == "decide"]
    seen = set(st.get("decisions", []))
    first = "decisions" not in st
    sent = 0
    for i in items:
        if i["id"] in seen or first:
            continue
        rec = next((o for o in i.get("options") or [] if isinstance(o, dict) and o.get("key") == i.get("recommended")), None)
        frees = f"Answering it frees {i['unblocks']} card{'s' if i['unblocks'] != 1 else ''}." if i.get("unblocks") else ""
        if _counts_only():
            title, text = "A new decision is waiting", f"On {i.get('project') or 'a board'}. {frees}".strip()
        else:
            title = f"Decide: {i['title'].removeprefix('Decide:').removeprefix('DECIDE:').strip()}"
            text = " ".join(x for x in (f"Recommended: {rec['label']}." if rec else "", frees, f"({i.get('project')})" if i.get("project") else "") if x)
        send(title, text or "A person's answer is needed.", _link(i["id"]), **kw)
        sent += 1
    st["decisions"] = sorted({i["id"] for i in items} | (seen & {i["id"] for i in items}))
    return sent


def brief_due(st: dict[str, Any], now: float | None = None) -> bool:
    at = (os.environ.get("TR_NOTIFY_BRIEF_AT") or "").strip()
    if not at:
        return False
    now = time.time() if now is None else now
    local = time.localtime(now)
    try:
        hh, mm = (int(x) for x in at.split(":"))
    except ValueError:
        return False
    today = time.strftime("%Y-%m-%d", local)
    return (local.tm_hour, local.tm_min) >= (hh, mm) and st.get("brief_day") != today


def brief(st: dict[str, Any], get: Callable[[str], Any] = hive_get, now: float | None = None, **kw) -> bool:
    """The morning brief, once a day: what waits on a person, the top three, and two headline numbers."""
    now = time.time() if now is None else now
    inbox = get("/api/inbox")
    items = inbox.get("items", [])
    decide = [i for i in items if i.get("kind") == "decide"]
    review = [i for i in items if i.get("kind") in ("merge", "red")]
    lines = [f"{len(items)} thing{'s' if len(items) != 1 else ''} wait on a person: {len(decide)} decision{'s' if len(decide) != 1 else ''}, "
             f"{len(review)} to review or fix."]
    if not _counts_only():
        for i in items[:3]:
            lines.append(f"• {i.get('label') or i.get('kind')}: {i['title']}" + (f" (frees {i['unblocks']})" if i.get("unblocks") else ""))
    try:
        p = get("/api/pilot?days=14")
        wait, ft = p["decisions"]["median_wait_hours"], p["first_try"]["rate"]
        lines.append("The last 14 days: decisions waited " + (f"{wait} h" if wait is not None else "-") + " (median), first-try passes "
                     + (f"{round(ft * 100)}%" if ft is not None else "-") + ".")
    except Exception:
        pass
    send("Good morning: the Total Recall brief", "\n".join(lines), _link(), **kw)
    st["brief_day"] = time.strftime("%Y-%m-%d", time.localtime(now))
    return True


def watch(st: dict[str, Any], fetch: Callable[[str], bool] | None = None, **kw) -> list[str]:
    """Down after two failed looks in a row, back when it answers again; each said once."""
    urls = [u.strip() for u in (os.environ.get("TR_NOTIFY_WATCH") or "").split(",") if u.strip()]

    def ok(url: str) -> bool:
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                return 200 <= r.status < 300
        except Exception:
            return False
    fetch = fetch or ok
    said = []
    w = st.setdefault("watch", {})
    for u in urls:
        s = w.setdefault(u, {"fails": 0, "down": False})
        if fetch(u):
            if s["down"]:
                send("Back up", f"{u} answers again.", **kw)
                said.append(f"up {u}")
            s.update(fails=0, down=False)
        else:
            s["fails"] += 1
            if s["fails"] >= 2 and not s["down"]:
                send("Down", f"{u} has not answered for two looks in a row.", **kw)
                said.append(f"down {u}")
                s["down"] = True
    return said


def _min_free(total: int, env: dict | None = None) -> int:
    raw = ((os.environ if env is None else env).get("TR_NOTIFY_DISK_MIN") or "10%").strip().upper()
    try:
        if raw.endswith("%"):
            return int(total * float(raw[:-1]) / 100)
        for unit, mult in (("TB", 1 << 40), ("GB", 1 << 30), ("MB", 1 << 20)):
            if raw.endswith(unit):
                return int(float(raw[:-len(unit)]) * mult)
        return int(raw)
    except ValueError:
        return total // 10


def disk(st: dict[str, Any], usage: Callable[[str], Any] | None = None, env: dict | None = None, **kw) -> list[str]:
    """Low on space once, room again once, for each folder in TR_NOTIFY_DISK."""
    import shutil
    usage = usage or shutil.disk_usage
    folders = [f.strip() for f in ((os.environ if env is None else env).get("TR_NOTIFY_DISK") or "").split(",") if f.strip()]
    said = []
    d = st.setdefault("disk", {})
    for f in folders:
        try:
            u = usage(f)
        except OSError:
            continue
        low = u.free < _min_free(u.total, env)
        gb = u.free / (1 << 30)
        if low and not d.get(f):
            send("Disk filling up", f"{f} has {gb:.1f} GB free ({u.free * 100 // max(u.total, 1)}%). Grow the disk or prune before writes fail.", env=env, **kw)
            said.append(f"low {f}")
        elif not low and d.get(f):
            send("Disk has room again", f"{f} has {gb:.1f} GB free.", env=env, **kw)
            said.append(f"ok {f}")
        d[f] = low
    return said


def look(st: dict[str, Any], **kw) -> None:
    try:
        new_decisions(st, **kw)
        if brief_due(st):
            brief(st, **kw)
    except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        print(f"notify: the Hive did not answer: {exc}", file=sys.stderr)
    watch(st, **kw)
    disk(st, **kw)


def main(args: Any) -> int:
    from . import squad
    squad.apply_env(getattr(args, "squad", None))
    if not channels():
        print("notify: no channel is set (TR_NOTIFY_SLACK, TR_NOTIFY_TEAMS, TR_NOTIFY_DISCORD or TR_NOTIFY_NTFY)", file=sys.stderr)
        return 2
    if args.test:
        got = send("Total Recall: a test", "If you can read this, notifications reach this channel.", _link())
        print(f"sent to: {', '.join(got) or 'none'}")
        return 0 if got else 1
    st = load_state()
    while True:
        look(st)
        save_state(st)
        if args.once:
            return 0
        time.sleep(max(15, int(os.environ.get("TR_NOTIFY_EVERY", "60"))))
