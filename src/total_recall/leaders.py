"""The weekly leaderboard: who moved the work this week, and how. Read only.

Four measures, each in distinct cards and never in clicks. ``RULES`` says how each is counted, in the words the page shows:

* **finished**  cards that ended done, for whoever delivered them (handed in, held it, left its evidence), not who pressed the button
* **created**   cards somebody filed that are still wanted
* **decided**   decisions a person answered by hand, and the waiting cards that freed. An AI never scores here
* **helped**    other people's cards somebody moved on with evidence, an opinion, an answer, a hand-over or a review

What would crown a script is told apart, and never lifts a rank: an import, a batch from ``bulk.py``, and a **burst** (``BURST`` or
more cards changed the same way by the same hand, each less than ``GAP`` seconds after the last). Automation is nobody. What the
record names nobody for is a line of its own, so the lines add up to the team's total.

Who did something is ``who.py``'s to say: the ``who`` column and ``card_who``, and for older rows only what a signed name proves.
A caller sees cards of the boards they may open and nothing else; bursts are found over the whole ledger first, so a guest who
sees five cards of a bulk edit does not see them counted as five pieces of work.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any, Iterable, Mapping

from . import board_settings, people, who

SETTING = "leaderboard"          # board_settings: {"on": false} switches it off for the installation
BURST, GAP = 20, 60.0            # so many cards, each within so many seconds of the last: one bulk change
ANSWER_PACE = 5.0                # a person may clear an inbox in one sitting; faster than this per answer nobody read them
SHOWN = 200                      # an import or a bulk line names at most this many of its cards; its number is always the whole
MEASURES = ("finished", "created", "decided", "helped")
NAMES = {"finished": "Finished", "created": "Created", "decided": "Decided", "helped": "Helped"}
RULES = {
    "finished": "Cards that ended done this week, each counted once, for the person who delivered them or whose AI did. A card that "
                "was reopened comes off; closing cards in bulk, or rejecting them, does not count.",
    "created": "Cards filed this week that are still wanted: not rejected and not joined into another card. Imports and bulk filing "
               "do not count.",
    "decided": "Decisions a person answered this week, not counting answers since withdrawn. An AI cannot score here. Freed means "
               "cards that waited for that answer and for nothing else.",
    "helped": "Other people's cards moved on this week with evidence, an opinion, an answer, a hand-over or a review. Your own cards "
              "do not count, nor cards whose owner is not recorded.",
}
BULK_RULE = f"{BURST} or more cards changed the same way, each less than a minute after the last. They never lift a rank. " \
            "Work that was handed in card by card still counts when it was accepted in one go."

_KINDS = ("status", "act.done", "act.back", "act.other", "act.trash", "claimed", "decided", "meta", "priority", "edited")
_HELP_NOTE = ("**Answer:**", "**Back to the agents.**\n", "**Something else", "Suggests ")   # the notes the board writes for a person
_AN_AI = re.compile(r"claude|codex|copilot|gpt|gemini|qwen|llama|mistral|deepseek|gemma|\bphi", re.I)
_VERDICTS = {"duplicate", "merge", "obsolete"}


class LeadersError(ValueError):
    """The question was refused; the message says why."""


class Off(LeadersError):
    """An admin switched the page off."""

    def __init__(self) -> None:
        super().__init__("The leaderboard is switched off for this installation. An admin can switch it on in Settings.")


class Hidden(LeadersError):
    """The board asked for is not one this person may open."""


def status_of(exc: LeadersError) -> int:
    """The HTTP answer a refusal gives, the same on the Hive and the board."""
    return 403 if isinstance(exc, Off) else 404 if isinstance(exc, Hidden) else 422


def is_on(db_path: str) -> bool:
    value = board_settings.get(db_path, SETTING, None)
    return not (isinstance(value, dict) and value.get("on") is False)


# ── weeks ───────────────────────────────────────────────────────────────────────────────────────────────────────────────
def zone(name: str | None) -> tuple[tzinfo, str]:
    """The viewer's time zone by its IANA name; UTC when none is given."""
    name = (name or "").strip()
    if name in ("", "UTC", "Etc/UTC"):
        return timezone.utc, "UTC"
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(name), name
    except (KeyError, ValueError, OSError):      # unknown, malformed, or a folder of the zone files
        raise LeadersError(f"{name[:60]!r} is not a time zone this server knows; use a name such as Europe/Dublin, or UTC") from None


