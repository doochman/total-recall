"""Whose AI wrote this, and who holds it: the person and the AI behind every write, kept apart from the names a caller types.

Two facts, never one string: **the person** and **the AI they used**. The person comes from the caller's own token or sign-in,
which only the server can check. A caller on the shared operator token may *say* which person it works for (``X-TR-Person``);
that is kept as "stated", never as "signed in". The AI is always what the caller says (``X-TR-AI``, else ``X-TR-Agent``): no
server can prove which model wrote a line.

Each request sets ``CURRENT`` once (the Hive's and the board's own middleware do it), and the writers read it: ``task_ops`` for a
card and a hold, ``task_notes`` for the timeline, ``task_events`` for the ledger. No write takes a person as an argument, so no
request body, query or card field can sign as somebody else. What is kept lives beside the cards (table ``card_who``, and a
``who`` column on comments and events), never in ``metadata``, which any caller may write. An older server ignores all of it.

Cards from before this say only what their own record shows: a name the server signed ("claude (Ada)") is shown as "from the old
record", an import names its source, and the rest reads "not recorded". Nothing is guessed.
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import re
import sqlite3
import time
from typing import Any, Iterable, Iterator, Mapping

SIGNED, DESK, STATED, ADMIN_SAID, OLD, NONE = "signed-in", "desk", "stated", "admin", "old-record", ""
BASIS = {
    SIGNED: "signed in: the server checked who it is",
    DESK: "at the host's own computer, not signed in",
    STATED: "stated by the caller on the shared token, not signed in",
    ADMIN_SAID: "stated by an admin, not signed in",
    OLD: "read from the old record, not checked when it was written",
    NONE: "nobody said which person",
}
NOT_RECORDED = "not recorded"

CURRENT: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("tr_who", default=None)


@contextlib.contextmanager
def as_system() -> Iterator[None]:
    """What the server does by itself inside someone's request (a lease that ran out) is not that person's doing."""
    token = CURRENT.set(None)
    try:
        yield
    finally:
        CURRENT.reset(token)


# ── who is calling ──────────────────────────────────────────────────────────────────────────────────────────────────────
def _clean(value: Any, limit: int = 60) -> str:
    from .people import _clean as clean
    return clean(str(value or ""), limit)


def pid(login: str | None) -> str:
    """A person's key on a card: a digest of their login, so an email address is never written on one."""
    return hashlib.sha256(("tr-person:" + login.strip().lower()).encode()).hexdigest()[:12] if login else ""


GENERIC = {"", "agent", "api", "an agent", "ai", "tool", "board"}   # names that say nothing about who is calling
AUTOMATION = {"pr-sync": "the pull request sync", "night-shift": "the night shift", "nightshift": "the night shift", "dispatch": "dispatch", "trello": "the Trello bridge",
              "loopd": "the loop service", "early-riser": "the morning run", "hive": "Total Recall"}   # scripts of ours: not a person, not an AI
_MODEL = re.compile(r"claude-(?:\d[\d-]*-)?(opus|sonnet|haiku|fable)(?:-(\d{1,2})(?:-(\d{1,2}))?(?!\d))?", re.I)
_TOOLS = {"claude": "Claude", "claude-code": "Claude Code", "codex": "Codex", "copilot": "Copilot"}


def ai_name(raw: str | None) -> str:
    """The AI in words: ``claude-opus-5-6`` is "Opus 5.6"; another name is kept as it is; a name that says nothing is ""."""
    raw = re.sub(r"\s*\([^()]*\)\s*$", "", _clean(raw)).strip()
    if raw.lower() in GENERIC or raw.lower() in AUTOMATION or source_of(raw):   # an importer is a route, not an AI
        return ""
    m = _MODEL.search(raw)
    if m:
        return m.group(1).title() + (f" {m.group(2)}" + (f".{m.group(3)}" if m.group(3) else "") if m.group(2) else "")
    return _TOOLS.get(raw.lower(), raw)


