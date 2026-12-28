"""The person on the loop: one inbox of what needs a person, the later shelf, and the grooming queue for the agent on the loop.

Total Recall is a control tower: agents do the work, people decide. A person's time is the scarce thing, so this module answers three
questions from the cards alone, in one place, for the Hive API (agents, ``tr``), the Explorer (the board) and the phone:

* ``inbox``: what waits on a person, ranked by how much work each item unblocks, then by kind, priority and how long it has waited.
* ``shelve``: which open cards nobody has touched for a month (they move to a reversible "later" shelf, so the board stays readable).
* ``groom_queue``: what the grooming agent should look at next: cards without an Accept line, cards that asked for a second opinion
  (a *lens*: fork, ux, security, data, cost) and have none, cards whose blockers are all closed, cards about to be shelved.

Plain sqlite given the database path, like ``task_notes``. Reads never write; ``shelve(apply=True)`` and ``unshelve`` write and leave an
event on the card's timeline.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any

from . import task_notes, task_prs

OPEN = ("todo", "in-progress", "needs-review")
LENSES = {
    "fork": "Fork in the road: is there a cheaper or reversible path, and what does each branch close off?",
    "ux": "User experience: what does a person see, do and feel; what breaks on a phone; what is the empty state?",
    "security": "Security: who can reach this, what is trusted that should not be, what leaks, what fails open?",
    "data": "Data: what is stored, migrated or lost; is it reversible; what does a restore look like?",
    "cost": "Cost: tokens, minutes and money per run; what caps it; what happens at the cap?",
}
# Order inside equal "unblocks": a decision first (it frees agents), then a merge, a question, a card given back, a stalled lease, a person task.
KINDS = {
    "decide": (0, "Decide", "A decision only a person takes"),
    "merge": (1, "Review", "Finished work waits for review or a merge"),
    "question": (2, "Answer", "An agent asked a question"),
    "returned": (3, "Unblock", "An agent gave the card back"),
    "stalled": (4, "Stalled", "The agent holding it went quiet: its lease ran out"),
    "you": (5, "Do", "A step only a person can do"),
    "request": (1, "Triage", "Another team asks this board for work: accept it or decline it"),
    "red": (6, "Fix", "A pull request on this card is red or has a conflict"),
}
SHELF_DAYS = 30
_LENS_LINE = re.compile(r"^\s*lens\s*:\s*([a-z-]+)", re.I)
_ACCEPT = re.compile(r"\*\*accept|^accept\b|^#+\s*accept", re.I | re.M)


def _conn(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _cards(conn: sqlite3.Connection, project: str | None, statuses: tuple[str, ...] | None = None,
           blocked_only: bool = False) -> list[dict[str, Any]]:
    """Cards of ``project`` (every project when None), only those in ``statuses`` when given. Filtering in SQL uses the board index
    (migration 12): a board of 50,000 cards, most of them done, then costs what its open cards cost."""
    where, args = [], []  # type: list[str], list[Any]
    if statuses:
        where.append(f"status IN ({','.join('?' for _ in statuses)})")
        args += list(statuses)
    if project:
        where.append("json_extract(metadata_json, '$.project') = ?")
        args.append(project)
    if blocked_only:
        where.append("json_extract(metadata_json, '$.blocked_by') IS NOT NULL")
    sql = "SELECT id, title, description, status, priority, created_at, updated_at, metadata_json FROM tasks"
    try:
        rows = conn.execute(sql + (" WHERE " + " AND ".join(where) if where else ""), args).fetchall()
    except sqlite3.OperationalError:
        # A card whose metadata is not JSON (written by hand into the file) makes SQLite's json_extract refuse the whole query:
        # read the cards plainly and filter here instead, so one broken card never stops the inbox.
        rows = [r for r in conn.execute(sql + (f" WHERE status IN ({','.join('?' for _ in statuses)})" if statuses else ""),
                                        list(statuses or ())).fetchall()]
    out = []
    for r in rows:
        try:
            meta = json.loads(r["metadata_json"] or "{}")
        except ValueError:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        if project and meta.get("project") != project:
            continue
        if blocked_only and meta.get("blocked_by") is None:
            continue
        out.append({"id": r["id"], "title": r["title"], "description": r["description"] or "", "status": r["status"],
                    "priority": r["priority"] if r["priority"] is not None else 999, "created_at": r["created_at"] or 0,
                    "updated_at": r["updated_at"] or 0, "metadata": meta})
    return out


def _as_list(v: Any) -> list[Any]:
    return v if isinstance(v, list) else [] if v in (None, "") else [v]


def _comments(conn: sqlite3.Connection, ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    if not ids:
        return out
    try:
        rows = conn.execute("SELECT task_id, at, author, kind, body FROM task_comments ORDER BY at").fetchall()
    except sqlite3.OperationalError:  # no comment was ever written
        return out
    wanted = set(ids)
    for r in rows:
        if r["task_id"] in wanted:
            out.setdefault(r["task_id"], []).append(dict(r))
    return out


def _suggested(conn: sqlite3.Connection, ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """The suggestion comments on these decision cards, oldest first (only those, not every comment)."""
    out: dict[str, list[dict[str, Any]]] = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        try:
            rows = conn.execute(f"SELECT task_id, at, author, kind, body FROM task_comments WHERE task_id IN ({','.join('?' for _ in chunk)}) "
                                "AND body LIKE 'Suggests %' ORDER BY at", chunk).fetchall()
        except sqlite3.OperationalError:  # no comment was ever written
            return out
        for r in rows:
            out.setdefault(r["task_id"], []).append(dict(r))
    return out


def _decision_suggestions(comments: list[dict[str, Any]], options: Any) -> list[dict[str, Any]]:
    from .task_decisions import suggestions
    return suggestions(comments, options)


def _last_comments(conn: sqlite3.Connection, project: str | None) -> dict[str, list[dict[str, Any]]]:
    """The newest comment of each open card (all the inbox needs), not every comment ever written."""
    where = [f"t.status IN ({','.join('?' for _ in OPEN)})"]
    args: list[Any] = list(OPEN)
    if project:
        where.append("json_extract(t.metadata_json, '$.project') = ?")
        args.append(project)
    try:
        # SQLite returns the other columns from the row that holds MAX(at).
        rows = conn.execute("SELECT c.task_id, MAX(c.at) AS at, c.author, c.kind, c.body FROM task_comments c JOIN tasks t ON t.id = c.task_id "
                            f"WHERE {' AND '.join(where)} GROUP BY c.task_id", args).fetchall()
    except sqlite3.OperationalError:  # no comment was ever written
        return {}
    return {r["task_id"]: [dict(r)] for r in rows}


def _blocks(cards: list[dict[str, Any]]) -> dict[str, set[str]]:
    """For each card id, the open cards that wait on it, directly or through another open card."""
    direct: dict[str, set[str]] = {}
    for c in cards:
        if c["status"] in OPEN:
            for b in _as_list(c["metadata"].get("blocked_by")):
                if isinstance(b, str):
                    direct.setdefault(b, set()).add(c["id"])
    out: dict[str, set[str]] = {}
    for root in direct:
        seen: set[str] = set()
        todo = list(direct[root])
        while todo:
            x = todo.pop()
            if x in seen or x == root:
                continue
            seen.add(x)
            todo.extend(direct.get(x, ()))
        out[root] = seen
    return out


# @name in a card's title or in the question that put it in the inbox addresses it to that person. Not an e-mail address: the @
# must not follow a letter, digit, dot or another @.
_MENTION = re.compile(r"(?<![\w.@])@([A-Za-z][\w.\-]{0,40}[A-Za-z0-9])")


def addressed(meta: dict[str, Any], title: str, last: dict[str, Any] | None = None) -> list[str]:
    """Who an inbox item is for: ``metadata.for`` (names or logins), every @name in the title, and every @name in the last comment
    when that comment is the question or the give-back that brought the card here. Lower case, each once, in that order."""
    out = [str(x).strip().lower() for x in _as_list(meta.get("for")) if str(x).strip()]
    out += [m.lower() for m in _MENTION.findall(str(title or ""))]
    if last and last.get("kind") == "question":
        out += [m.lower() for m in _MENTION.findall(str(last.get("body") or ""))]
    return list(dict.fromkeys(out))


def aliases(person: dict[str, Any]) -> set[str]:
    """The names an item may be addressed to this person by: the login, the part of an e-mail login before the @, the whole name,
    the name without spaces, and the first name. Lower case. A link-only login (``link:…``) is not a name."""
    login = str(person.get("login") or "").strip().lower()
    name = " ".join(str(person.get("name") or "").split()).lower()
    out = {login, login.split("@", 1)[0], name, name.replace(" ", ""), name.split(" ", 1)[0]} if not login.startswith("link:") else \
        {name, name.replace(" ", ""), name.split(" ", 1)[0]}
    return {a for a in out if a}


def for_person(box: dict[str, Any], person: dict[str, Any], only: bool = False) -> dict[str, Any]:
    """Mark each item ``for_me`` when it is addressed to this person, count them in ``for_me``, and with ``only`` keep just those
    (the counts and minutes then describe what is left)."""
    mine = aliases(person)
    for i in box.get("items", []):
        i["for_me"] = bool(mine & set(i.get("for") or []))
    if only:
        box = {**box, "items": [i for i in box.get("items", []) if i["for_me"]]}
        box["counts"] = {k: sum(1 for i in box["items"] if i["kind"] == k) for k in KINDS}
        box["minutes"] = _minutes(box["items"])
    box["for_me"] = sum(1 for i in box.get("items", []) if i.get("for_me"))
    return box


def _minutes(items: list[dict[str, Any]]) -> int:
    """A person's minutes for these items: a decision two, a review five (none once its kind of work earned level 2), and so on."""
    return sum((1 if i["kind"] == "merge" and i.get("trust_level", 1) >= 2 else
                {"decide": 2, "merge": 5, "question": 3, "returned": 4, "stalled": 2, "you": 10, "red": 3, "request": 3}[i["kind"]]) for i in items)


