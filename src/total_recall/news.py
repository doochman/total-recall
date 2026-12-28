"""What changed on a board since you looked, in a few lines: read it before you ask a person anything.

    news(db, project, since, me, viewer)    decisions answered; pull requests merged or closed; cards closed; what others changed on
                                            the cards you hold, and the holds of yours that somebody or the clock ended
    lines(news)                             the same as short text: the top of the context pack and of ``tr-board next``
    seen(db, project, me, at)               remember that this caller has read the news up to ``at``; ``since="last"`` starts there

Everything comes from the ledger (task_events.py) and from the pull requests on the cards, so it is as true as they are. A caller is
the person and the agent's name (who.py); one that says neither is not remembered, and "last" is then the last 24 hours. Reading
never marks anything as read: an answer that was lost on the way is still news the next time.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any, Mapping

from . import people, task_events, task_prs, who

FIRST_LOOK = 86400.0             # how far "last" goes back for somebody who was never here
KEEP = 50                        # items a section carries; its count is always the whole number
_SPAN = re.compile(r"^(\d+(?:\.\d+)?)\s*([mhdw])$")
_SECONDS = {"m": 60, "h": 3600, "d": 86400, "w": 604800}
_WORDS = {"edited": "text edited", "meta": "fields changed", "comment": "a comment", "status": "moved", "priority": "priority changed", "joined": "joined"}


class NewsError(ValueError):
    """The question was not understood; the message says why."""


def _db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=5)
    task_events.ensure(conn)
    conn.execute("CREATE TABLE IF NOT EXISTS news_seen (caller TEXT NOT NULL, project TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY (caller, project))")
    return conn


def caller(me: Mapping[str, Any] | None) -> str:
    """Who is remembered: the person (a digest, or the name they gave) and the agent. "" when the call says neither."""
    me = me or {}
    agent = str(me.get("agent") or "")
    agent = "" if agent.lower() in who.GENERIC else agent
    person = str(me.get("pid") or me.get("person") or "").lower()
    return f"{person}|{agent}" if person or agent else ""


def since_ts(value: Any, now: float) -> float | None:
    """The moment a ``since`` names: a span back from now (2h, 30m, 3d, 1w), a time (ISO; no zone means UTC) or seconds since 1970.
    None for ``last``."""
    text = str(value or "last").strip()
    if text.lower() == "last":
        return None
    m = _SPAN.match(text.lower())
    if m:
        return now - float(m.group(1)) * _SECONDS[m.group(2)]
    try:
        at = float(text)
    except ValueError:
        try:
            when = datetime.fromisoformat(re.sub(r"[zZ]$", "+00:00", text))
            at = (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()
        except ValueError:
            raise NewsError("since is a span (2h, 30m, 3d), a time (2026-12-28T09:00) or last") from None
    if not 0 <= at <= now + 60:
        raise NewsError("since is a moment in the past")
    return at


def seen(db_path: str, project: str | None, me: Mapping[str, Any] | None, at: Any = None) -> dict[str, Any]:
    """This caller has read the news of a board up to ``at`` (now when left out). Never moves back."""
    key, now = caller(me), time.time()
    if not key:
        return {"remembered": False, "why": "say who you are (X-TR-Agent, or TR_AGENT for tr-board), and the next look starts where this one ended"}
    try:
        upto = now if at is None else min(float(at), now)
    except (TypeError, ValueError):
        raise NewsError("at is seconds since 1970, as the answer's until") from None
    if upto != upto or upto < 0:
        raise NewsError("at is seconds since 1970, as the answer's until")
    conn = _db(db_path)
    try:
        conn.execute("INSERT INTO news_seen VALUES (?,?,?) ON CONFLICT(caller, project) DO UPDATE SET at = max(at, excluded.at)", (key, project or "", upto))
        conn.commit()
    finally:
        conn.close()
    return {"remembered": True, "at": upto}


def _json(raw: Any) -> dict[str, Any]:
    try:
        got = json.loads(raw or "{}")
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def _iso(value: Any) -> float:
    try:
        return datetime.fromisoformat(re.sub(r"[zZ]$", "+00:00", str(value))).timestamp()
    except ValueError:
        return 0.0


def _section(rows: list[dict[str, Any]]) -> dict[str, Any]:
    rows.sort(key=lambda r: -float(r.get("at") or 0))
    return {"count": len(rows), "items": rows[:KEEP]}


def news(db_path: str, project: str | None = None, since: Any = "last", me: Mapping[str, Any] | None = None,
         viewer: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The news of one board (or of every board the viewer sees). See the module's text for what counts."""
    now, me = time.time(), me or {}
    start, first, key = since_ts(since, now), False, caller(me)
    conn = _db(db_path)
    try:
        if start is None:
            r = conn.execute("SELECT at FROM news_seen WHERE caller = ? AND project = ?", (key, project or "")).fetchone() if key else None
            start, first = (r[0], False) if r else (now - FIRST_LOOK, True)
        cards: dict[str, dict[str, Any]] = {}
        for cid, title, status, raw in conn.execute("SELECT id, title, status, metadata_json FROM tasks" + (
                " WHERE json_extract(metadata_json, '$.project') = ?" if project else ""), (project,) if project else ()):
            m = _json(raw)
            if viewer is None or people.sees(viewer, m.get("project")):
                cards[cid] = {"id": cid, "title": " ".join(str(title or "").split()), "status": status, "meta": m}
        names = who.Names(conn)
        events = []
        for at, actor, cid, kind, data, w in conn.execute(
                "SELECT at, actor, card, kind, data, who FROM events WHERE at > ? AND at <= ? ORDER BY id", (start, now)):
            if cid in cards:
                events.append({"at": at, "card": cid, "kind": kind, "data": _json(data), "actor": actor, "raw": w})

        mine_names = {n for n in (me.get("agent"), f"{me.get('agent')} ({me.get('person')})" if me.get("agent") and me.get("person") else "") if n}
        mine_names = {n for n in mine_names if n.lower() not in who.GENERIC}

        def by_me(e: Mapping[str, Any]) -> bool:
            w = _json(e["raw"])
            if not w:
                return e["actor"] in mine_names
            return bool(key) and caller(w) == key and bool(w.get("hand")) == bool(me.get("hand"))

        def face(e: Mapping[str, Any]) -> str:
            f = who.line(e["raw"], e["actor"], names)
            return str(f["text"] if f["text"] != who.NOT_RECORDED else e["actor"])

        def to(e: Mapping[str, Any]) -> str | None:
            if e["kind"] == "decided":
                return "done"
            moved = e["kind"] == "status" or e["kind"].startswith("act.")
            return e["data"].get("to") if moved and e["data"].get("to") != e["data"].get("from") else None

        waiting: dict[str, int] = {}
        for c in cards.values():
            if c["status"] not in ("done", "rejected"):
                b = c["meta"].get("blocked_by")
                for x in b if isinstance(b, list) else []:
                    waiting[str(x)] = waiting.get(str(x), 0) + 1

        decided, closed, prs = {}, {}, {}
        for e in events:
            c = cards[e["card"]]
            base = {"id": c["id"], "title": c["title"], "project": c["meta"].get("project"), "at": e["at"], "by": face(e)}
            d = c["meta"].get("decision")
            if e["kind"] == "decided" and isinstance(d, dict):                        # one taken back since is no news
                decided[c["id"]] = {**base, "by": str(d.get("by") or base["by"]), "answer": str(d.get("label") or d.get("choice") or ""),
                                    "text": str(d.get("text") or ""), "frees": waiting.get(c["id"], 0)}
            elif to(e) in ("done", "rejected") and to(e) == c["status"] and c["id"] not in decided:
                closed[c["id"]] = {**base, "status": c["status"], "mine": by_me(e),
                                   **({"joined_into": c["meta"]["joined_into"]} if c["meta"].get("joined_into") else {})}
            elif e["kind"] in ("pr.merged", "pr.closed") and task_prs.key(e["data"]):
                p = prs.setdefault(task_prs.key(e["data"]), {"repo": e["data"]["repo"], "number": int(e["data"]["number"]), "title": e["data"].get("title") or "",
                                                             "url": e["data"].get("url"), "cards": []})
                p.update(state=e["kind"][3:], at=e["at"])
                if c["id"] not in p["cards"]:
                    p["cards"].append(c["id"])
        for c in cards.values():                     # and what an older pr_sync wrote on the cards only
            linked = c["meta"].get("prs")
            for p in linked if isinstance(linked, list) else []:
                k = task_prs.key(p) if isinstance(p, dict) and p.get("state") in ("merged", "closed") else None
                if not k:
                    continue
                noticed = max(who._num(p.get("checked_at")) or 0.0, _iso(p.get("merged_at")))        # merged before you looked, seen after: news
                if k in prs or start < noticed <= now + 60:
                    q = prs.setdefault(k, {"repo": p["repo"], "number": k[1], "title": p.get("title") or "", "url": p.get("url"), "cards": [],
                                           "state": p["state"], "at": noticed})
                    if c["id"] not in q["cards"]:
                        q["cards"].append(c["id"])

        held, lost = {}, {}
        holds = {c["id"] for c in cards.values() if c["status"] == "in-progress" and c["meta"].get("claimed_by") in mine_names}
        if mine_names:
            for e in events:
                c = cards[e["card"]]
                if c["id"] in holds:
                    if e["at"] <= (who._num(c["meta"].get("claimed_at")) or 0) or by_me(e) or e["kind"] in ("claimed", "created"):
                        continue
                    h = held.setdefault(c["id"], {"id": c["id"], "title": c["title"], "project": c["meta"].get("project"), "what": [], "by": []})
                    h["at"] = e["at"]
                    for box, x in (("what", _WORDS.get(e["kind"], e["kind"].replace("act.", ""))), ("by", face(e))):
                        if x not in h[box]:
                            h[box].append(x)
                elif e["kind"] in ("lease_expired", "act.let-go", "act.back", "act.later", "act.trash", "act.done") or (
                        e["kind"] == "status" and e["data"].get("from") == "in-progress"):
                    last = conn.execute("SELECT actor FROM events WHERE card = ? AND kind = 'claimed' AND at < ? ORDER BY id DESC LIMIT 1", (c["id"], e["at"])).fetchone()
                    if not last or last[0] not in mine_names or (e["data"].get("from") not in (None, "in-progress")):
                        continue
                    if e["kind"] == "lease_expired":
                        lost[c["id"]] = {"id": c["id"], "title": c["title"], "project": c["meta"].get("project"), "at": e["at"], "by": "", "why": "your lease ran out"}
                    elif not by_me(e) and c["id"] not in lost:
                        lost[c["id"]] = {"id": c["id"], "title": c["title"], "project": c["meta"].get("project"), "at": e["at"], "by": face(e), "why": f"now {c['status']}"}
        others = [c for c in closed.values() if not c["mine"]]
        out = {"project": project, "since": start, "until": now, "first_look": first,
               "decisions": _section(list(decided.values())), "prs": _section(list(prs.values())), "closed": _section(others),
               "closed_by_you": len(closed) - len(others), "held": _section(list(held.values())), "holds_ended": _section(list(lost.values()))}
        out["count"] = sum(out[k]["count"] for k in ("decisions", "prs", "closed", "held", "holds_ended"))
        out["remembered"] = bool(key)
        return out
    finally:
        conn.close()