def _stated_person(db_path: str | None, said: str) -> tuple[str, str]:
    """(name, key) for a person a caller names. Someone on the People page (by login, or by a name only one person has) gets the
    name they have there; an email that is nobody's is not written down."""
    from . import people
    said = _clean(people._decoded(said), 80)         # a name outside ASCII travels as an RFC 2047 word
    if not said:
        return "", ""
    rows = people.list_people(db_path) if db_path else []
    hits = [p for p in rows if p["login"].lower() == said.lower()] or [p for p in rows if p["name"].lower() == said.lower()]
    if len(hits) == 1:
        return hits[0]["name"], pid(hits[0]["login"])
    return ("" if "@" in said else said[:40]), ""


def caller(db_path: str | None, headers: Mapping[str, str], person: Mapping[str, Any] | None) -> dict[str, Any]:
    """The writer behind a call to the Hive. ``person`` is the one the token proves, or None for the operator's shared token (or a
    desk Hive with no token): only then does what the caller says about the person count, and it is marked as said."""
    agent = _clean(headers.get("x-tr-agent"))
    ai = ai_name(headers.get("x-tr-ai")) or ai_name(agent)
    if person:
        return {"person": person.get("name") or "", "pid": pid(person.get("login")), "ai": ai, "agent": agent, "basis": SIGNED, "hand": False}
    name, key = _stated_person(db_path, headers.get("x-tr-person") or "")
    return {"person": name, "pid": key, "ai": ai, "agent": agent, "basis": STATED if name else NONE, "hand": False}


def at_board(db_path: str | None, headers: Mapping[str, str], person: Mapping[str, Any], bearer: bool) -> dict[str, Any]:
    """The writer behind a call to the board: a person by hand, or their agent when the call brings a Bearer token or names itself
    in ``X-Editor``. A caller at the host's own computer is the desk: nobody signed in there, and the record says so."""
    editor = _clean(headers.get("x-editor"))
    tool = editor if editor.lower() not in GENERIC else ""
    agent = _clean(headers.get("x-tr-agent")) or tool
    hand = not (bearer or tool)
    ai = "" if hand else (ai_name(headers.get("x-tr-ai")) or ai_name(agent))
    if person.get("login"):
        return {"person": person.get("name") or "", "pid": pid(person["login"]), "ai": ai, "agent": agent, "basis": SIGNED, "hand": hand}
    if hand:
        typed = person.get("role") == "guest"       # a guest with no sign-in types their own name
        return {"person": person.get("name") or "", "pid": "" if typed else "desk", "ai": "", "agent": "",
                "basis": (STATED if typed else DESK) if person.get("name") else NONE, "hand": True}
    name, key = _stated_person(db_path, headers.get("x-tr-person") or "")
    return {"person": name, "pid": key, "ai": ai, "agent": agent, "basis": STATED if name else NONE, "hand": False}


# ── the record ──────────────────────────────────────────────────────────────────────────────────────────────────────────
_FIELDS = ("person", "pid", "ai", "agent", "basis", "hand", "note", "at")
_COLS = "card, fact, " + ", ".join(_FIELDS)