def monday_of(week: str | None, today: date) -> date:
    """The Monday of an ISO week (2026-W53), or of today's. The year is the ISO year: 1 January may be in the year before's last week."""
    if not week:
        return today - timedelta(days=today.weekday())
    m = re.fullmatch(r"(\d{4})-?W(\d{1,2})", week.strip().upper())
    try:
        if not m:
            raise ValueError
        monday = date.fromisocalendar(int(m.group(1)), int(m.group(2)), 1)
        monday + timedelta(days=7), monday - timedelta(days=7)      # the far ends of the calendar have no week beside them
    except (ValueError, OverflowError):
        raise LeadersError(f"{week[:20]!r} is not a week; write it as 2026-W53") from None
    if monday > today:
        raise LeadersError(f"{name_of(monday)} has not started yet")
    return monday


def name_of(monday: date) -> str:
    y, w, _ = monday.isocalendar()
    return f"{y}-W{w:02d}"


def _midnight(day: date, tz: tzinfo) -> float:
    return datetime(day.year, day.month, day.day, tzinfo=tz).timestamp()


def _days(monday: date) -> str:
    sunday = monday + timedelta(days=6)
    left = f"{monday.day}" + (f" {monday:%B}" if monday.month != sunday.month else "") + (f" {monday.year}" if monday.year != sunday.year else "")
    return f"{left} to {sunday.day} {sunday:%B %Y}"


# ── reading ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _obj(raw: Any) -> dict[str, Any]:
    try:
        v = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def _rows(conn: sqlite3.Connection, sql: str, args: Iterable[Any] = ()) -> list[tuple]:
    try:
        return conn.execute(sql, tuple(args)).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such" in str(exc):                # a new store: no ledger, comment, batch or who column yet
            return []
        raise


class Who:
    """One identity for every way the record writes the same person: {key, name, ai, hand, auto, old}."""

    def __init__(self, conn: sqlite3.Connection):
        self.names = who.Names(conn)
        self.key_of: dict[str, str] = {}
        twice = set()
        for key, name in self.names.by_pid.items():
            twice |= {name.casefold()} & set(self.key_of)
            self.key_of[name.casefold()] = key
        for name in twice:                       # a name two people have proves neither
            del self.key_of[name]
        self._seen: dict[tuple, dict[str, Any]] = {}

    def __call__(self, raw: Any, actor: Any) -> dict[str, Any]:
        at = (raw, str(actor or ""))
        if at not in self._seen:
            self._seen[at] = self._read(_obj(raw), at[1]) if raw else self._read(None, at[1])
        return self._seen[at]

    def _read(self, w: Mapping[str, Any] | None, actor: str) -> dict[str, Any]:
        bridge = re.fullmatch(r"(.+\S)\s*\(Trello\)", actor)
        if bridge and bridge.group(1) in self.names.names and (w is None or w.get("agent") == "trello"):
            w = {"person": bridge.group(1), "hand": True, "basis": who.OLD if w is None else who.STATED}     # ticked by hand on Trello
        old = w is None                          # an empty record is one too: the server asked, and nobody said who they were
        w = who._old(actor, self.names) if w is None else w
        agent = str(w.get("agent") or "")
        bare = re.sub(r"\s*\([^()]*\)$", "", agent or actor).strip().lower()
        auto = bare in who.AUTOMATION or bare.startswith(("loopd-", "nightshift-", "night-shift-")) or bool(who.source_of(bare))
        key = self.names.key(w.get("pid") or "")
        name = self.names.by_pid.get(key) or str(w.get("person") or "")
        name = "" if "@" in name else name       # never an address, whatever a caller once called themselves
        key = (key if key in self.names.by_pid else self.key_of.get(name.casefold()) or f"name:{name.casefold()}") if name else ""
        hand = bool(w.get("hand"))
        ai = "" if hand or auto else str(w.get("ai") or who.ai_name(agent))
        if ai.lower() == agent.lower() and not _AN_AI.search(ai):
            ai = ""                              # a name for a session or for nobody we know, not the name of an AI
        return {"key": "" if auto else key, "name": "" if auto else name, "ai": "" if "@" in ai else ai, "hand": hand and not auto,
                "auto": auto, "old": old or w.get("basis") == who.OLD}

    def label(self, x: Mapping[str, Any]) -> str:
        if x["name"]:
            return x["name"] if x["hand"] else f"{x['name']}'s AI" + (f" ({x['ai']})" if x["ai"] else "")
        return "automation" if x["auto"] else f"an AI ({x['ai']}), person not recorded" if x["ai"] else "somebody the record does not name"


