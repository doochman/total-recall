"""Many teams on one board server: teams, requests between teams, and the portfolio.

A **board** is where a team's cards live (``project`` on a card). One server can hold many teams, each working its own boards with
its own agents. This module adds what changes when there is more than one team:

* **Teams.** A team is a name, a title, its boards, its members and its leads, kept beside the boards (board_settings, key
  ``team:<name>``). A member sees the team's boards: joining a team adds them to the person's boards and leaving takes away the
  ones no other team of theirs still gives, so the one check that already guards every request (``people.sees``) is all that
  decides who sees what. A team adds no new permission path. Admins make teams and change their boards; an admin or a team's lead
  adds and removes its members, from the people already on the People page.

* **Requests between teams.** A card on one board often needs work on another team's board ("the web app needs an export
  endpoint from the payments API"). Nobody can create or open cards on a board that is not theirs, and a dependency on a card you
  cannot see would leak its title. So the waiting card *asks*: ``POST /api/tasks/{id}/ask`` files a request card on the other
  board, and the asking card waits on it. The request is shared with the asking board: people there can read it and comment on it,
  and nothing else. It is not work until a person on the receiving team accepts it (it is a choice in their inbox: accept,
  decline with a reason, or later); until then no agent is handed it. When it is done the asking card's blocker is closed, the hand-in
  note reaches the asking team's agent in its context pack, and the asking card is offered again; when it is declined, the
  reason lands on the asking card as a question for its team.

* **The portfolio.** One read for everyone who looks across teams: for each board and team, what is open, in progress, waiting
  for review, the decisions waiting and how long the oldest has waited, requests in and out, what waits on another team, and what
  closed in the last week, and the open dependencies between boards. A person sees only the boards they see.

Plain sqlite given the database path, like task_inbox. Every function takes the person as people.who() gives it; None is the
operator (a shared Hive token, the desk), who sees everything.
"""
from __future__ import annotations

import json
import re
import sqlite3
import statistics
import time
from typing import Any, Iterable, Mapping

from . import board_settings, boards, people

NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])")
MAX_TITLE = 80
MAX_MEMBERS = 500
OPEN = ("todo", "in-progress", "needs-review")
WAITING, ACCEPTED, DECLINED = "waiting", "accepted", "declined"
DAY = 86400.0


class Refused(Exception):
    """The caller's role does not allow this (403)."""


class Conflict(Exception):
    """A team of that name exists already, or the change cannot be made as asked (409)."""


def key(name: str) -> str:
    return f"team:{name}"


def _who(person: Mapping[str, Any] | None) -> dict[str, Any]:
    return dict(person) if person else {"role": people.ADMIN, "projects": None, "login": "", "name": "the host"}


def _by(who: Mapping[str, Any]) -> str:
    return who.get("login") or "host"


def check_name(name: str) -> str:
    name = str(name or "").strip().lower()
    if not NAME_RE.fullmatch(name):
        raise ValueError("A team's short name is 1 to 40 lowercase letters, digits or hyphens, starting and ending with a letter or digit.")
    return name


def _names(value: Any, field: str) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        value = [v for v in re.split(r"[,\s]+", value) if v]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{field} is a list of names.")
    return list(dict.fromkeys(v.strip().lower() for v in value if v.strip()))


def _registry(db_path: str) -> dict[str, dict[str, Any]]:
    conn = board_settings._db(db_path)
    try:
        rows = conn.execute("SELECT key, value FROM board_settings WHERE key LIKE 'team:%'").fetchall()
    finally:
        conn.close()
    out = {}
    for k, v in rows:
        try:
            entry = json.loads(v)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out[k.split(":", 1)[1]] = entry
    return out


def get(db_path: str, name: str) -> dict[str, Any] | None:
    entry = board_settings.get(db_path, key(name))
    return entry if isinstance(entry, dict) else None


def _board_names(db_path: str) -> set[str]:
    return {b["name"] for b in boards.list_boards(db_path, None, archived=True)}


def _everyone(db_path: str) -> dict[str, dict[str, Any]]:
    try:
        return {p["login"]: p for p in people.list_people(db_path)}
    except Exception:
        return {}