def ensure(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS card_who (card TEXT NOT NULL, fact TEXT NOT NULL, person TEXT, pid TEXT, ai TEXT, agent TEXT, "
                 "basis TEXT, hand INTEGER, note TEXT, at REAL, PRIMARY KEY (card, fact))")


def add_column(conn: sqlite3.Connection, table: str) -> None:
    """Give an existing table its ``who`` column (JSON). Additive: an older server names its columns, so it never sees this one."""
    if "who" not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN who TEXT")
        except sqlite3.OperationalError as exc:      # the board and the Hive share the file: the other one was first
            if "duplicate column" not in str(exc):
                raise


def stamp() -> str | None:
    """The writer of this request, for a ``who`` column; None when nobody called (the server itself, a script on the library)."""
    w = CURRENT.get()
    return json.dumps({k: w[k] for k in ("person", "pid", "ai", "agent", "basis", "hand") if w.get(k)}, sort_keys=True) if w else None


def write(conn: sqlite3.Connection, card: str, fact: str, w: Mapping[str, Any]) -> None:
    ensure(conn)
    conn.execute(f"INSERT OR REPLACE INTO card_who ({_COLS}) VALUES ({','.join('?' * (len(_FIELDS) + 2))})",
                 (card, fact, w.get("person") or "", w.get("pid") or "", w.get("ai") or "", w.get("agent") or "", w.get("basis") or "",
                  1 if w.get("hand") else 0, w.get("note") or "", w.get("at") or time.time()))


def read(conn: sqlite3.Connection, card: str, fact: str) -> dict[str, Any] | None:
    ensure(conn)
    r = conn.execute(f"SELECT {', '.join(_FIELDS)} FROM card_who WHERE card = ? AND fact = ?", (card, fact)).fetchone()
    return dict(zip(_FIELDS, r)) if r else None


def drop(conn: sqlite3.Connection, card: str, fact: str | None = None) -> None:
    ensure(conn)
    conn.execute("DELETE FROM card_who WHERE card = ?" + (" AND fact = ?" if fact else ""), (card, fact) if fact else (card,))


def made(conn: sqlite3.Connection, card: str, created_by: Any) -> None:
    """A new card: who made it. Written for every request, also when the caller said nothing, so that a name typed into
    ``created_by`` is never taken for the old, server-written kind."""
    w = CURRENT.get()
    if w is not None:
        agent = w.get("agent") or _clean(created_by)
        write(conn, card, "made", {**w, "agent": agent, "ai": w.get("ai") or ("" if w.get("hand") else ai_name(agent))})


def held(conn: sqlite3.Connection, card: str, before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
    """Keep the hold's writer in step with ``claimed_by``: a new claim is the caller's; no holder, no row."""
    if not after.get("claimed_by"):
        if before.get("claimed_by"):
            drop(conn, card, "held")
        return
    if (before.get("claimed_by"), before.get("claimed_at")) == (after.get("claimed_by"), after.get("claimed_at")):
        return
    w = CURRENT.get()
    if w is not None:
        name = str(after["claimed_by"])
        write(conn, card, "held", {**w, "agent": name, "ai": w.get("ai") or ai_name(name)})


# ── reading it back ─────────────────────────────────────────────────────────────────────────────────────────────────────
_IMPORT = re.compile(r"^([a-z0-9]+)-(?:sync|import)$", re.I)
_BY = re.compile(r"^(.*\S)\s*\(([^()]+)\)$")


def source_of(created_by: Any) -> str:
    """The import a card came through, from the name its importer signs with: ``trello-sync`` is "trello", also when the server signed it
    ("trello-sync (Ada)"); "" for anything else."""
    m = _IMPORT.match(re.sub(r"\s*\([^()]*\)$", "", str(created_by or "").strip()))
    return m.group(1).lower() if m else ""


class Names:
    """The people this board knows, read once per answer: a key gives today's name, and an old signed name is only believed when
    it is one of theirs."""

    def __init__(self, conn: sqlite3.Connection):
        self.by_pid: dict[str, str] = {}
        self.moved: dict[str, str] = {}
        self.names: set[str] = set()
        for login, name in self._rows(conn, "SELECT login, name FROM board_people"):
            self.by_pid[pid(login)] = name
            self.names.add(name)
        for old, new in self._rows(conn, "SELECT old_login, new_login FROM board_people_moves"):
            self.moved[pid(old)] = pid(new)
        for (value,) in self._rows(conn, "SELECT value FROM board_settings WHERE key = 'desk_name'"):
            try:
                self.names.add(str(json.loads(value)))
            except ValueError:
                pass
        from .people import settings
        self.names |= {settings()["desk_name"]} - {"Owner"}

    @staticmethod
    def _rows(conn: sqlite3.Connection, sql: str) -> list[tuple]:
        try:
            return conn.execute(sql).fetchall()
        except sqlite3.OperationalError:             # no People page or settings on this board yet
            return []

    def key(self, p: str) -> str:
        return self.moved.get(p, p)


def _old(by: Any, names: Names) -> dict[str, Any]:
    """What a name from before this record proves, and no more."""
    by = str(by or "").strip()
    if by in names.names:
        return {"person": by, "basis": OLD, "hand": True}
    m = _BY.match(by)
    if m and m.group(2) in names.names:
        return {"person": m.group(2), "agent": m.group(1), "ai": ai_name(m.group(1)), "basis": OLD}
    return {"agent": by, "ai": "" if source_of(by) else ai_name(by), "basis": NONE}


def face(w: Mapping[str, Any], names: Names, source: str = "") -> dict[str, Any]:
    """The two facts, and one line of plain words for them: the board, ``tr-board`` and the MCP all show this same text."""
    key = names.key(w.get("pid") or "")
    person = names.by_pid.get(key) or w.get("person") or ""
    ai, basis, agent = w.get("ai") or "", w.get("basis") or NONE, w.get("agent") or ""
    src = source.title() if source else ""
    if person and src and not ai and (w.get("hand") or basis == ADMIN_SAID):
        text = f"{person}, imported from {src}"
    elif person and (w.get("hand") or basis == ADMIN_SAID):
        text = person
    elif person and agent in AUTOMATION:
        text = f"{person}, through {AUTOMATION[agent]}"
    elif person:
        text = (f"{person}'s AI ({ai})" if ai else f"{person}, AI not named") + (f", imported from {src}" if src else "")
    elif src:
        text = f"Import: {src}"
    elif agent in AUTOMATION:
        text = AUTOMATION[agent][0].upper() + AUTOMATION[agent][1:]
    elif ai:
        text = f"AI ({ai}), person {NOT_RECORDED}"
    else:
        text = "On the board, person not recorded" if agent.startswith("board") else NOT_RECORDED
    out = {"text": text, "person": person or None, "ai": ai or None, "basis": basis or None, "agent": agent or None, "import": source or None,
           "key": key or None, "how": BASIS.get(basis, "") + (f": {w['note']}" if w.get("note") else "")}
    return {k: v for k, v in out.items() if v}


def hold(t: Mapping[str, Any], w: Mapping[str, Any] | None, names: Names, now: float | None = None) -> dict[str, Any] | None:
    """Who holds a card that is in progress: ``held``, ``ran-out`` (the lease is over: free to take), ``no-end`` (held with no end
    time) or ``nobody``. None for a card that is not in progress."""
    if t.get("status") != "in-progress":
        return None
    m, now = t.get("metadata") or {}, time.time() if now is None else now
    by = m.get("claimed_by")
    if not by:
        return {"state": "nobody", "text": "In progress, nobody holds it"}
    f = face(w if w and w.get("agent") == str(by) else _old(by, names), names)
    until, since = _num(m.get("lease_expires")), _num(m.get("claimed_at"))
    who = f["text"] if f.get("person") or f.get("ai") else str(by)
    state, text = ("no-end", f"Held by {who}, no end time") if not until else (
        ("held", f"Held by {who}") if until > now else ("ran-out", f"Free to take: the lease of {who} ran out"))
    out = {"state": state, "text": text, "by": who, "since": since, "until": until, "agent": str(by),
           **{k: f.get(k) for k in ("person", "ai", "basis", "how", "key")}}
    return {k: v for k, v in out.items() if v}


def _num(v: Any) -> float | None:
    try:
        return float(v) or None
    except (TypeError, ValueError):
        return None


def attach(conn: sqlite3.Connection, tasks: Iterable[dict[str, Any]], names: Names | None = None) -> None:
    """Put ``who`` on each card, in place: {"made": face, "held": hold (only while in progress)}."""
    tasks = [t for t in tasks if t]
    if not tasks:
        return
    names, rows = names or Names(conn), {}
    try:
        one = len(tasks) == 1
        for r in conn.execute(f"SELECT {_COLS} FROM card_who" + (" WHERE card = ?" if one else ""), (tasks[0]["id"],) if one else ()):
            rows[(r[0], r[1])] = dict(zip(_FIELDS, r[2:]))
    except sqlite3.OperationalError:                 # nothing was written since the upgrade
        pass
    for t in tasks:
        by = (t.get("metadata") or {}).get("created_by")
        w = rows.get((t["id"], "made"))
        t["who"] = {"made": face(w or _old(by, names), names, source_of(by))}
        h = hold(t, rows.get((t["id"], "held")), names)
        if h:
            t["who"]["held"] = h


def line(raw: str | None, author: str, names: Names) -> dict[str, Any]:
    """The face of one timeline line. ``signed`` is the name the caller wrote on it, when it says something else."""
    try:
        w = json.loads(raw) if raw else None
    except ValueError:
        w = None
    if w is None:
        if author in ("", "api"):
            return {"text": NOT_RECORDED}
        out = face(_old(author, names), names)
        return out if out.get("person") or out.get("ai") else {**out, "text": author}
    out = face(w, names)
    said = {str(author), re.sub(r"\s*\([^()]*\)$", "", str(author))}
    if author not in ("hive", "api", "") and not said & {w.get("agent"), w.get("person"), out.get("person")}:
        out["signed"] = author
    return out


def summary(tasks: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Counts over cards that carry ``who``: by person, by AI, imports, and the holds."""
    people: dict[str, int] = {}
    ais: dict[str, int] = {}
    imports: dict[str, int] = {}
    holds = {"held": 0, "ran-out": 0, "no-end": 0, "nobody": 0}
    n = none = 0
    for t in tasks:
        n += 1
        m, h = t["who"]["made"], t["who"].get("held")
        if m.get("person"):
            people[m["person"]] = people.get(m["person"], 0) + 1
        elif m.get("import"):
            imports[m["import"]] = imports.get(m["import"], 0) + 1
        else:
            none += 1
        if m.get("ai"):
            ais[m["ai"]] = ais.get(m["ai"], 0) + 1
        if h:
            holds[h["state"]] += 1

    def rows(d: dict[str, int]) -> list[dict[str, Any]]:
        return [{"name": k, "count": v} for k, v in sorted(d.items(), key=lambda x: (-x[1], x[0]))]
    return {"cards": n, "people": rows(people), "ai": rows(ais), "imports_without_a_person": rows(imports), "person_not_recorded": none,
            "holds": holds}


# ── writing to a card somebody else holds ───────────────────────────────────────────────────────────────────────────────
def is_theirs(w: Mapping[str, Any] | None, row: Mapping[str, Any] | None, claimed_by: str) -> bool:
    """Is this signed-in caller the person whose hold it is, with whichever of their agents?"""
    if not w or w.get("basis") != SIGNED:
        return False
    return row.get("pid") == w.get("pid") if row and row.get("agent") == claimed_by else claimed_by.endswith(f"({w.get('person')})")


def hold_problem(conn: sqlite3.Connection, task: Mapping[str, Any], w: Mapping[str, Any] | None, anyway: str = "") -> tuple[str, str] | None:
    """("refuse" | "warn", why) when a call would change work somebody else holds on a live lease, else None.

    An agent that says who it is is refused: two agents changing one card is how work is lost, and it can read, comment and add
    evidence freely. ``anyway`` (a reason) goes through and is written on the timeline. A caller on the shared token that does not
    say who it is may well be the holder, so it is only warned; so is our own automation, which reports what already happened (a merge). People at the board are never stopped (the Hive alone asks this)."""
    m = task.get("metadata") or {}
    by = str(m.get("claimed_by") or "")
    if task.get("status") != "in-progress" or not by or (_num(m.get("lease_expires")) or 0) <= time.time():
        return None
    w = w or {}
    row = read(conn, task["id"], "held")
    row = row if row and row.get("agent") == by else None
    theirs, agent = is_theirs(w, row, by), str(w.get("agent") or "")
    holder, me = str((row or {}).get("person") or ""), str(w.get("person") or "")
    other = bool(holder and me and holder.lower() != me.lower() and not theirs)      # two people's agents may share a model's name
    if (by == agent and not other) or (theirs and by in (f"{agent} ({w.get('person')})", w.get("person"))):
        return None
    until = time.strftime("%H:%M UTC", time.gmtime(_num(m.get("lease_expires")) or 0))
    said = f"{str(task['id'])[:8]} is held by {by}{f' ({holder})' if holder and holder not in by else ''} until {until}"
    if anyway:
        return "warn", f"{said}; changed anyway: {anyway}"
    if theirs:
        return "warn", f"{said}: another of your own agents. Changed; make sure the two of you are not on the same work."
    if w.get("basis") != SIGNED and agent.lower() in ({*AUTOMATION} if other else {*GENERIC, *AUTOMATION}):
        return "warn", f"{said}. If that is not you, leave it to them; if it is, say so (X-TR-Agent, or TR_AGENT for tr-board)."
    return "refuse", (f"{said}: it is theirs until they give it back. Read it, comment or add evidence freely. To change it all the "
                      "same, send X-TR-Anyway with the reason (tr-board: --anyway \"why\"); it goes on the timeline.")