def _is_decide(c: dict[str, Any]) -> bool:
    m = c["metadata"]
    return (m.get("kind") == "decide" or bool(m.get("options"))) and not m.get("decision")


def _is_person_task(c: dict[str, Any]) -> bool:
    return c["metadata"].get("kind") in ("you", "person") or c["title"].upper().startswith("YOU ")


def _days(seconds: float) -> str:
    d = seconds / 86400
    return "today" if d < 1 else "1 day" if d < 2 else f"{int(d)} days"


# A give-back the machine made (a lease ran out, the allowance ran low, the loop restarted) asks nothing of a person: the card
# is back in the agents' queue, and an inbox full of them hid the few that did ask (17 of 38 on 21 Dec 2026).
AUTOMATIC = ("the lease ran out", "the Claude allowance reached", "loopd restarted")


def _automatic(reason: Any) -> bool:
    return str(reason or "").strip().startswith(AUTOMATIC)


def inbox(db_path: str, project: str | None = None, now: float | None = None) -> dict[str, Any]:
    """What waits on a person, most freeing first. Also who is working on what right now, and how much closed in the last day."""
    now = time.time() if now is None else now
    conn = _conn(db_path)
    try:
        cards = _cards(conn, project, OPEN)                     # only open cards can wait on a person
        # What each card frees: only open cards that wait on something make an edge, and they can live on any board.
        everyone = _cards(conn, None, OPEN, blocked_only=True)
        notes = _last_comments(conn, project)
        where, args = "status = 'done' AND updated_at > ?", [now - 86400]
        if project:
            where += " AND json_extract(metadata_json, '$.project') = ?"
            args.append(project)
        closed_today = conn.execute(f"SELECT COUNT(*) FROM tasks WHERE {where}", args).fetchone()[0]
        offered = _suggested(conn, [c["id"] for c in cards if _is_decide(c)])
        open_ids = {r[0] for r in conn.execute(f"SELECT id FROM tasks WHERE status IN ({','.join('?' * len(OPEN))})", OPEN)}
    finally:
        conn.close()
    try:
        from . import task_trust
        levels = task_trust.levels_cached(db_path)
    except Exception:   # the ladder must never stop the inbox
        levels = {}
    blocks = _blocks(everyone)
    items: list[dict[str, Any]] = []
    for c in cards:
        if c["status"] not in OPEN:
            continue
        m = c["metadata"]
        if m.get("shelf") == "later" and not _is_decide(c):
            continue
        last = (notes.get(c["id"]) or [{}])[-1]
        held = m.get("claimed_by") and float(m.get("lease_expires") or 0) > 0
        # A card that waits on another open card is not a person's yet: what it waits on is (a decision opened by its
        # question, an upstream card). Showing both put the same question in front of the person twice.
        waiting = any(isinstance(b, str) and b in open_ids for b in _as_list(m.get("blocked_by"))) or bool(task_prs.waits(m))
        kind, why = None, ""
        if _is_decide(c):
            kind = "decide"
            rec = next((o for o in _as_list(m.get("options")) if isinstance(o, dict) and o.get("key") == m.get("recommended")), None)
            why = f"Recommended: {rec.get('label')}" if rec else "Pick an option or say what instead"
        elif m.get("pr_state") in ("red", "conflict"):
            bad = next((p for p in m.get("prs") or [] if isinstance(p, dict) and p.get("state") in ("red", "conflict")), {})
            kind, why = "red", f"{bad.get('repo', '')}#{bad.get('number', '')} " + ("checks failed" if m.get("pr_state") == "red" else "has a merge conflict")
        elif c["status"] == "needs-review" or m.get("pr_state") in ("review", "green"):
            earned = levels.get(c["id"], 1) >= 2
            green = next((p for p in m.get("prs") or [] if isinstance(p, dict) and p.get("state") in ("green", "review")), None)
            kind, why = "merge", (f"{green['repo']}#{green['number']} " + ("is green: merge it" if green.get("state") == "green" else "waits for a review")
                                  if green else f"Pull request {m['pr']}" if m.get("pr") else "Finished: review it, then merge or send it back")
            if earned and green and green.get("state") == "green":
                why = f"{green['repo']}#{green['number']} is green, and this kind of work has earned level 2: merge on green, no review needed"
        elif isinstance(m.get("request"), dict) and m["request"].get("state") == "waiting" and c["status"] == "todo":
            r = m["request"]
            kind, why = "request", f"{r.get('from_board') or 'Another board'} asks for this (for {str(r.get('from_card') or '')[:8]}: {str(r.get('from_title') or '')[:100]})"
        elif waiting and c["status"] == "todo" and not _is_person_task(c):
            continue
        elif last.get("kind") == "question" and c["status"] != "in-progress":
            kind, why = ("returned" if str(last.get("body", "")).startswith("**Given back.**") else "question"), _first_line(last.get("body", ""))
        elif isinstance(m.get("released"), dict) and c["status"] == "todo":
            if _automatic(m["released"].get("reason")) or m["released"].get("decision"):
                continue                               # nothing asked, or asked as a decision (shown on its own)
            kind, why = "returned", str(m["released"].get("reason") or "given back")
        elif c["status"] == "in-progress" and held and float(m.get("lease_expires") or 0) < now:
            kind, why = "stalled", f"{m.get('claimed_by')} stopped renewing its lease"
        elif _is_person_task(c):
            kind, why = "you", "Only a person can do this step"
        if not kind:
            continue
        freed = blocks.get(c["id"], set())
        waited = max(0.0, now - float(c["updated_at"] or c["created_at"] or now))
        items.append({
            "id": c["id"], "title": c["title"], "project": m.get("project"), "kind": kind, "label": KINDS[kind][1], "why": why,
            "unblocks": len(freed), "unblocks_ids": sorted(freed)[:20], "priority": c["priority"], "waited_seconds": round(waited),
            "waited": _days(waited), "options": _as_list(m.get("options")) if kind == "decide" else [], "recommended": m.get("recommended"),
            "badge": m.get("badge"), "epic": m.get("epic"), "lenses": [x for x in _as_list(m.get("lenses")) if isinstance(x, str)],
            # What partners suggested, so whoever decides sees it next to the options (task_decisions.suggestions).
            "suggestions": _decision_suggestions(offered.get(c["id"], []), m.get("options")) if kind == "decide" else [],
            "trust_level": levels.get(c["id"], 1),
            # Who it is for, by name (metadata.for, or @name in the title or the question): the board's "For you" reads it.
            "for": addressed(m, c["title"], last if kind in ("question", "returned") else None),
            # Who is asking: the author of the question or the give-back, so a person knows whose it is.
            "asked_by": ((m.get("request") or {}).get("by") if kind == "request" else
                         last.get("author") if kind in ("question", "returned") and last.get("kind") == "question"
                         else (m.get("released") or {}).get("by") if kind == "returned" and isinstance(m.get("released"), dict) else None),
            # Every item is a choice (task_actions.py): options, one recommended, something else, and Trash on the board.
            **dict(zip(("choices", "choice_rec"), _choices(kind, m, why))),
        })
    # One pull request that delivers several cards is one thing to review or fix, not one per card.
    by_pr: dict[tuple, dict[str, Any]] = {}
    merged_items: list[dict[str, Any]] = []
    meta_of = {c["id"]: c["metadata"] for c in cards}
    for i in items:
        m = meta_of.get(i["id"], {})
        pr = next((p for p in (m.get("prs") or []) if isinstance(p, dict) and p.get("state") in ("green", "review", "red", "conflict")), None)
        if i["kind"] in ("merge", "red") and pr:
            key = (i["kind"], pr.get("repo"), pr.get("number"))
            if key in by_pr:
                first = by_pr[key]
                first["cards"].append(i["id"])
                first["unblocks_ids"] = sorted(set(first["unblocks_ids"]) | set(i["unblocks_ids"]))[:20]
                first["unblocks"] = max(first["unblocks"], i["unblocks"])
                first["waited_seconds"] = max(first["waited_seconds"], i["waited_seconds"])
                first["title"] = f"{pr.get('repo')}#{pr.get('number')}: {len(first['cards'])} cards"
                continue
            i["cards"] = [i["id"]]
            by_pr[key] = i
        merged_items.append(i)
    items = merged_items
    items.sort(key=lambda i: (-i["unblocks"], KINDS[i["kind"]][0], i["priority"], -i["waited_seconds"]))
    working = [{"id": c["id"], "title": c["title"], "project": c["metadata"].get("project"), "agent": c["metadata"].get("claimed_by"),
                "lease_left_seconds": round(float(c["metadata"].get("lease_expires") or 0) - now) if c["metadata"].get("lease_expires") else None,
                "since_seconds": round(now - float(c["metadata"].get("claimed_at") or c["updated_at"] or now))}
               for c in cards if c["status"] == "in-progress" and c["metadata"].get("claimed_by")]
    working.sort(key=lambda w: w["since_seconds"])
    return {
        "items": items,
        "counts": {k: sum(1 for i in items if i["kind"] == k) for k in KINDS},
        "working": working,
        "closed_today": closed_today,
        "open": sum(1 for c in cards if c["status"] in OPEN),
        "shelved": sum(1 for c in cards if c["status"] in OPEN and c["metadata"].get("shelf") == "later"),
        "minutes": _minutes(items),
        "at": now,
    }