def is_lead(team: Mapping[str, Any], who: Mapping[str, Any]) -> bool:
    return bool(who.get("login")) and who.get("login") in (team.get("leads") or []) and people.can(who, "edit")


def may_manage_members(team: Mapping[str, Any], who: Mapping[str, Any]) -> bool:
    return who.get("role") == people.ADMIN or is_lead(team, who)


def _visible(team: Mapping[str, Any], who: Mapping[str, Any]) -> bool:
    if who.get("projects") is None:
        return True
    return who.get("login") in (team.get("members") or []) or any(people.sees(who, b) for b in team.get("boards") or [])


def _view(db_path: str, team: Mapping[str, Any], who: Mapping[str, Any], everyone: Mapping[str, Any]) -> dict[str, Any]:
    members = [{"login": lg, "name": (everyone.get(lg) or {}).get("name") or lg, "role": (everyone.get(lg) or {}).get("role"),
                "lead": lg in (team.get("leads") or [])} for lg in team.get("members") or []]
    manage = may_manage_members(team, who)
    if not manage:
        for m in members:
            m["login"] = ""
    return {"name": team["name"], "title": team.get("title") or team["name"], "description": team.get("description") or "",
            "boards": [b for b in team.get("boards") or [] if people.sees(who, b)], "members": members,
            "is_member": bool(who.get("login")) and who.get("login") in (team.get("members") or []),
            "can_manage_members": manage, "can_change": who.get("role") == people.ADMIN,
            "created_by": team.get("created_by") or "", "created_at": team.get("created_at")}