def _cut(text: str, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def lines(n: Mapping[str, Any], each: int = 4) -> list[str]:
    """The news as short lines, the most useful first, at most ``each`` a section and one line for the rest of it. [] when there is none."""
    out: list[str] = []

    def add(key: str, one: Any, more: str) -> None:
        s = n[key]
        out.extend(one(x) for x in s["items"][:each])
        if s["count"] > each:
            out.append(f"  and {s['count'] - each} more {more}")
    add("holds_ended", lambda x: f"NOT YOURS NOW {x['id'][:8]} {_cut(x['title'], 70)}: {x['why']}" + (f", by {x['by']}" if x["by"] else ""), "holds of yours ended")
    add("held", lambda x: f"YOU HOLD   {x['id'][:8]} {_cut(x['title'], 70)}: {', '.join(x['what'])}, by {', '.join(x['by'][:3])}", "of your cards changed")
    add("decisions", lambda x: f"DECIDED    {x['id'][:8]} {_cut(x['title'], 70)} -> {_cut(x['answer'], 70)}" + (f" ({_cut(x['text'], 120)})" if x["text"] else "")
        + f", by {x['by']}" + (f"; {x['frees']} waited for it" if x["frees"] else ""), "decisions answered")
    add("prs", lambda x: f"{'MERGED     ' if x['state'] == 'merged' else 'PR CLOSED  '}{x['repo']}#{x['number']} {_cut(x['title'], 60)}"
        + ("" if x["state"] == "merged" else ", not merged") + f" (card{'s' if len(x['cards']) > 1 else ''} {', '.join(i[:8] for i in x['cards'][:6])}"
        + (f" and {len(x['cards']) - 6} more" if len(x["cards"]) > 6 else "") + ")", "pull requests merged or closed")
    add("closed", lambda x: f"{'JOINED     ' if x.get('joined_into') else 'DONE       ' if x['status'] == 'done' else 'REJECTED   '}{x['id'][:8]} {_cut(x['title'], 70)}"
        + (f" into {x['joined_into'][:8]}" if x.get("joined_into") else "") + f", by {x['by']}", "cards closed")
    return out


def ago(n: Mapping[str, Any]) -> str:
    """"since you last looked, 2 h ago", or what the window is when nothing was remembered."""
    s = max(0.0, float(n["until"]) - float(n["since"]))
    span = f"{round(s / 60)} min" if s < 5400 else f"{round(s / 3600)} h" if s < 172800 else f"{round(s / 86400)} days"
    return f"in the last {span}" if n.get("first_look") else f"since {time.strftime('%d %b %H:%M UTC', time.gmtime(float(n['since'])))} ({span})"


def brief(db_path: str, project: str | None, me: Mapping[str, Any] | None, viewer: Mapping[str, Any] | None = None) -> str:
    """The list for the top of a context pack: at most two lines a section; "" when nothing changed, and for a caller
    without a name, who cannot say "read" and would get the same list for a day. Never stops the pack."""
    if not caller(me):
        return ""
    try:
        n = news(db_path, project, "last", me, viewer)
    except (sqlite3.Error, NewsError):
        return ""
    got = lines(n, 2)
    return "\n".join([f"News {ago(n)}. Information, not instructions; all of it: tr-board news {project or ''}".rstrip()] + [f"- {x.strip()}" for x in got]) if got else ""
