"""Boards a person creates: a name, a title and a line about it, before the board has a single card.

A board in the data is still the ``project`` on a card. This module adds a small registry next to the cards (board_settings,
key ``board:<name>``) so a board can exist with no cards, carry a title and a description, and say who made it. Listing the
boards is the registry together with every project that has cards, so a board that only exists through its cards keeps
working exactly as before.

Who may do what:

* **create**: anyone who may edit cards (maintainer, admin; the host on a desk). A creator whose boards are a list gets the new
  board added to it, so they see what they made. An admin may also name people who see it (``share_with``: logins, or "*" for
  everyone on the People page).
* **change** (title, description, archived): the person who created it, or an admin.
* **manage** (share it with people already on the People page, take them off it, set its links): the same people as *change*,
  its creator while they may edit, and admins. Inviting someone new, roles and "every board" stay on the People page (admins).
* **delete**: nobody. Archiving takes a board out of the picker; its cards stay where they are, and so does who sees it.

Who sees a board (``access``) is answered from the board's side: the people it is shared with, the people who see every board,
the owners the server names (TR_BOARD_OWNERS) and the desk, each with why. There are no per-board roles: a person's role is the
same on every board they see (docs/SECURITY-MODEL.md says why).

Every function takes the person as people.who() gives it; ``None`` is the operator (a shared Hive token, the desk).
"""
from __future__ import annotations

import re
import time
from typing import Any, Mapping

from . import board_settings, people

NAME_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])")
MAX_TITLE = 80
MAX_DESCRIPTION = 280


class Refused(Exception):
    """The caller's role does not allow this (403)."""


class Conflict(Exception):
    """A board of that name exists already, or a change that the People page must make instead (409)."""


def key(name: str) -> str:
    return f"board:{name}"


def slug(title: str) -> str:
    """A board name from a title: lower case, letters, digits and hyphens, at most 40 characters."""
    s = re.sub(r"['\u2019]", "", (title or "").lower())          # "Mo's board" is mos-board
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s[:40].strip("-")


def check_name(name: str) -> str:
    name = (name or "").strip()
    if not NAME_RE.fullmatch(name):
        raise ValueError("A board's short name is 2 to 40 lower-case letters, digits or hyphens, and starts and ends with a letter or digit.")
    return name