def _choices(kind: str, meta: dict[str, Any], why: str) -> tuple[list[dict[str, str]], str | None]:
    from . import task_actions
    return task_actions.choices_for(kind, meta, why)


def _first_line(body: str) -> str:
    for line in str(body).splitlines():
        line = line.replace("**", "").strip()
        if line:
            return line[:200]
    return ""


def _shelvable(c: dict[str, Any], cutoff: float) -> bool:
    m = c["metadata"]
    return (c["status"] == "todo" and not m.get("shelf") and m.get("kind") not in ("decide", "you", "person", "map", "prompt")
            and not _is_decide(c) and m.get("sprint") != "S1" and float(c["updated_at"] or 0) < cutoff)


def shelve(db_path: str, days: int = SHELF_DAYS, project: str | None = None, apply: bool = False, now: float | None = None,
           by: str = "groom") -> list[dict[str, Any]]:
    """Open cards untouched for ``days`` (not decisions, not person tasks, not this sprint). With ``apply`` they move to the later shelf."""
    if days < 1:
        raise ValueError("days must be at least 1")
    now = time.time() if now is None else now
    cutoff = now - days * 86400
    conn = _conn(db_path)
    try:
        hits = [c for c in _cards(conn, project) if _shelvable(c, cutoff)]
        if apply:
            for c in hits:
                meta = dict(c["metadata"], shelf="later", shelved_at=now)
                # updated_at is kept: being shelved is not being worked on, and "untouched for" must stay true
                conn.execute("UPDATE tasks SET metadata_json = ? WHERE id = ?", (json.dumps(meta), c["id"]))
            conn.commit()
    finally:
        conn.close()
    if apply:
        for c in hits:
            task_notes.event(db_path, c["id"], f"Moved to the **later shelf**: untouched for {days} days. Bring it back from the board or with `tr unshelve`.", by)
    return [{"id": c["id"], "title": c["title"], "project": c["metadata"].get("project"), "idle_days": int((now - float(c["updated_at"] or 0)) / 86400)}
            for c in hits]