def list_teams(db_path: str, person: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """The teams this person can see: a team they are on, or one with a board they see (admins and the operator: every team)."""
    who, everyone = _who(person), _everyone(db_path)
    return [_view(db_path, t, who, everyone) for _, t in sorted(_registry(db_path).items()) if _visible(t, who)]


def team_view(db_path: str, person: Mapping[str, Any] | None, name: str) -> dict[str, Any]:
    who = _who(person)
    team = get(db_path, name)
    if team is None or not _visible(team, who):
        raise KeyError(name)
    return _view(db_path, team, who, _everyone(db_path))


def _sync(db_path: str, before: Mapping[str, Any] | None, after: Mapping[str, Any]) -> None:
    """Give every member the team's boards, and take from each person who lost a board through this team the boards no other
    team of theirs still gives. People who see every board are never changed."""
    from .boards import _give, _take
    old_members, new_members = set((before or {}).get("members") or []), set(after.get("members") or [])
    old_boards, new_boards = set((before or {}).get("boards") or []), set(after.get("boards") or [])
    for login in new_members:
        for b in new_boards:
            _give(db_path, login, b)
    others = [t for n, t in _registry(db_path).items() if n != after["name"]]
    for login in old_members | new_members:
        lost = (old_boards - new_boards) if login in new_members else old_boards
        for b in lost:
            if not any(login in (t.get("members") or []) and b in (t.get("boards") or []) for t in others):
                _take(db_path, login, b)


def create_team(db_path: str, person: Mapping[str, Any] | None, title: str, name: str | None = None, description: str = "",
                boards_: Any = None, members: Any = None, leads: Any = None) -> dict[str, Any]:
    """Make a team (admins). Its boards must exist; its members and leads must be on the People page; a lead is a member."""
    who = _who(person)
    if who.get("role") != people.ADMIN:
        raise Refused("Only an admin makes a team. Ask one, or ask the team's lead to add you to theirs.")
    title = " ".join(str(title or "").split())[:MAX_TITLE]
    if not title:
        raise ValueError("A team needs a title.")
    name = check_name(name if name else boards.slug(title))
    if get(db_path, name) is not None:
        raise Conflict(f"There is a team called {name} already.")
    team = {"name": name, "title": title, "description": " ".join(str(description or "").split())[:280], "boards": [],
            "members": [], "leads": [], "created_by": _by(who), "created_at": time.time()}
    team = _apply(db_path, team, add_boards=boards_, add_members=members, add_leads=leads)
    board_settings.put(db_path, key(name), team, _by(who))
    _sync(db_path, None, team)
    return team_view(db_path, who, name)


def _apply(db_path: str, team: dict[str, Any], add_boards: Any = None, remove_boards: Any = None, add_members: Any = None,
           remove_members: Any = None, add_leads: Any = None, remove_leads: Any = None) -> dict[str, Any]:
    team = {**team}
    add_b, rem_b = _names(add_boards, "boards"), _names(remove_boards, "boards")
    add_m, rem_m = _names(add_members, "members"), _names(remove_members, "members")
    add_l, rem_l = _names(add_leads, "leads"), _names(remove_leads, "leads")
    known = _board_names(db_path)
    missing = [b for b in add_b if b not in known]
    if missing:
        raise ValueError(f"No board called {', '.join(missing)}: make the board first (Settings › Boards, or POST /api/boards).")
    everyone = _everyone(db_path)
    unknown = [lg for lg in add_m + add_l if lg not in everyone]
    if unknown:
        raise ValueError(f"Not on the People page: {', '.join(unknown)}. An admin invites new people there first.")
    team["boards"] = [b for b in dict.fromkeys([*team["boards"], *add_b]) if b not in rem_b]
    team["members"] = [m for m in dict.fromkeys([*team["members"], *add_m, *add_l]) if m not in rem_m]
    team["leads"] = [lg for lg in dict.fromkeys([*team["leads"], *add_l]) if lg not in rem_l and lg in team["members"]]
    if len(team["members"]) > MAX_MEMBERS:
        raise ValueError(f"A team has at most {MAX_MEMBERS} members.")
    return team


def change_team(db_path: str, person: Mapping[str, Any] | None, name: str, title: str | None = None, description: str | None = None,
                add_boards: Any = None, remove_boards: Any = None, add_members: Any = None, remove_members: Any = None,
                add_leads: Any = None, remove_leads: Any = None) -> dict[str, Any]:
    """Change a team. Boards, title and leads: admins. Members: admins and the team's leads. Takes effect on each person's next
    request, because it changes the boards they see."""
    who = _who(person)
    before = get(db_path, name)
    if before is None or not _visible(before, who):
        raise KeyError(name)
    admin = who.get("role") == people.ADMIN
    if any(v not in (None, "", []) for v in (add_boards, remove_boards, add_leads, remove_leads, title, description)) and not admin:
        raise Refused("Only an admin changes a team's boards, title or leads.")
    if any(v not in (None, "", []) for v in (add_members, remove_members)) and not may_manage_members(before, who):
        raise Refused("Only an admin or one of the team's leads changes who is on it.")
    after = _apply(db_path, before, add_boards, remove_boards, add_members, remove_members, add_leads, remove_leads)
    if title is not None:
        after["title"] = " ".join(str(title).split())[:MAX_TITLE] or after["title"]
    if description is not None:
        after["description"] = " ".join(str(description).split())[:280]
    board_settings.put(db_path, key(name), after, _by(who))
    _sync(db_path, before, after)
    return team_view(db_path, who, name)


def delete_team(db_path: str, person: Mapping[str, Any] | None, name: str) -> bool:
    """Remove a team (admins). Its members lose the boards no other team of theirs gives; the boards and their cards stay."""
    who = _who(person)
    if who.get("role") != people.ADMIN:
        raise Refused("Only an admin removes a team.")
    before = get(db_path, name)
    if before is None:
        return False
    conn = board_settings._db(db_path)
    try:
        conn.execute("DELETE FROM board_settings WHERE key = ?", (key(name),))
        conn.commit()
    finally:
        conn.close()
    _sync(db_path, before, {**before, "members": [], "boards": []})
    return True


def teams_of_board(db_path: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for name, t in sorted(_registry(db_path).items()):
        for b in t.get("boards") or []:
            out.setdefault(b, []).append(name)
    return out


# ── Requests between teams ───────────────────────────────────────────────────────────────────────────────────────

def shared_boards(meta: Mapping[str, Any] | None) -> list[str]:
    v = (meta or {}).get("shared_with")
    return [b for b in v if isinstance(b, str)] if isinstance(v, list) else []


def sees_card(person: Mapping[str, Any] | None, meta: Mapping[str, Any] | None) -> bool:
    """May this person read this card: its board is theirs, or it is a request shared with one of their boards."""
    if person is None:
        return True
    return people.sees(person, (meta or {}).get("project")) or any(people.sees(person, b) for b in shared_boards(meta))


def works_card(person: Mapping[str, Any] | None, meta: Mapping[str, Any] | None) -> bool:
    """May this person work this card (edit, claim, close): only on their own boards. A shared request is read and commented on."""
    return person is None or people.sees(person, (meta or {}).get("project"))


def update_problem(meta: Mapping[str, Any] | None, status: Any = None, new_meta: Mapping[str, Any] | None = None) -> str | None:
    """Why this edit of a card is refused, or None. A request is triaged (accept or decline), never edited into another state,
    and one nobody accepted is not worked or closed: otherwise a token could skip the person who triages, and the asking card
    would be told "delivered" for work nobody took on."""
    meta = meta or {}
    if isinstance(meta.get("request"), dict) and new_meta and "request" in new_meta:
        return "A request changes state through accept or decline (POST /api/tasks/{id}/act, or the inbox), not by editing it."
    if is_waiting_request(meta) and status in ("in-progress", "needs-review", "done"):
        return (f"This is a request from {meta['request'].get('from_board')} that nobody here has accepted yet: a person accepts "
                "it in the inbox (or declines it with a reason) first.")
    return None


def is_waiting_request(meta: Mapping[str, Any] | None) -> bool:
    r = (meta or {}).get("request")
    return isinstance(r, dict) and r.get("state") == WAITING


def request_problem(db_path: str, from_card: Mapping[str, Any], to_board: str, title: str, description: str) -> str | None:
    """Why this request cannot be filed, in a sentence for the caller; None when it can."""
    to_board = str(to_board or "").strip().lower()
    here = (from_card.get("metadata") or {}).get("project")
    if from_card.get("status") in ("done", "rejected"):
        return "That card is closed: a closed card waits on nothing."
    if not to_board:
        return "Say which board to ask: board=<its short name>."
    if to_board == here:
        return "That is this card's own board: file a card there and block on it (metadata.blocked_by)."
    known = {b["name"]: b for b in boards.list_boards(db_path, None, archived=True)}
    if to_board not in known:
        return f"No board called {to_board}. GET /api/request-boards lists the boards you may ask."
    if known[to_board].get("archived"):
        return f"{to_board} is archived: it takes no requests."
    entry = boards.get(db_path, to_board) or {}
    if entry.get("requests") == "closed":
        return f"{to_board} does not take requests from other boards. Ask its team in person."
    if not " ".join(str(title or "").split()):
        return "A request needs a title: what you need from them, in a line."
    if not re.search(r"\*\*accept|^accept\b", str(description or ""), re.I | re.M):
        return "A request needs an **Accept.** line in its description: how their team, and yours, will know it is done."
    return None


def request_metadata(from_card: Mapping[str, Any], to_board: str, by: str, now: float | None = None) -> dict[str, Any]:
    here = (from_card.get("metadata") or {}).get("project")
    return {"project": to_board, "badge": "request", "shared_with": [here] if here else [],
            "request": {"from_board": here, "from_card": from_card["id"], "from_title": str(from_card.get("title") or "")[:160],
                        "by": by, "at": now or time.time(), "state": WAITING},
            "created_by": by}


def request_description(from_card: Mapping[str, Any], description: str, by: str) -> str:
    here = (from_card.get("metadata") or {}).get("project")
    return (f"{description.strip()}\n\n**Asked by** {by} for {here} ({from_card['id'][:8]}: {str(from_card.get('title') or '')[:120]}). "
            "That card waits for this one. Accept it to make it work for your team's agents, or decline it with a reason.")


def request_targets(db_path: str, person: Mapping[str, Any] | None, exclude: str = "") -> list[dict[str, Any]]:
    """Where this person may ask for work: every open board that belongs to a team, with its title and its team's. Only names and
    titles: a board's cards stay its team's. A board that is in no team, or whose team closed requests, is not listed (it can
    still be asked by name, unless it is closed)."""
    from .boards import _registry as _boards_registry
    reg = _boards_registry(db_path)
    out: dict[str, dict[str, Any]] = {}
    for _, t in sorted(_registry(db_path).items()):
        for b in t.get("boards") or []:
            entry = reg.get(b) or {}
            if b == exclude or entry.get("archived") or entry.get("requests") == "closed" or b in out:
                continue
            out[b] = {"name": b, "title": entry.get("title") or b, "team": t.get("title") or t["name"],
                      "yours": people.sees(_who(person), b) if person is not None else True}
    return list(out.values())


def ask(db_path: str, task_id: str, board: str, title: str, description: str, priority: int, by: str) -> dict[str, Any]:
    """The board's way to ask (the Hive's /ask route does the same through its write queue): file the request card on the other
    board, make this card wait on it, note it here. Raises ValueError with a sentence. Returns {request, waiting}."""
    from . import task_notes, task_ops
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        task = task_ops.get(conn, task_id)
        if task is None:
            raise KeyError(task_id)
        board = str(board or "").strip().lower()
        title = " ".join(str(title or "").split())[:200]
        problem = request_problem(db_path, task, board, title, str(description or ""))
        if problem:
            raise ValueError(problem)
        rid = task_ops.add(conn, title, request_description(task, str(description), by), int(priority), request_metadata(task, board, by))
        meta = task.get("metadata") or {}
        task_ops.update(conn, task["id"], metadata={"blocked_by": [*(meta.get("blocked_by") or []), rid]}, editor=by)
        conn.commit()
        made = task_ops.get(conn, rid)
    finally:
        conn.close()
    task_notes.add(db_path, task["id"], f"**Asked {board}** for {rid[:8]} ({title[:120]}). This card waits until they finish it.", by, "note")
    return {"request": made, "waiting": task["id"]}


def triage(db_path: str, task_id: str, accept: bool, text: str, by: str) -> dict[str, Any]:
    """A person on the receiving team accepts a waiting request (it becomes work) or declines it (it is closed with the reason,
    and the asking card gets the reason as a question for its team). Raises ValueError with a sentence."""
    from . import task_events, task_notes
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        row = conn.execute("SELECT status, metadata_json, title FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            raise ValueError("no such task")
        status, meta, title = row[0], json.loads(row[1] or "{}"), row[2]
        req = meta.get("request") if isinstance(meta.get("request"), dict) else None
        if not req:
            raise ValueError("this card is not a request from another board")
        if req.get("state") != WAITING:
            raise ValueError(f"this request was {req.get('state')} already")
        if not accept and not str(text or "").strip():
            raise ValueError("say why you decline it: the asking team reads it")
        now = time.time()
        req = {**req, "state": ACCEPTED if accept else DECLINED, "triaged_by": by, "triaged_at": now,
               **({"reason": str(text).strip()[:500]} if not accept else {})}
        meta["request"] = req
        new_status = status if accept else "rejected"
        if not accept:
            meta["trashed"] = {"by": by, "at": now, "from": status, "reason": str(text).strip()[:500]}
        conn.execute("UPDATE tasks SET status = ?, metadata_json = ?, updated_at = ? WHERE id = ?", (new_status, json.dumps(meta), now, task_id))
        task_events.record(conn, "request.accept" if accept else "request.decline", task_id, by, {"text": str(text or "")[:200]}, at=now)
        conn.commit()
    finally:
        conn.close()
    here = meta.get("project")
    if accept:
        task_notes.add(db_path, task_id, "**Request accepted.** It is work for this team's agents now." + (f"\n\n{text}" if text else ""), by, "note")
        _tell(db_path, req.get("from_card"), f"**{here} accepted the request** {task_id[:8]} ({title[:120]}). This card waits until "
                                             "they finish it; their hand-in note will be in its context pack.", by, "note")
    else:
        task_notes.add(db_path, task_id, f"**Request declined.**\n\n{text}", by, "note")
        _tell(db_path, req.get("from_card"), f"**{here} declined the request** {task_id[:8]} ({title[:120]}): {str(text).strip()[:400]}\n\n"
                                             "What now: change the plan here, ask again with more detail, or ask someone on that team?",
              by, "question")
    return {"request": req, "status": new_status}


def on_closed(db_path: str, task: Mapping[str, Any], by: str = "") -> None:
    """A request was finished: say so on the asking card, which is offered to its agents again once nothing else holds it."""
    meta = task.get("metadata") or {}
    req = meta.get("request") if isinstance(meta.get("request"), dict) else None
    if not req or task.get("status") != "done" or req.get("delivered"):
        return
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        row = conn.execute("SELECT metadata_json, title FROM tasks WHERE id = ?", (task["id"],)).fetchone()
        if row:
            task = {**task, "title": task.get("title") or row[1]}
            m = json.loads(row[0] or "{}")
            if isinstance(m.get("request"), dict):
                m["request"] = {**m["request"], "delivered": time.time()}
                conn.execute("UPDATE tasks SET metadata_json = ? WHERE id = ?", (json.dumps(m), task["id"]))
                conn.commit()
    finally:
        conn.close()
    _tell(db_path, req.get("from_card"), f"**{meta.get('project')} delivered** {str(task['id'])[:8]} ({str(task.get('title') or '')[:120]}). "
                                         "Its hand-in note is in this card's context pack.", by or "the board", "note")


def _tell(db_path: str, card_id: Any, body: str, by: str, kind: str) -> None:
    from . import task_notes
    if not card_id:
        return
    try:
        task_notes.add(db_path, str(card_id), body, by, kind)
    except Exception:   # the asking card is gone: nothing to tell
        pass


def blocker_faces(db_path: str, person: Mapping[str, Any] | None, ids: Iterable[Any]) -> list[dict[str, Any]]:
    """What a person may know about the cards a card waits on: id, board and status always (so they know it waits, and on whom);
    the title only when they may read that card."""
    ids = [str(i) for i in ids if isinstance(i, str)]
    if not ids:
        return []
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        out = []
        for i in ids:
            row = conn.execute("SELECT id, title, status, metadata_json FROM tasks WHERE id = ? OR id LIKE ? LIMIT 2",
                               (i, i.replace("%", "").replace("_", "") + "%")).fetchall()
            if len(row) != 1:
                out.append({"id": i, "board": None, "status": "missing", "title": None, "visible": False})
                continue
            cid, title, status, raw = row[0]
            try:
                meta = json.loads(raw or "{}")
            except ValueError:
                meta = {}
            visible = sees_card(person, meta)
            out.append({"id": cid, "board": meta.get("project"), "status": status, "visible": visible,
                        "title": title if visible else None,
                        "request": (meta.get("request") or {}).get("state") if isinstance(meta.get("request"), dict) else None})
        return out
    finally:
        conn.close()


def check_blockers(db_path: str, person: Mapping[str, Any] | None, new_ids: Iterable[Any]) -> str | None:
    """Why these new blockers are refused, or None. For a person (a personal token) each must be a card that exists and that they may
    read (their board, or a request shared with it): waiting on another team's work goes through a request, never a bare id. The
    operator is not checked, as before: imports carry ids of cards still to come, and `lint` reports the ones that never do."""
    if not person:
        return None
    faces = blocker_faces(db_path, person, list(new_ids))
    gone = [f["id"] for f in faces if f["status"] == "missing"]
    if gone:
        return f"No card {', '.join(g[:8] for g in gone)}: metadata.blocked_by names cards that exist."
    hidden = [f for f in faces if not f["visible"]]
    if hidden:
        return ("A card can wait only on cards you can open. To wait on another team's work, ask them: "
                "POST /api/tasks/<this card>/ask {board, title, description with an Accept line}.")
    return None


# ── The portfolio ────────────────────────────────────────────────────────────────────────────────────────────────

def portfolio(db_path: str, person: Mapping[str, Any] | None = None, now: float | None = None) -> dict[str, Any]:
    """Every board and team this person sees, side by side, and the open dependencies between boards."""
    now = time.time() if now is None else now
    who = _who(person)
    seen = [b for b in boards.list_boards(db_path, who) if not b.get("archived")]
    names = {b["name"] for b in seen}
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        rows = conn.execute("SELECT id, status, created_at, updated_at, metadata_json, title FROM tasks").fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    cards: dict[str, dict[str, Any]] = {}
    for cid, status, created, updated, raw, title in rows:
        try:
            meta = json.loads(raw or "{}")
        except ValueError:
            meta = {}
        if isinstance(meta, dict):
            cards[cid] = {"id": cid, "status": status, "created": created or 0, "updated": updated or created or 0, "meta": meta, "title": title}
    stats = {n: {"open": 0, "todo": 0, "in_progress": 0, "needs_review": 0, "decisions": 0, "oldest_decision_hours": None,
                 "requests_waiting": 0, "requests_in": 0, "requests_out": 0, "waits_on_other_boards": 0, "closed_7d": 0,
                 "decision_waits": []} for n in names}
    links: dict[tuple[str, str], int] = {}
    asks: list[dict[str, Any]] = []
    for c in cards.values():
        m, b = c["meta"], c["meta"].get("project")
        req = m.get("request") if isinstance(m.get("request"), dict) else None
        if req and (b in names or req.get("from_board") in names) and (c["status"] in OPEN or c["updated"] > now - 7 * DAY):
            # a request either side can read (the asking side reads the card it asked for): what it is and where it stands
            asks.append({"id": c["id"], "title": c["title"], "to_board": b, "from_board": req.get("from_board"),
                         "from_card": req.get("from_card") if req.get("from_board") in names else None,
                         "state": "done" if c["status"] == "done" else req.get("state"), "status": c["status"],
                         "asked_by": req.get("by"), "age_hours": round(max(0.0, now - float(req.get("at") or c["created"])) / 3600, 1),
                         "reason": req.get("reason") if req.get("state") == DECLINED else None,
                         "incoming": b in names, "outgoing": req.get("from_board") in names})
        if b not in stats:
            continue
        s = stats[b]
        if c["status"] == "done" and c["updated"] > now - 7 * DAY:
            s["closed_7d"] += 1
        if c["status"] == "done" and isinstance(m.get("decision"), dict) and m["decision"].get("at") and c["updated"] > now - 14 * DAY:
            s["decision_waits"].append(max(0.0, float(m["decision"]["at"]) - float(c["created"])) / 3600)
        if c["status"] not in OPEN:
            continue
        s["open"] += 1
        s[{"todo": "todo", "in-progress": "in_progress", "needs-review": "needs_review"}[c["status"]]] += 1
        if m.get("kind") == "decide" or str(c["title"] or "").startswith("DECIDE"):
            s["decisions"] += 1
            age = (now - float(c["created"])) / 3600
            s["oldest_decision_hours"] = round(max(age, s["oldest_decision_hours"] or 0), 1)
        req = m.get("request") if isinstance(m.get("request"), dict) else None
        if req:
            s["requests_in"] += 1
            if req.get("state") == WAITING:
                s["requests_waiting"] += 1
            if req.get("from_board") in stats:
                stats[req["from_board"]]["requests_out"] += 1
        other = set()
        for dep in m.get("blocked_by") or []:
            d = cards.get(dep) if isinstance(dep, str) else None
            if d and d["status"] in OPEN and d["meta"].get("project") not in (b, None):
                other.add(d["meta"]["project"])
        if other:
            s["waits_on_other_boards"] += 1
            for o in other:
                if o in names:
                    links[(b, o)] = links.get((b, o), 0) + 1
    for s in stats.values():
        waits = s.pop("decision_waits")
        s["median_decision_hours_14d"] = round(statistics.median(waits), 1) if waits else None
    board_teams = teams_of_board(db_path)
    out_boards = [{"name": b["name"], "title": b["title"], "teams": board_teams.get(b["name"], []), **stats[b["name"]]} for b in seen]
    out_teams = []
    for t in list_teams(db_path, who):
        own = [stats[b] for b in t["boards"] if b in stats]
        total = {k: sum(x[k] for x in own) for k in ("open", "todo", "in_progress", "needs_review", "decisions", "requests_waiting",
                                                       "requests_in", "requests_out", "waits_on_other_boards", "closed_7d")}
        oldest = [x["oldest_decision_hours"] for x in own if x["oldest_decision_hours"] is not None]
        total["oldest_decision_hours"] = max(oldest) if oldest else None
        out_teams.append({"name": t["name"], "title": t["title"], "boards": t["boards"], "members": len(t["members"]), **total})
    return {"teams": out_teams, "boards": out_boards,
            "dependencies": [{"from": a, "to": z, "open": n} for (a, z), n in sorted(links.items(), key=lambda kv: -kv[1])],
            "requests": sorted(asks, key=lambda r: ({"waiting": 0, "accepted": 1}.get(r["state"], 2), -r["age_hours"])),
            "at": now}