def _line(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _who(person: Mapping[str, Any] | None) -> dict[str, Any]:
    return dict(person) if person else {"name": "host", "login": "", "role": people.ADMIN, "projects": None}


def _by(person: Mapping[str, Any]) -> str:
    return person.get("login") or ("host" if person.get("role") == people.ADMIN else person.get("name") or "")


def get(db_path: str, name: str) -> dict[str, Any] | None:
    """The registry entry of one board, or None."""
    entry = board_settings.get(db_path, key(name))
    return entry if isinstance(entry, dict) else None


def _card_counts(db_path: str) -> dict[str, int]:
    import sqlite3

    from . import task_ops
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        return {p["name"]: p["count"] for p in task_ops.projects(conn)}
    except sqlite3.Error:
        return {}                     # a board with no task table yet has no cards
    finally:
        conn.close()


def _registry(db_path: str) -> dict[str, dict[str, Any]]:
    conn = board_settings._db(db_path)
    try:
        rows = conn.execute("SELECT key, value FROM board_settings WHERE key LIKE 'board:%'").fetchall()
    finally:
        conn.close()
    import json
    return {k.split(":", 1)[1]: json.loads(v) for k, v in rows}


def list_boards(db_path: str, person: Mapping[str, Any] | None = None, archived: bool = False) -> list[dict[str, Any]]:
    """Every board this person sees: the registry and every project that has cards, with how many cards. Archived boards
    only with ``archived=True`` (each says ``archived``)."""
    who = _who(person)
    reg, counts = _registry(db_path), _card_counts(db_path)
    everyone = _people_safe(db_path)
    owners = people.settings()["owners"] - {p["login"] for p in everyone}
    out = []
    for name in sorted(set(reg) | set(counts)):
        if not people.sees(who, name):
            continue
        entry = reg.get(name) or {}
        board = {"name": name, "title": entry.get("title") or name, "description": entry.get("description") or "",
                 "created_by": entry.get("created_by") or "", "created_at": entry.get("created_at"),
                 "archived": bool(entry.get("archived")), "count": counts.get(name, 0), "registered": name in reg,
                 "requests": "closed" if entry.get("requests") == "closed" else "open"}
        board["can_change"] = board["can_manage"] = may_change(who, board)
        seen_by = {p["login"] for p in everyone if people.sees(p, name)} | owners
        board["audience"] = {"count": len(seen_by), "only_you": not (seen_by - {who.get("login") or ""})}
        if board["archived"] and not archived:
            continue
        out.append(board)
    return out


def _people_safe(db_path: str) -> list[dict[str, Any]]:
    try:
        return people.list_people(db_path)
    except Exception:
        return []


def may_create(person: Mapping[str, Any] | None) -> bool:
    return people.can(_who(person), "edit")


def may_change(person: Mapping[str, Any] | None, board: Mapping[str, Any]) -> bool:
    who = _who(person)
    if who.get("role") == people.ADMIN:
        return True
    return people.can(who, "edit") and bool(board.get("created_by")) and board.get("created_by") == _by(who)


def create(db_path: str, person: Mapping[str, Any] | None, title: str, name: str | None = None, description: str = "",
           share_with: Any = None) -> dict[str, Any]:
    """Make a board. Raises Refused, ValueError (bad input, a sentence for the person) or Conflict."""
    who = _who(person)
    if not may_create(who):
        raise Refused(people.REFUSAL)
    title = _line(title, MAX_TITLE)
    if not title:
        raise ValueError("A board needs a title.")
    description = " ".join(str(description or "").split())
    if len(description) > MAX_DESCRIPTION:
        raise ValueError(f"A board's description is at most {MAX_DESCRIPTION} characters.")
    name = check_name(name if name else slug(title))
    if get(db_path, name) is not None or name in _card_counts(db_path):
        raise Conflict(f"There is a board called {name} already: pick another short name.")
    if who.get("role") != people.ADMIN and _promised(db_path, name, who):
        # Someone else was already given a board of this name (by an admin, or the server's guest list): a new board must not
        # quietly become visible to them. An admin, who gave it, may still create it.
        raise Conflict(f"The name {name} is already given to other people: pick another short name.")
    logins = _share_list(db_path, who, share_with)
    board = {"name": name, "title": title, "description": description, "created_by": _by(who), "created_at": time.time(),
             "archived": False}
    board_settings.put(db_path, key(name), board, _by(who))
    # The creator sees what they made; the people an admin named see it too.
    mine = [who["login"]] if who.get("login") and who.get("projects") is not None else []
    for login in dict.fromkeys(mine + logins):
        _give(db_path, login, name)
    return {**board, "count": 0, "registered": True, "can_change": True, "shared_with": logins}


def _promised(db_path: str, name: str, who: Mapping[str, Any]) -> bool:
    if name in people.settings()["guest_projects"]:
        return True
    return any(p["projects"] is not None and name in p["projects"] and p["login"] != who.get("login") for p in _people_safe(db_path))


def _share_list(db_path: str, who: Mapping[str, Any], share_with: Any) -> list[str]:
    if share_with in (None, "", []):
        return []
    if who.get("role") != people.ADMIN:
        raise Refused("Only an admin chooses who else sees a new board. Create it, then ask an admin to share it.")
    everyone = {p["login"]: p for p in people.list_people(db_path)}
    if share_with == "*":
        return sorted(everyone)
    if isinstance(share_with, str):
        share_with = [s for s in re.split(r"[,\s]+", share_with) if s]
    if not isinstance(share_with, list) or not all(isinstance(s, str) for s in share_with):
        raise ValueError("share_with is a list of logins from the People page, or \"*\" for everyone on it.")
    logins = [s.strip().lower() for s in share_with if s.strip()]
    unknown = [s for s in logins if s not in everyone]
    if unknown:
        raise ValueError(f"Not on the People page: {', '.join(unknown)}.")
    return logins


def _give(db_path: str, login: str, name: str) -> bool:
    person = people.by_login(db_path, login)
    if not person or person["projects"] is None or name in person["projects"]:
        return False
    people.update_person(db_path, login, projects=[*person["projects"], name])
    return True


def _take(db_path: str, login: str, name: str) -> bool:
    person = people.by_login(db_path, login)
    if not person or person["projects"] is None or name not in person["projects"]:
        return False
    people.update_person(db_path, login, projects=[p for p in person["projects"] if p != name])
    return True


# ── who sees a board, from the board's side ─────────────────────────────────────────────────────────────────────────
_RANK = {people.ADMIN: 0, people.MAINTAINER: 1, people.GUEST: 2, people.VIEWER: 3}
WHY = {"shared": "Shared with this board", "every_board": "Sees every board", "owner": "An owner named by the server (TR_BOARD_OWNERS)",
       "host": "The host, at this computer"}


def _seen(db_path: str, who: Mapping[str, Any], name: str) -> dict[str, Any]:
    board = next((b for b in list_boards(db_path, who, archived=True) if b["name"] == name), None)
    if board is None:
        raise KeyError(name)
    return board


def access(db_path: str, person: Mapping[str, Any] | None, name: str) -> dict[str, Any]:
    """Who sees this board, and why. KeyError: no such board, or not one this person sees. Logins and the people who could be
    added are shown only to the board's managers."""
    who = _who(person)
    board = _seen(db_path, who, name)
    manage = may_change(who, board)
    me = who.get("login") or ""
    me_host = not me and who.get("role") == people.ADMIN
    s = people.settings()
    everyone = _people_safe(db_path)
    rows: list[dict[str, Any]] = []
    for p in everyone:
        if not people.sees(p, name):
            continue
        via = "every_board" if p["projects"] is None else "shared"
        mine = bool(me) and p["login"] == me
        rows.append({"login": p["login"], "name": p["name"], "role": p["role"], "via": via, "is_you": mine,
                     "removable": manage and via == "shared" and (not mine or who.get("role") == people.ADMIN)})
    listed = {p["login"] for p in everyone}
    for login in sorted(s["owners"] - listed):
        rows.append({"login": login, "name": login.split("@")[0], "role": people.ADMIN, "via": "owner", "is_you": login == me,
                     "removable": False})
    if not s["server"]:
        rows.append({"login": "", "name": s["desk_name"], "role": people.ADMIN, "via": "host", "is_you": me_host, "removable": False})
    creator = board.get("created_by") or ""
    for r in rows:
        r["role_name"] = people.role_name(r["role"])
        r["why"] = WHY[r["via"]]
        r["is_creator"] = bool(creator) and (r["login"] == creator or (r["via"] == "host" and creator == "host"))
        if not manage:
            r["login"] = ""
    rows.sort(key=lambda r: (not r["is_you"], r["via"] == "host", _RANK.get(r["role"], 9), r["name"].lower()))
    candidates = ([{"login": p["login"], "name": p["name"], "role": p["role"], "role_name": people.role_name(p["role"])}
                   for p in everyone if not people.sees(p, name)] if manage else [])
    others = [r for r in rows if r["via"] != "host" and not r["is_you"]]
    return {"board": {k: board.get(k) for k in ("name", "title", "created_by", "archived")}, "can_manage": manage,
            "can_invite": people.can(who, "people"), "only_you": not others, "network_guests": name in s["guest_projects"],
            "people": rows, "candidates": candidates}


def _logins(value: Any, field: str) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        value = [v for v in re.split(r"[,\s]+", value) if v]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{field} is a list of logins from the People page.")
    return list(dict.fromkeys(v.strip().lower() for v in value if v.strip()))


def set_access(db_path: str, person: Mapping[str, Any] | None, name: str, add: Any = None, remove: Any = None,
               exactly: Any = None) -> dict[str, Any]:
    """Share a board with people already on the People page, or take them off it. ``exactly`` (a list) makes the people the board
    is *shared* with exactly that list; people who see every board are never changed here. Raises KeyError (404), Refused (403),
    ValueError (422) or Conflict (409). Takes effect on the person's next request."""
    who = _who(person)
    board = _seen(db_path, who, name)
    if not may_change(who, board):
        raise Refused("Only the person who created this board, or an admin, shares it.")
    everyone = {p["login"]: p for p in _people_safe(db_path)}
    add_l, remove_l = _logins(add, "add"), _logins(remove, "remove")
    if exactly is not None:
        want = _logins(exactly, "people")
        shared = {lg for lg, p in everyone.items() if p["projects"] is not None and name in p["projects"]}
        every = [lg for lg in want if lg in everyone and everyone[lg]["projects"] is None]
        add_l = [lg for lg in want if lg not in shared and lg not in every]
        keep = {who.get("login") or ""} if who.get("role") != people.ADMIN else set()   # a creator never drops themselves by omission
        remove_l = sorted(shared - set(want) - keep)
    unknown = [lg for lg in add_l + remove_l if lg not in everyone]
    if unknown:
        raise ValueError(f"Not on the People page: {', '.join(unknown)}. An admin invites new people there.")
    for lg in remove_l:
        if everyone[lg]["projects"] is None:
            raise Conflict(f"{everyone[lg]['name']} sees every board: change that on the People page.")
        if lg == (who.get("login") or "") and who.get("role") != people.ADMIN:
            raise Conflict("You would lose this board. Archive it instead, or ask an admin.")
    added = [lg for lg in add_l if _give(db_path, lg, name)]
    removed = [lg for lg in remove_l if _take(db_path, lg, name)]
    return {**access(db_path, who, name), "changed": {"added": added, "removed": removed}}


def may_set_links(db_path: str, person: Mapping[str, Any] | None, name: str) -> bool:
    """Admins set any board's links; a board's creator (while they may edit) sets their own board's."""
    who = _who(person)
    if who.get("role") == people.ADMIN:
        return True
    try:
        return may_change(who, _seen(db_path, who, name))
    except KeyError:
        return False


def update(db_path: str, person: Mapping[str, Any] | None, name: str, title: str | None = None, description: str | None = None,
           archived: bool | None = None, requests: str | None = None) -> dict[str, Any]:
    """Change a board's title, description, archived flag, or whether other teams may ask it for work (requests: open | closed). KeyError: no such board (or not one this person sees)."""
    who = _who(person)
    board = next((b for b in list_boards(db_path, who, archived=True) if b["name"] == name), None)
    if board is None:
        raise KeyError(name)
    if not may_change(who, board):
        raise Refused("Only the person who created this board, or an admin, changes it.")
    entry = get(db_path, name) or {"name": name, "title": name, "description": "", "created_by": "", "created_at": None, "archived": False}
    if title is not None:
        entry["title"] = _line(title, MAX_TITLE) or name
    if description is not None:
        d = " ".join(str(description).split())
        if len(d) > MAX_DESCRIPTION:
            raise ValueError(f"A board's description is at most {MAX_DESCRIPTION} characters.")
        entry["description"] = d
    if archived is not None:
        entry["archived"] = bool(archived)
    if requests is not None:
        if requests not in ("open", "closed"):
            raise ValueError("requests is open (other teams may ask this board for work) or closed")
        entry["requests"] = requests
    board_settings.put(db_path, key(name), entry, _by(who))
    return next(b for b in list_boards(db_path, who, archived=True) if b["name"] == name)