NOBODY = {"key": "", "name": "", "ai": "", "hand": False, "auto": False, "old": True}


class Record:
    """What two weeks need from the store, read once."""

    def __init__(self, conn: sqlite3.Connection, since: float, sees: Any):
        self.who, self.conn = Who(conn), conn
        self.cards: dict[str, dict[str, Any]] = {}
        makers = {r[0]: r[1:] for r in _rows(conn, "SELECT card, person, pid, ai, agent, basis, hand FROM card_who WHERE fact = 'made'")}
        holders = {r[0]: r[1:] for r in _rows(conn, "SELECT card, person, pid, ai, agent, basis, hand FROM card_who WHERE fact = 'held'")}
        raw_of = {k: json.dumps(dict(zip(("person", "pid", "ai", "agent", "basis", "hand"), v))) for k, v in makers.items()}
        for cid, title, status, created, updated, raw in _rows(conn, "SELECT id, title, status, created_at, updated_at, metadata_json FROM tasks"):
            m = _obj(raw)
            project = m.get("project")
            project = project if isinstance(project, str) else None
            by, claimed = str(m.get("created_by") or ""), str(m.get("claimed_by") or "")
            source = who.source_of(by)
            h = holders.get(cid)
            blocked = m.get("blocked_by")
            verdict = m.get("verdict").get("verdict") if isinstance(m.get("verdict"), dict) else m.get("verdict")
            self.cards[cid] = {
                "id": cid, "title": " ".join(str(title or "Untitled card").split()), "status": status, "created": _num(created), "updated": _num(updated),
                "project": project, "seen": sees(project), "source": source,
                "maker": self._import_maker(raw_of.get(cid)) if source else self.who(raw_of.get(cid), by),
                "holder": (self.who(json.dumps(dict(zip(("person", "pid", "ai", "agent", "basis", "hand"), h))), claimed) if h and h[3] == claimed
                           else self.who(None, claimed)) if claimed else None,
                "blocked_by": [b for b in blocked if isinstance(b, str)] if isinstance(blocked, list) else [],
                "answered": bool(m.get("decision")),
                "decision": m.get("kind") == "decide" or bool(m.get("decision")) or str(title or "").startswith("DECIDE"),
                "wanted": status != "rejected" and not (m.get("joined_into") or m.get("joined"))
                          and not (status == "done" and isinstance(verdict, str) and verdict in _VERDICTS),
            }
        self.events = [dict(zip(("id", "at", "actor", "card", "kind", "raw", "data"), r)) for r in _rows(
            conn, f"SELECT id, at, actor, card, kind, who, data FROM events WHERE at >= ? AND kind IN ({','.join('?' * len(_KINDS))}) ORDER BY id",
            (since, *_KINDS))]
        self.notes = [dict(zip(("id", "at", "actor", "card", "kind", "raw", "head"), r)) for r in _rows(
            conn, "SELECT id, at, author, task_id, kind, who, substr(body, 1, 40) FROM task_comments WHERE at >= ? AND kind != 'event' ORDER BY at", (since,))]
        for e in self.events:
            e["to"], e["from"] = self._move(e)
        self.closed: dict[str, dict[str, Any]] = {}             # each card's last move to a closed state
        self.answers: dict[str, dict[str, Any]] = {}            # and its last answer
        for e in self.events:
            if e["to"] in ("done", "rejected") or e["kind"] == "decided":
                self.closed[e["card"]] = e
            if e["kind"] == "decided":
                self.answers[e["card"]] = e
        self.batches = _rows(conn, "SELECT i.card, b.at FROM bulk_items i JOIN bulk_batches b ON b.id = i.batch WHERE b.at >= ? AND b.kind = 'changes'", (since,))
        self._bulk()

    def _import_maker(self, raw: str | None) -> dict[str, Any]:
        """Whose an imported card is, when somebody said so: the importer itself is nobody."""
        w = _obj(raw)
        return self.who(json.dumps({**w, "agent": "", "hand": 1}), "") if w.get("person") else {**NOBODY, "auto": True}

    @staticmethod
    def _move(e: Mapping[str, Any]) -> tuple[str, str]:
        if e["kind"] != "status" and not e["kind"].startswith("act."):
            return "", ""
        d = _obj(e["data"])
        to, was = str(d.get("to") or ""), str(d.get("from") or "")
        return ("", was) if to == was else (to, was)

    # ── bulk: what a script does in a minute is one line, not four hundred pieces of work
    def _bulk(self) -> None:
        runs: dict[tuple, list[tuple[float, str, Any]]] = defaultdict(list)
        for e in self.events:
            if not self.who(e["raw"], e["actor"])["auto"]:
                what = ("closed" if e["to"] in ("done", "rejected") else "handed in" if e["to"] == "needs-review" else
                        "answered" if e["kind"] == "decided" else "claimed" if e["kind"] == "claimed" else "edited")
                runs[(what, e["raw"], e["actor"])].append((e["at"], e["card"], ("event", e["id"])))
        for n in self.notes:
            if n["kind"] != "decision" and not self.who(n["raw"], n["actor"])["auto"]:
                runs[("commented on", n["raw"], n["actor"])].append((n["at"], n["card"], ("note", n["id"])))
        for c in self.cards.values():
            if not c["source"]:
                runs[("created", None, json.dumps(c["maker"], sort_keys=True))].append((c["created"], c["id"], ("card", c["id"])))
        self.in_bulk: set[tuple] = set()
        self.bulk: list[tuple[str, float, str, dict[str, Any]]] = []       # (what, when, card, who)
        for (what, raw, actor), rows in runs.items():
            by = json.loads(actor) if what == "created" else self.who(raw, actor)
            for run in self._runs(rows):
                cards = {r[1] for r in run}
                quick = what != "answered" or (run[-1][0] - run[0][0]) / len(cards) < ANSWER_PACE
                if len(cards) >= BURST and quick:
                    self._mark(what, by, run)
        batch: dict[str, list[float]] = defaultdict(list)
        for card, at in self.batches:
            batch[card].append(at)
        for (what, raw, actor), rows in runs.items():
            if batch and what in ("closed", "edited"):
                self._mark(what, self.who(raw, actor), [r for r in rows if r[2] not in self.in_bulk and any(0 <= r[0] - at < 120 for at in batch.get(r[1], ()))])

    @staticmethod
    def _runs(rows: list[tuple]) -> Iterable[list[tuple]]:
        rows.sort(key=lambda r: r[0])
        run: list[tuple] = []
        for r in rows:
            if run and r[0] - run[-1][0] > GAP:
                yield run
                run = []
            run.append(r)
        if run:
            yield run

    def _mark(self, what: str, by: dict[str, Any], run: list[tuple]) -> None:
        for at, card, ref in run:
            self.in_bulk.add(ref)
            self.bulk.append((what, at, card, by))

    # ── who delivered a card
    def trails(self, ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        """Claims, moves and evidence of these cards, from before the weeks that were read too, oldest first."""
        out: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for i in range(0, len(ids), 400):
            part = ids[i:i + 400]
            marks = ",".join("?" * len(part))
            for r in _rows(self.conn, f"SELECT id, at, actor, card, kind, who, data FROM events WHERE card IN ({marks}) "
                                      "AND kind IN ('status','claimed','released','act.done','act.back') ORDER BY id", part):
                e = dict(zip(("id", "at", "actor", "card", "kind", "raw", "data"), r))
                e["to"], e["from"] = self._move(e)
                out[e["card"]].append(e)
            for r in _rows(self.conn, f"SELECT id, at, author, task_id, kind, who FROM task_comments WHERE task_id IN ({marks}) "
                                      "AND kind IN ('evidence','handover') ORDER BY at", part):
                out[r[3]].append(dict(zip(("id", "at", "actor", "card", "kind", "raw"), r)))
        return out

    def delivered(self, card: Mapping[str, Any], done: Mapping[str, Any], trail: list[dict[str, Any]]) -> tuple[bool, dict[str, Any]]:
        """(was it delivered one by one, by whom) for a card's last move to done."""
        before = [e for e in trail if e["at"] <= done["at"] and e["id"] != done["id"]]
        for n in range(len(before) - 1, -1, -1):         # only the work since it was last done
            if before[n].get("to") == "done":
                before = before[n + 1:]
                break
        moves = [e for e in before if e["kind"] in ("status", "claimed")]
        handed = next((e for e in reversed(moves) if e.get("to") == "needs-review"), None) if done["from"] == "needs-review" else None
        claimed = next((e for e in reversed(moves) if e["kind"] == "claimed"), None)
        closer = self.who(done["raw"], done["actor"])
        judged = handed or done
        if ("event", judged["id"]) in self.in_bulk:
            return False, closer
        proof = next((e for e in reversed(before) if e["kind"] == "evidence" and ("note", e["id"]) not in self.in_bulk), None)
        named = [self.who(e["raw"], e["actor"]) for e in (handed, claimed) if e] + ([card["holder"]] if card["holder"] else [])
        named += [self.who(proof["raw"], proof["actor"])] if proof else []
        # Accepting finished work is a review, not its delivery: whoever closes it counts only when nobody handed it in.
        named += [closer] if done["from"] != "needs-review" else []
        return True, next((x for x in named if x["name"]), None) or next((x for x in named if x["auto"] or x["ai"]), NOBODY)

    # ── one week
    def week(self, start: float, end: float) -> dict[str, Any]:
        """{measure: {card: who}}, helped as {(person, card): who}, and what stands apart, for one stretch of time."""
        inside = lambda at: start <= at < end                                                       # noqa: E731
        got: dict[str, Any] = {"finished": {}, "created": {}, "decided": {}, "helped": {}, "freed": {}, "by_ai": set(),
                               "imports": defaultdict(set), "bulk": defaultdict(lambda: defaultdict(set)), "names": {}}
        for c in self.cards.values():
            if not c["seen"] or not inside(c["created"]):
                continue
            if c["source"]:
                got["imports"][(c["source"], c["maker"]["name"])].add(c["id"])
            elif c["wanted"] and ("card", c["id"]) not in self.in_bulk:
                got["created"][c["id"]] = c["maker"]
        for what, at, card, by in self.bulk:
            if inside(at) and card in self.cards and self.cards[card]["seen"]:
                got["bulk"][self.who.label(by)][what].add(card)

        def mine(e: Mapping[str, Any]) -> dict[str, Any] | None:
            c = self.cards.get(e["card"])
            return c if c and c["seen"] and inside(e["at"]) else None
        done = {e["card"]: e for e in self.closed.values() if e["to"] == "done" and (c := mine(e)) and c["status"] == "done"
                and c["wanted"] and not c["decision"]}
        self.trail = trails = self.trails(list(done))
        for card, e in done.items():
            ok, by = self.delivered(self.cards[card], e, trails.get(card, []))
            if ok:
                got["finished"][card] = by
        for card, e in self.answers.items():
            c = mine(e)
            if not c or not c["answered"] or c["status"] == "rejected" or ("event", e["id"]) in self.in_bulk:
                continue
            by = self.who(e["raw"], e["actor"])
            if by["ai"] or by["auto"] or (by["name"] and not by["hand"]) or (e["raw"] and not by["hand"]):
                got["by_ai"].add(card)
                continue
            got["decided"][card] = by
            got["freed"][card] = self.freed(card, e["at"])
        self._helped(got, mine)
        return got

    def _shut(self, card: str, at: float) -> bool:
        """Was this card closed by then? Unknown counts as open: a claim to have freed something needs a record."""
        c = self.cards.get(card)
        if c is None:
            return True                                      # deleted: it holds nothing up
        if c["status"] not in ("done", "rejected"):
            return False
        e = self.closed.get(card)
        return (e["at"] if e else c["updated"]) <= at

    def freed(self, decision: str, at: float) -> list[str]:
        if not hasattr(self, "waiting"):
            self.waiting: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for c in self.cards.values():
                for b in set(c["blocked_by"]):
                    self.waiting[b].append(c)
        return [c["id"] for c in self.waiting.get(decision, ()) if c["seen"] and c["created"] <= at and not self._shut(c["id"], at)
                and all(b == decision or self._shut(b, at) for b in c["blocked_by"])]

    def _helped(self, got: dict[str, Any], mine: Any) -> None:
        claims: dict[str, set[str]] = defaultdict(set)
        for e in self.events:
            if e["kind"] == "claimed":
                claims[e["card"]].add(self.who(e["raw"], e["actor"])["key"])

        def owners(c: Mapping[str, Any]) -> set[str]:
            ids = {c["maker"]["key"], (c["holder"] or NOBODY)["key"], (got["finished"].get(c["id"]) or NOBODY)["key"], *claims.get(c["id"], ())}
            return ids - {""}

        def add(row: Mapping[str, Any], ref: tuple) -> None:
            c, by = mine(row), self.who(row["raw"], row["actor"])
            if not c or not by["key"] or ref in self.in_bulk:
                return
            theirs = owners(c)
            if theirs and by["key"] not in theirs:
                was = got["helped"].get((by["key"], c["id"]))
                if was is None or (by["hand"] and not was["hand"]):       # a card helped both ways counts once, by hand
                    got["helped"][(by["key"], c["id"])] = by
        for n in self.notes:
            if n["kind"] in ("evidence", "opinion", "handover") or (n["kind"] == "note" and str(n["head"]).startswith(_HELP_NOTE)):
                add(n, ("note", n["id"]))
        for e in self.events:
            if e["from"] == "needs-review" and e["to"] in ("done", "todo", "in-progress"):
                add(e, ("event", e["id"]))


# ── the answer ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def _cards(got: Mapping[str, Any], measure: str) -> set[str]:
    return {k[1] for k in got["helped"]} if measure == "helped" else set(got[measure])


def _person_cards(got: Mapping[str, Any], measure: str, key: str) -> dict[str, dict[str, Any]]:
    if measure == "helped":
        return {k[1]: w for k, w in got["helped"].items() if k[0] == key}
    return {c: w for c, w in got[measure].items() if w["key"] == key}


def _n(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def leaderboard(db_path: str, week: str | None = None, project: str | None = None, person: Mapping[str, Any] | None = None,
                tz: str | None = None, by: str | None = None, now: float | None = None) -> dict[str, Any]:
    """One week for one board, or for every board ``person`` may open (None: the operator, who sees them all)."""
    if not is_on(db_path):
        raise Off()
    by = by or "finished"
    if by not in MEASURES:
        raise LeadersError(f"by is one of {', '.join(MEASURES)}")
    if project and person is not None and not people.sees(person, project):
        raise Hidden("Not found")
    now = time.time() if now is None else now
    zi, tz_name = zone(tz)
    today = datetime.fromtimestamp(now, zi).date()
    monday, this = monday_of(week, today), monday_of(None, today)
    before = monday - timedelta(days=7)
    start, end, was = _midnight(monday, zi), _midnight(monday + timedelta(days=7), zi), _midnight(before, zi)
    running = monday == this
    # A week that is still running is compared with the same moment of the week before, by the clock on the wall.
    same = datetime.fromtimestamp(now, zi).replace(tzinfo=None) - timedelta(days=7)
    until = min(same.replace(tzinfo=zi).timestamp(), start) if running else start

    def sees(p: str | None) -> bool:
        return (not project or p == project) and (person is None or people.sees(person, p))
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        rec = Record(conn, was - 3600, sees)            # an hour more, so a burst across the border is seen whole
        got = rec.week(start, end)
        trail = rec.trail
        old = rec.week(was, until)
        last = rec.week(was, start) if running else None      # a Monday morning shows what last week came to
        since = next(iter(_rows(conn, "SELECT at FROM events WHERE who IS NOT NULL ORDER BY id LIMIT 1")), (None,))[0]
    finally:
        conn.close()
    me = ""
    if person:
        me = rec.who(json.dumps({"person": person.get("name") or "", "pid": who.pid(person.get("login")), "hand": True}), "")["key"]
    first = min((c["created"] for c in rec.cards.values() if c["seen"] and c["created"] > 0), default=now)
    rows = _people(got, old, by, me)
    nobody = {m: sorted(c for c, w in got[m].items() if not w["key"] and not w["auto"]) for m in ("finished", "created", "decided")}
    auto = {m: sorted(c for c, w in got[m].items() if w["auto"]) for m in ("finished", "created")}
    freed = {c for d in got["freed"].values() for c in d}
    out: dict[str, Any] = {
        "week": name_of(monday), "days": _days(monday), "start": start, "end": end, "tz": tz_name, "running": running,
        "earlier": name_of(before) if first < start else None, "later": None if running else name_of(monday + timedelta(days=7)),
        "project": project, "by": by, "measures": [{"key": m, "name": NAMES[m], "rule": RULES[m]} for m in MEASURES],
        "team": {**{m: {"total": len(_cards(got, m)), "before": len(_cards(old, m)), "cards": sorted(_cards(got, m))} for m in MEASURES},
                 "freed": {"total": len(freed), "cards": sorted(freed)}},
        "people": rows,
        "unnamed": {m: {"total": len(v), "cards": v} for m, v in nobody.items()},
        "automation": {m: {"total": len(v), "cards": v} for m, v in auto.items()},
        "answered_by_ai": {"total": len(got["by_ai"]), "cards": sorted(got["by_ai"])},
        "imports": _imports(got), "bulk": _bulk_lines(got), "bulk_rule": BULK_RULE,
        "bulk_total": len(set().union(*(c for parts in got["bulk"].values() for c in parts.values()))),
        "highlights": _highlights(rec, got, trail),
        "record": _record(since, start, zi),
    }
    out["quiet"] = not any(out["team"][m]["total"] for m in MEASURES)
    if last is not None:
        out["last_week"] = {"week": name_of(before), **{m: len(_cards(last, m)) for m in MEASURES}}
    out["text"] = markdown(out)
    return out


def _people(got: Mapping[str, Any], old: Mapping[str, Any], by: str, me: str) -> list[dict[str, Any]]:
    names = {w["key"]: w["name"] for m in MEASURES for w in got[m].values() if w["key"]}
    rows = []
    for key, name in names.items():
        row: dict[str, Any] = {"name": name, "you": bool(me) and key == me, "ais": []}
        ais: dict[str, dict[str, int]] = defaultdict(lambda: dict.fromkeys(MEASURES, 0))
        for m in MEASURES:
            cards = _person_cards(got, m, key)
            hand = sum(w["hand"] for w in cards.values())
            row[m] = {"total": len(cards), "hand": hand, "ai": len(cards) - hand, "before": len(_person_cards(old, m, key)), "cards": sorted(cards)}
            for w in cards.values():
                if not w["hand"]:
                    ais[w["ai"] or "AI not named"][m] += 1
        freed = {c for d, cs in got["freed"].items() if got["decided"][d]["key"] == key for c in cs}
        row["freed"] = {"total": len(freed), "cards": sorted(freed)}
        row["ais"] = [{"name": n, **{m: v[m] for m in MEASURES if m != "decided"}}
                      for n, v in sorted(ais.items(), key=lambda x: (-x[1][by], -sum(x[1].values()), x[0]))]
        rows.append(row)
    rows.sort(key=lambda r: (-r[by]["total"], r["name"].casefold()))
    for r in rows:                                       # the same count is the same place; nothing yet is no place at all
        r["place"] = 1 + sum(o[by]["total"] > r[by]["total"] for o in rows) if r[by]["total"] else None
    return rows


def _imports(got: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [{"text": f"{_n(len(ids), 'card')} imported from {src.title()}" + (f", {name}'s" if name else ""), "total": len(ids), "cards": sorted(ids)[:SHOWN]}
            for (src, name), ids in sorted(got["imports"].items(), key=lambda x: -len(x[1]))]


def _bulk_lines(got: Mapping[str, Any]) -> list[dict[str, Any]]:
    out = []
    for name, parts in got["bulk"].items():
        ids = set().union(*parts.values())
        said = ", ".join(f"{what} {len(c):,}" for what, c in sorted(parts.items(), key=lambda x: -len(x[1])))
        out.append({"text": f"{_n(len(ids), 'card')} changed in bulk by {name}", "detail": said, "total": len(ids), "cards": sorted(ids)[:SHOWN]})
    return sorted(out, key=lambda x: -x["total"])


def _record(since: float | None, start: float, zi: tzinfo) -> dict[str, Any]:
    if since is None:
        return {"since": None, "partly_old": True, "text": "The record does not yet say who is behind each change, so only names written before are shown."}
    day = datetime.fromtimestamp(since, zi)
    text = f"Since {day.day} {day:%B %Y} every change records the person and the AI behind it."
    if start < since:
        text += " Before that, only a name the server signed counts, and by hand or by AI is read from that name."
    return {"since": since, "partly_old": start < since, "text": text}


def _highlights(rec: Record, got: Mapping[str, Any], trail: Mapping[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Up to four good things, each with its reason, and only when the record shows them."""
    out = []

    def add(kind: str, title: str, card: str | None, why: str) -> None:
        out.append({"kind": kind, "title": title, "card": card, "card_title": rec.cards[card]["title"] if card else None, "why": why})

    def whose(w: Mapping[str, Any]) -> str:
        return rec.who.label(w) if w["name"] else ""
    best = max(((len(cs), d) for d, cs in got["freed"].items() if got["decided"][d]["name"]), default=(0, ""))
    if best[0] >= 2:
        add("freed", "The answer that freed the most", best[1], f"{got['decided'][best[1]]['name']} answered it, and {_n(best[0], 'card')} could start.")
    aged = max(((rec.closed[c]["at"] - rec.cards[c]["created"], c) for c, w in got["finished"].items() if w["name"] and rec.cards[c]["created"] > 0), default=(0, ""))
    if aged[0] >= 14 * 86400:
        add("oldest", "The oldest card finished", aged[1], f"It had been open for {int(aged[0] // 86400)} days. Delivered by {whose(got['finished'][aged[1]])}.")
    passed = []
    for card, w in got["finished"].items():
        for e in trail.get(card, ()):
            giver = rec.who(e["raw"], e["actor"]) if e["kind"] == "handover" else NOBODY
            if giver["name"] and w["name"] and giver["key"] != w["key"] and e["at"] <= rec.closed[card]["at"]:
                passed.append((rec.closed[card]["at"] - e["at"], card, giver))
    if passed:
        took, card, giver = min(passed, key=lambda x: (x[0], x[1]))
        add("handover", "A hand-over that worked", card, f"{whose(giver)} left a hand-over note, and {whose(got['finished'][card])} finished it "
                                                        + (f"{_n(int(took // 86400), 'day')} later." if took >= 86400 else "within a day."))
    pairs: dict[tuple[str, str], set[str]] = defaultdict(set)
    for (key, card), w in got["helped"].items():
        owner = rec.cards[card]["maker"]
        if owner["name"] and owner["key"] != key:
            pairs[(w["name"], owner["name"])].add(card)
    if pairs:
        (helper, owner_name), ids = max(pairs.items(), key=lambda x: (len(x[1]), x[0]))
        if len(ids) >= 2:
            add("helped", "A good neighbour", None, f"{helper} moved on {len(ids):,} of {owner_name}'s cards.")
    return out


def _change(now: int, before: int, running: bool) -> str:
    """Up is said as a number; anything else only says what the week before had."""
    then = "this time last week" if running else "the week before"
    return f"{now - before:,} more than {then}" if now > before else f"the same as {then}" if now == before else f"{before:,} {then}"


def _plain(text: Any) -> str:
    """A name or a title inside Markdown: nothing in it may mention, link, format or break a table."""
    return re.sub(r"([\\`*_\[\]<>|#~])", r"\\\1", " ".join(str(text).split())).replace("@", "@\u200b")


def markdown(d: Mapping[str, Any]) -> str:
    """The week as a short text to paste in a chat."""
    t = d["team"]
    lines = [f"**{'This week' if d['running'] else 'The week'} on {_plain(d['project'] or 'all boards')}**, {d['days']}" + (" (so far)" if d["running"] else ""), ""]
    if d["quiet"]:
        lines.append("A quiet week: nothing finished, filed or decided" + (" yet." if d["running"] else "."))
    else:
        lines.append("Together: " + " · ".join(f"{NAMES[m].lower()} **{t[m]['total']:,}**" for m in MEASURES)
                     + (f" · freed **{t['freed']['total']:,}**" if t["freed"]["total"] else ""))
        if t[d["by"]]["total"]:
            lines.append(f"{NAMES[d['by']]}: {_change(t[d['by']]['total'], t[d['by']]['before'], d['running'])}.")
    if d["people"]:
        lines.append("")
    for r in d["people"]:
        said = [f"{NAMES[m].lower()} {r[m]['total']:,}" + (f" ({r[m]['hand']:,} by hand, {r[m]['ai']:,} by AI)" if r[m]["hand"] and r[m]["ai"] else
                " by AI" if r[m]["ai"] else "") + (f" (freeing {r['freed']['total']:,})" if m == "decided" and r["freed"]["total"] else "")
                for m in (d["by"], *[m for m in MEASURES if m != d["by"]]) if r[m]["total"]]
        lines.append(f"- **{_plain(r['name'])}**: {', '.join(said)}")
    n, a = d["unnamed"], d["automation"]
    apart = [f"{n[m]['total'] + a.get(m, {'total': 0})['total']:,} {NAMES[m].lower()}" for m in ("finished", "created", "decided")
             if n[m]["total"] + a.get(m, {"total": 0})["total"]]
    if apart:
        lines.append(f"- No person recorded: {', '.join(apart)}")
    if d["highlights"]:
        lines += ["", *[f"- {h['title']}: " + (f"“{_plain(h['card_title'])}”. " if h["card"] else "") + _plain(h["why"]) for h in d["highlights"]]]
    rest = [_plain(x["text"]) for x in d["imports"]] + ([f"{_n(d['bulk_total'], 'card')} changed in bulk"] if d["bulk_total"] else [])
    if rest:
        lines += ["", f"Counted apart: {'; '.join(rest)}."]
    return "\n".join(lines) + "\n"