def unshelve(db_path: str, task_id: str, by: str = "the host") -> bool:
    conn = _conn(db_path)
    try:
        row = conn.execute("SELECT metadata_json FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            return False
        meta = json.loads(row["metadata_json"] or "{}")
        if meta.pop("shelf", None) is None:
            return True
        meta.pop("shelved_at", None)
        conn.execute("UPDATE tasks SET metadata_json = ?, updated_at = ? WHERE id = ?", (json.dumps(meta), time.time(), task_id))
        conn.commit()
    finally:
        conn.close()
    task_notes.event(db_path, task_id, "Brought back from the later shelf.", by)
    return True


def opinions(comments: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Second opinions on a card, by lens. An opinion is a comment of kind ``opinion`` whose first line is ``Lens: <name>``."""
    out: dict[str, list[dict[str, Any]]] = {}
    for c in comments:
        if c.get("kind") != "opinion":
            continue
        m = _LENS_LINE.match(str(c.get("body") or ""))
        out.setdefault(m.group(1).lower() if m else "general", []).append(c)
    return out


def groom_queue(db_path: str, project: str | None = None, now: float | None = None, limit: int = 50) -> list[dict[str, Any]]:
    """What the grooming agent should do next, most useful first. Each item names the card and the reasons, in words."""
    now = time.time() if now is None else now
    conn = _conn(db_path)
    try:
        cards = _cards(conn, project)
        everyone = cards if not project else _cards(conn, None)
        open_cards = [c for c in cards if c["status"] in OPEN and c["metadata"].get("kind") not in ("map", "prompt")]
        notes = _comments(conn, [c["id"] for c in open_cards])
    finally:
        conn.close()
    status = {c["id"]: c["status"] for c in everyone}
    blocks = _blocks(everyone)
    out = []
    for c in open_cards:
        m, why, score = c["metadata"], [], 0
        if c["status"] == "todo" and not _is_decide(c) and not _is_person_task(c) and not _ACCEPT.search(c["description"]):
            why.append("no Accept line: say how anyone can tell it is done")
            score += 3
        have = opinions(notes.get(c["id"], []))
        for lens in _as_list(m.get("lenses")):
            if isinstance(lens, str) and lens in LENSES and lens not in have:
                why.append(f"asks for a second opinion ({lens}) and has none")
                score += 4 if m.get("badge") == "fork" or _is_decide(c) else 2
        if m.get("badge") == "fork" and not m.get("lenses") and c["status"] == "todo":
            why.append("a fork in the road with no lens asked for: consider fork and ux")
            score += 1
        bl = [b for b in _as_list(m.get("blocked_by")) if isinstance(b, str)]
        if bl and all(status.get(b) in ("done", "rejected") for b in bl) and c["status"] == "todo" and not task_prs.waits(m):
            why.append("every card it waited on is closed: it can move up")
            score += 2
        idle = (now - float(c["updated_at"] or now)) / 86400
        if c["status"] == "todo" and not m.get("shelf") and SHELF_DAYS - 9 <= idle < SHELF_DAYS and _shelvable(c, now + 1):
            why.append(f"untouched for {int(idle)} days: refresh it or let it go to the later shelf")
            score += 1
        if why:
            score += min(len(blocks.get(c["id"], ())), 5)
            out.append({"id": c["id"], "title": c["title"], "project": m.get("project"), "reasons": why, "score": score, "priority": c["priority"]})
    out.sort(key=lambda x: (-x["score"], x["priority"]))
    return out[:limit]
