"""The leaderboard: who moved the work in one week, month or year, and how. Read only.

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

The whole record is counted once (``Record``) into pieces that each have one moment: the last time a card was finished, when it was
filed, when it was answered, the first time a person helped it. A period, its chart and the calendar are cuts of those same pieces,
so the days of a month add up to the month and the months to the year. ``_record_of`` keeps the count until anything is written.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any, Iterable, Mapping

from . import board_settings, people, who

SETTING = "leaderboard"          # board_settings: {"on": false} switches it off for the installation
BURST, GAP = 20, 60.0            # so many cards, each within so many seconds of the last: one bulk change
ANSWER_PACE = 5.0                # a person may clear an inbox in one sitting; faster than this per answer nobody read them
SHOWN = 200                      # an import or a bulk line names at most this many of its cards; its number is always the whole
LISTED = 1000                    # and a count names at most this many, the newest
PERIODS = ("week", "month", "year")
COLOURS = 8                      # people the charts can tell apart; whoever came later shares one line, "Others"
TREND = 12                       # weeks in the small line of a person's row
MILESTONES = (10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10_000, 25_000, 50_000, 100_000)
MEASURES = ("finished", "created", "decided", "helped")
NAMES = {"finished": "Finished", "created": "Created", "decided": "Decided", "helped": "Helped"}
RULES = {
    "finished": "Cards that ended done, once each, for whoever delivered them or whose AI did; reopened, rejected and "
                "bulk-closed cards do not count.",
    "created": "Cards filed and still wanted; rejected or joined cards, imports and bulk filing do not count.",
    "decided": "Decisions a person answered and did not withdraw; an AI cannot score here.",
    "helped": "Other people's cards moved on with evidence, an opinion, an answer, a hand-over or a review, each counted once for each "
              "helper, the first time; your own cards, and cards whose owner is not recorded, do not count.",
}
FREED_RULE = "Cards that waited for that answer and for nothing else when it came."
OPEN_RULE = "Every card that was not done or rejected at the end of that day, imports and bulk edits too, so it can move when the bars do not."
BULK_RULE = f"{BURST} or more cards changed the same way, each less than a minute after the last. They never lift a rank. " \
            "Work that was handed in card by card still counts when it was accepted in one go."

_KINDS = ("status", "act.done", "act.back", "act.other", "act.trash", "claimed", "decided", "meta", "priority", "edited")
_HELP_NOTE = ("**Answer:**", "**Back to the agents.**\n", "**Something else", "Suggests ")   # the notes the board writes for a person
_AN_AI = re.compile(r"claude|codex|copilot|gpt|gemini|qwen|llama|mistral|deepseek|gemma|\bphi", re.I)
_A_MODEL = re.compile(r"\d|^(claude|opus|sonnet|haiku|fable|codex|copilot|gpt|gemini)$", re.I)     # not the name somebody gave a session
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
        if not m or not 1970 <= int(m.group(1)) <= 9000:
            raise ValueError
        monday = date.fromisocalendar(int(m.group(1)), int(m.group(2)), 1)
    except ValueError:
        raise LeadersError(f"{week[:20]!r} is not a week; write it as 2026-W53") from None
    if monday > today:
        raise LeadersError(f"{name_of(monday)} has not started yet")
    return monday


def name_of(monday: date) -> str:
    y, w, _ = monday.isocalendar()
    return f"{y}-W{w:02d}"


def period_of(period: str | None, at: str | None) -> str:
    """Which kind of period was asked for: said, or read from the way ``at`` is written."""
    at = (at or "").strip()
    meant = "year" if re.fullmatch(r"\d{4}", at) else "month" if re.fullmatch(r"\d{4}-\d{1,2}", at) else "week" if at else ""
    period = (period or "").strip().lower() or meant or "week"
    if period not in PERIODS:
        raise LeadersError(f"period is one of {', '.join(PERIODS)}")
    return period


def first_day(period: str, at: str | None, today: date) -> date:
    """The first day of the week, month or year named by ``at`` (2026-W53, 2026-12, 2026), or of the one that is running."""
    at = (at or "").strip()
    if period == "week":
        return monday_of(at, today)
    if not at:
        return today.replace(day=1) if period == "month" else today.replace(month=1, day=1)
    m = re.fullmatch(r"(\d{4})-(\d{1,2})" if period == "month" else r"(\d{4})", at)
    try:
        if not m or not 1970 <= int(m.group(1)) <= 9000:
            raise ValueError
        day = date(int(m.group(1)), int(m.group(2)) if period == "month" else 1, 1)
    except ValueError:
        raise LeadersError(f"{at[:20]!r} is not a {period}; write it as {'2026-12' if period == 'month' else '2026'}") from None
    if day > today:
        raise LeadersError(f"{_title(period, day)} has not started yet")
    return day


def _step(period: str, day: date, n: int) -> date:
    """The first day of the period ``n`` periods on from the one that starts on ``day``."""
    if period == "week":
        return day + timedelta(days=7 * n)
    if period == "year":
        return day.replace(year=day.year + n)
    months = day.year * 12 + day.month - 1 + n
    return date(months // 12, months % 12 + 1, 1)


def _start(period: str, day: date) -> date:
    return day - timedelta(days=day.weekday()) if period == "week" else day.replace(day=1) if period == "month" else day.replace(month=1, day=1)


def _at(period: str, day: date) -> str:
    return name_of(day) if period == "week" else f"{day:%Y-%m}" if period == "month" else f"{day.year}"


def _title(period: str, day: date) -> str:
    return f"Week {day.isocalendar()[1]}" if period == "week" else f"{day:%B %Y}" if period == "month" else f"{day.year}"


def _day(day: date) -> str:
    return f"{day.day} {day:%B}"


def _same_moment(period: str, now: datetime) -> datetime:
    """This moment one period ago, by the clock on the wall; a day the month before does not have is its end."""
    now = now.replace(tzinfo=None)
    if period == "week":
        return now - timedelta(days=7)
    first = _step(period, _start(period, now.date()), -1)
    try:
        return now.replace(year=first.year, month=first.month if period == "month" else now.month)
    except ValueError:
        return datetime.combine(_step("month", first if period == "month" else first.replace(month=now.month), 1), datetime.min.time())


def _midnight(day: date, tz: tzinfo) -> float:
    return datetime(day.year, day.month, day.day, tzinfo=tz).timestamp()


def _days(period: str, monday: date) -> str:
    if period != "week":
        return _title(period, monday)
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
    """The whole record, read and counted once. It knows nothing of who is asking: ``Scope`` keeps to what they may see."""

    def __init__(self, conn: sqlite3.Connection):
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
                "project": project, "source": source,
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
            conn, f"SELECT id, at, actor, card, kind, who, data FROM events WHERE kind IN ({','.join('?' * len(_KINDS))}) ORDER BY id", _KINDS)]
        self.notes = [dict(zip(("id", "at", "actor", "card", "kind", "raw", "head"), r)) for r in _rows(
            conn, "SELECT id, at, author, task_id, kind, who, substr(body, 1, 40) FROM task_comments WHERE kind != 'event' ORDER BY at")]
        for e in self.events:
            e["to"], e["from"] = self._move(e)
        self.closed: dict[str, dict[str, Any]] = {}             # each card's last move to a closed state
        self.answers: dict[str, dict[str, Any]] = {}            # and its last answer
        for e in self.events:
            if e["to"] in ("done", "rejected") or e["kind"] == "decided":
                self.closed[e["card"]] = e
            if e["kind"] == "decided":
                self.answers[e["card"]] = e
        self.batches = _rows(conn, "SELECT i.card, b.at FROM bulk_items i JOIN bulk_batches b ON b.id = i.batch WHERE b.kind = 'changes'")
        self.since = next(iter(_rows(conn, "SELECT at FROM events WHERE who IS NOT NULL ORDER BY at LIMIT 1")), (None,))[0]
        # From here on every change of a card is in the ledger; what is older was rebuilt from the timeline and has gaps.
        self.live = next(iter(_rows(conn, "SELECT at FROM events WHERE data NOT LIKE '%\"backfilled\"%' ORDER BY at LIMIT 1")), (None,))[0]
        self.touched: dict[str, float] = {}                     # when somebody first did something with a card that was already filed
        for x in (*self.events, *self.notes):
            self.touched[x["card"]] = min(x["at"], self.touched.get(x["card"], x["at"]))
        self._bulk()
        self._count()
        self._open()
        del self.conn, self.notes, self.batches                 # it outlives this connection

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
        """Claims, moves and evidence of these cards, oldest first."""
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

    # ── the pieces: (when, card, who) by measure
    def _count(self) -> None:
        self.pieces: dict[str, list[tuple[float, str, dict[str, Any]]]] = {m: [] for m in MEASURES}
        self.imports = [(c["created"], c["id"], c["source"], c["maker"]["name"]) for c in self.cards.values() if c["source"]]
        self.pieces["created"] = [(c["created"], c["id"], c["maker"]) for c in self.cards.values()
                                  if not c["source"] and c["wanted"] and ("card", c["id"]) not in self.in_bulk]
        done = {e["card"]: e for e in self.closed.values() if e["to"] == "done" and (c := self.cards.get(e["card"])) and c["status"] == "done"
                and c["wanted"] and not c["decision"]}
        self.trail = self.trails(list(done))
        self.by: dict[str, dict[str, Any]] = {}                 # who delivered each finished card
        for card, e in done.items():
            ok, by = self.delivered(self.cards[card], e, self.trail.get(card, []))
            if ok:
                self.by[card] = by
                self.pieces["finished"].append((e["at"], card, by))
        self.freeing: dict[str, list[str]] = {}
        self.by_ai: list[tuple[float, str]] = []
        for card, e in self.answers.items():
            c = self.cards.get(card)
            if not c or not c["answered"] or c["status"] == "rejected" or ("event", e["id"]) in self.in_bulk:
                continue
            by = self.who(e["raw"], e["actor"])
            if by["ai"] or by["auto"] or (by["name"] and not by["hand"]) or (e["raw"] and not by["hand"]):
                self.by_ai.append((e["at"], card))
                continue
            self.pieces["decided"].append((e["at"], card, by))
            self.freeing[card] = self.freed(card, e["at"])
        self._helped()
        for rows in self.pieces.values():
            rows.sort(key=lambda x: (x[0], x[1]))
        # A person keeps one colour in every chart: their place in the order they first turned up in, for everyone who looks.
        first: dict[str, float] = {}
        for rows in self.pieces.values():
            for at, _, w in rows:
                if w["key"]:
                    first[w["key"]] = min(at, first.get(w["key"], at))
        self.slot = {key: n for n, key in enumerate(sorted(first, key=lambda k: (first[k], k)))}

    def _open(self) -> None:
        """When each card opened and closed, (when, +1 or -1), from the moment the ledger writes every change: before it, nobody can say."""
        self.opened: dict[str, list[tuple[float, int]]] = {}
        if self.live is None:
            return
        moves: dict[str, list[tuple[float, str, str]]] = defaultdict(list)
        for e in self.events:
            if e["at"] >= self.live and (e["to"] or e["kind"] == "decided"):
                moves[e["card"]].append((e["at"], e["from"] or "todo", e["to"] or "done"))
        for c in self.cards.values():
            rows = moves.get(c["id"], [])
            was = (rows[0][1] if rows else c["status"]) not in ("done", "rejected")
            steps = [(max(c["created"], self.live), 1)] if was else []
            for at, _, to in rows:
                if was != (to not in ("done", "rejected")):
                    was = not was
                    steps.append((at, 1 if was else -1))
            self.opened[c["id"]] = steps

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
        return [c["id"] for c in self.waiting.get(decision, ()) if c["created"] <= at and not self._shut(c["id"], at)
                and all(b == decision or self._shut(b, at) for b in c["blocked_by"])]

    def _helped(self) -> None:
        claims: dict[str, set[str]] = defaultdict(set)
        for e in self.events:
            if e["kind"] == "claimed":
                claims[e["card"]].add(self.who(e["raw"], e["actor"])["key"])
        helped: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}

        def add(row: Mapping[str, Any], ref: tuple) -> None:
            c, by = self.cards.get(row["card"]), self.who(row["raw"], row["actor"])
            if not c or not by["key"] or ref in self.in_bulk:
                return
            theirs = {c["maker"]["key"], (c["holder"] or NOBODY)["key"], self.by.get(c["id"], NOBODY)["key"], *claims.get(c["id"], ())} - {""}
            if theirs and by["key"] not in theirs:
                at, was = helped.get((by["key"], c["id"]), (row["at"], by))
                helped[(by["key"], c["id"])] = (min(at, row["at"]), was if was["hand"] else by)      # helped both ways: once, by hand
        for n in self.notes:
            if n["kind"] in ("evidence", "opinion", "handover") or (n["kind"] == "note" and str(n["head"]).startswith(_HELP_NOTE)):
                add(n, ("note", n["id"]))
        for e in self.events:
            if e["from"] == "needs-review" and e["to"] in ("done", "todo", "in-progress"):
                add(e, ("event", e["id"]))
        self.pieces["helped"] = [(at, card, by) for (_, card), (at, by) in helped.items()]


_KEPT: dict[str, tuple[tuple, Record]] = {}
_KEEP = threading.Lock()


def _record_of(db_path: str, conn: sqlite3.Connection) -> Record:
    """The counted record, kept until the store changes: any write to it, by anybody, clears it. The store stays the only source."""
    def stat(path: str) -> tuple[int, int]:
        try:
            st = os.stat(path)
            return st.st_mtime_ns, st.st_size
        except OSError:
            return 0, 0
    mark = (stat(db_path), stat(db_path + "-wal"), *(next(iter(_rows(conn, f"SELECT max(rowid), count(*) FROM {t}")), None) for t in ("events", "task_comments")))
    with _KEEP:                                              # one count at a time: whoever waited finds it ready
        kept = _KEPT.get(db_path)
        if kept is None or kept[0] != mark:
            kept = (mark, Record(conn))
            _KEPT.pop(db_path, None)
            _KEPT[db_path] = kept
            while len(_KEPT) > 4:
                del _KEPT[next(iter(_KEPT))]
        return kept[1]


class Scope:
    """The pieces on the boards one caller may see."""

    def __init__(self, rec: Record, sees: Any):
        self.rec, ok = rec, {}
        for c in rec.cards.values():
            if c["project"] not in ok:
                ok[c["project"]] = sees(c["project"])
        self.seen = {c["id"] for c in rec.cards.values() if ok[c["project"]]}
        self.pieces = {m: [x for x in rows if x[1] in self.seen] for m, rows in rec.pieces.items()}
        filed = [rec.cards[c]["created"] for c in self.seen if rec.cards[c]["created"] > 0]
        self.first = min(filed, default=None)
        self.began = min((rec.touched[c] for c in self.seen if c in rec.touched and rec.touched[c] > 0), default=self.first)

    def cut(self, start: float, end: float) -> dict[str, Any]:
        """{measure: {card: who}}, helped as {(person, card): who}, and what stands apart, for one stretch of time."""
        rec, seen = self.rec, self.seen
        got: dict[str, Any] = {m: {c: w for at, c, w in self.pieces[m] if start <= at < end} for m in MEASURES if m != "helped"}
        got["helped"] = {(w["key"], c): w for at, c, w in self.pieces["helped"] if start <= at < end}
        got["freed"] = {d: [c for c in rec.freeing.get(d, ()) if c in seen] for d in got["decided"]}
        got["by_ai"] = {c for at, c in rec.by_ai if c in seen and start <= at < end}
        got["imports"], got["bulk"] = defaultdict(set), defaultdict(lambda: defaultdict(set))
        for at, c, source, name in rec.imports:
            if c in seen and start <= at < end:
                got["imports"][(source, name)].add(c)
        for what, at, c, by in rec.bulk:
            if c in seen and start <= at < end:
                got["bulk"][rec.who.label(by)][what].add(c)
        return got

    def open_at(self, moments: list[float]) -> list[int | None]:
        """Open cards at each moment, or None where the ledger cannot say."""
        steps = sorted(s for c in self.seen for s in self.rec.opened.get(c, ()))
        when, total, sums = [s[0] for s in steps], 0, []
        for _, n in steps:
            total += n
            sums.append(total)
        live = self.rec.live
        return [None if live is None or m < live else sums[i - 1] if (i := bisect_right(when, m)) else 0 for m in moments]


# ── the answer ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def _cards(got: Mapping[str, Any], measure: str) -> list[str]:
    return sorted({k[1] for k in got["helped"]} if measure == "helped" else got[measure])


def _person_cards(got: Mapping[str, Any], measure: str, key: str) -> dict[str, dict[str, Any]]:
    if measure == "helped":
        return {k[1]: w for k, w in got["helped"].items() if k[0] == key}
    return {c: w for c, w in got[measure].items() if w["key"] == key}


def _n(n: int, one: str, many: str | None = None) -> str:
    return f"{n:,} {one if n == 1 else many or one + 's'}"


def leaderboard(db_path: str, week: str | None = None, project: str | None = None, person: Mapping[str, Any] | None = None,
                tz: str | None = None, by: str | None = None, now: float | None = None, period: str | None = None,
                at: str | None = None) -> dict[str, Any]:
    """One week, month or year for one board, or for every board ``person`` may open (None: the operator, who sees them all)."""
    if not is_on(db_path):
        raise Off()
    by = by or "finished"
    if by not in MEASURES:
        raise LeadersError(f"by is one of {', '.join(MEASURES)}")
    if week and (at or (period or "week") != "week"):
        raise LeadersError("Say week, or period and at, not both")
    if project and person is not None and not people.sees(person, project):
        raise Hidden("Not found")
    now = time.time() if now is None else now
    zi, tz_name = zone(tz)
    clock = datetime.fromtimestamp(now, zi)
    today = clock.date()
    period = period_of(period, week or at)
    first, this = first_day(period, week or at, today), first_day(period, None, today)
    after, before = _step(period, first, 1), _step(period, first, -1)
    start, end, was = _midnight(first, zi), _midnight(after, zi), _midnight(before, zi)
    running = first == this
    # A period that is still running is compared with the same moment of the one before, by the clock on the wall.
    until = min(_same_moment(period, clock).replace(tzinfo=zi).timestamp(), start) if running else start

    conn = sqlite3.connect(db_path, timeout=5)
    try:
        rec = _record_of(db_path, conn)
    finally:
        conn.close()
    scope = Scope(rec, lambda p: (not project or p == project) and (person is None or people.sees(person, p)))
    got, old = scope.cut(start, end), scope.cut(was, until)
    me = ""
    if person:
        me = rec.who(json.dumps({"person": person.get("name") or "", "pid": who.pid(person.get("login")), "hand": True}), "")["key"]
    known = scope.began is not None and scope.began < until            # is there anything before this to compare with?
    cuts = _Cuts(period, first, clock, zi, scope)
    rows = _people(got, old, by, me, rec, cuts)
    nobody = {m: sorted(c for c, w in got[m].items() if not w["key"] and not w["auto"]) for m in ("finished", "created", "decided")}
    auto = {m: sorted(c for c, w in got[m].items() if w["auto"]) for m in ("finished", "created")}
    freed = {c for d in got["freed"].values() for c in d}

    def listed(ids: Iterable[str]) -> list[str]:
        ids = sorted(ids)
        return ids if len(ids) <= LISTED else sorted(sorted(ids, key=lambda c: -rec.cards[c]["updated"])[:LISTED])
    last_day = after - timedelta(days=1)
    out: dict[str, Any] = {
        "period": period, "at": _at(period, first), "name": _title(period, first), "days": _days(period, first), "start": start, "end": end,
        "tz": tz_name, "running": running, **({"week": name_of(first)} if period == "week" else {}),
        "earlier": _at(period, before) if scope.first is not None and scope.first < start else None, "later": None if running else _at(period, after),
        "switch": {k: "" if running else _at(k, _start(k, last_day)) for k in PERIODS},
        "project": project, "by": by, "measures": [{"key": m, "name": NAMES[m], "rule": RULES[m]} for m in MEASURES],
        "team": {**{m: {"total": len(got[m]), "before": len(old[m]) if known else None, "cards": listed(_cards(got, m)),
                        "change": _change(len(got[m]), len(old[m]), running, period) if known else "nothing recorded before it to compare with"}
                    for m in MEASURES},
                 "freed": {"total": len(freed), "cards": listed(freed)}},
        "people": rows,
        "names": {f"p{rec.slot[w['key']]}": w["name"] for x in scope.pieces.values() for _, _, w in x if w["key"]},
        "unnamed": {m: {"total": len(v), "cards": listed(v)} for m, v in nobody.items()},
        "automation": {m: {"total": len(v), "cards": listed(v)} for m, v in auto.items()},
        "answered_by_ai": {"total": len(got["by_ai"]), "cards": sorted(got["by_ai"])},
        "imports": _imports(got), "bulk": _bulk_lines(got), "bulk_rule": BULK_RULE, "freed_rule": FREED_RULE,
        "bulk_total": len(set().union(*(c for parts in got["bulk"].values() for c in parts.values()))),
        "highlights": (_firsts(scope, cuts, by, running, period) + _highlights(rec, got, rec.trail))[:4],
        "record": _record(rec.since, start, zi, scope.began),
        "series": cuts.series(by, was if known else None), "calendar": cuts.calendar(by), "flow": cuts.flow(), "ai": cuts.ai(got),
    }
    for r in rows:
        for m in MEASURES:
            r[m]["cards"] = listed(r[m]["cards"])
    out["quiet"] = not any(out["team"][m]["total"] for m in MEASURES)
    out["no_record"] = out["quiet"] and (scope.began is None or end <= scope.began)
    if running:                                               # a Monday morning shows what last week came to
        last = scope.cut(was, start)
        out["last"] = {"at": _at(period, before), **{m: len(last[m]) for m in MEASURES}}
    out["text"] = markdown(out)
    return out


# ── the charts: the same pieces, cut by day or by month ─────────────────────────────────────────────────────────────────
class _Cuts:
    """The bars of one period: seven days, the days of a month, or the months of a year. A bar the record cannot speak for is
    ``none`` and one that has not come yet is ``later``; neither is a zero."""

    def __init__(self, period: str, first: date, clock: datetime, zi: tzinfo, scope: Scope):
        self.period, self.first, self.scope, self.zi, self.now = period, first, scope, zi, clock.timestamp()
        self.today, self.unit = clock.date(), "month" if period == "year" else "day"
        end = _step(period, first, 1)
        self.edges = [first]
        while self.edges[-1] < end:
            self.edges.append(_step("month", self.edges[-1], 1) if self.unit == "month" else self.edges[-1] + timedelta(days=1))
        self.marks = [_midnight(d, zi) for d in self.edges]

    def slot_of(self, at: float) -> int | None:
        n = bisect_right(self.marks, at) - 1
        return n if 0 <= n < len(self.marks) - 1 else None

    def state(self, start: float, end: float, total: int) -> str:
        began = self.scope.began
        return "later" if start > self.now else "none" if not total and (began is None or end <= began) else "now" if end > self.now else "ok"

    def count(self, measure: str, pick: Any = None) -> list[int]:
        out = [0] * (len(self.marks) - 1)
        for at, _, w in self.scope.pieces[measure]:
            n = self.slot_of(at)
            if n is not None and (pick is None or pick(w)):
                out[n] += 1
        return out

    def _label(self, day: date) -> tuple[str, str]:
        if self.unit == "month":
            return f"{day:%b}", f"{day:%B %Y}"
        return (f"{day:%a} {day.day}" if self.period == "week" else str(day.day)), f"{day:%A} {_day(day)}"

    def series(self, by: str, was: float | None) -> dict[str, Any]:
        """The chosen measure over the period, bar by bar, stacked by person."""
        slots, size = self.scope.rec.slot, len(self.marks) - 1
        lines: dict[Any, list[int]] = defaultdict(lambda: [0] * size)
        names: dict[Any, str] = {}
        cards: list[list[str]] = [[] for _ in range(size)]
        for at, card, w in self.scope.pieces[by]:
            n = self.slot_of(at)
            if n is None:
                continue
            slot = slots[w["key"]] if w["key"] else 0
            line = (2, "auto") if w["auto"] else (2, "none") if not w["key"] else (1, "others") if slot >= COLOURS else (0, slot)
            names.setdefault(line, w["name"])
            lines[line][n] += 1
            cards[n].append(card)
        before: list[int | None] = [None] * size
        if was is not None:
            edges = [_step(self.period, self.first, -1)]
            while edges[-1] < self.first:
                edges.append(_step("month", edges[-1], 1) if self.unit == "month" else edges[-1] + timedelta(days=1))
            marks = [_midnight(d, self.zi) for d in edges]
            sums = [0] * (len(marks) - 1)
            for at, _, _ in self.scope.pieces[by]:
                n = bisect_right(marks, at) - 1
                if 0 <= n < len(sums):
                    sums[n] += 1
            for n, total in enumerate(sums[:size]):
                before[n] = total if self.state(marks[n], marks[n + 1], total) != "none" else None
        totals = [sum(v[n] for v in lines.values()) for n in range(size)]
        bars = []
        for n, day in enumerate(self.edges[:-1]):
            short, name = self._label(day)
            bars.append({"label": short, "name": name, "total": totals[n], "before": before[n], "state": self.state(self.marks[n], self.marks[n + 1], totals[n]),
                         "at": _at("month", day) if self.unit == "month" else name_of(day), "day": day.isoformat(),
                         **({"cards": sorted(set(cards[n]))} if self.unit == "day" else {})})
        said = {"others": "Others", "none": "No person recorded", "auto": "Automation"}
        out = [{"id": f"p{k[1]}" if k[0] == 0 else k[1], "slot": k[1] if k[0] == 0 else None, "name": names[k] if k[0] == 0 else said[k[1]], "values": lines[k]}
               for k in sorted(lines, key=lambda k: (k[0], str(k[1]) if k[0] == 2 else k[1]))]
        return {"by": by, "unit": self.unit, "bars": bars, "lines": out, "title": self._say(by, totals, bars), "began": self._began()}

    def _began(self) -> dict[str, Any] | None:
        """Where in this period the record starts, when it starts inside it."""
        began = self.scope.began
        n = self.slot_of(began) if began is not None else None
        if n is None or began is None:
            return None
        day = datetime.fromtimestamp(began, self.zi).date()
        return {"bar": n, "text": f"The record starts {_day(day)}"} if n or day > self.first else None

    def _say(self, by: str, totals: list[int], bars: list[dict[str, Any]]) -> str:
        what, total = f"{NAMES[by]} by {self.unit}", sum(totals)
        if not total:
            return f"{what}: nothing" + (" yet" if bars[-1]["state"] in ("later", "now") else "")
        most = max(totals)
        top = [b["name"] for b in bars if b["total"] == most]
        if self.unit == "month":
            top = [t.rsplit(" ", 1)[0] for t in top]
        return f"{what}: {total:,}" + (f", most on {top[0]} ({most:,})" if len(top) == 1 and self.unit == "day" and total > most else
                                       f", most in {top[0]} ({most:,})" if len(top) == 1 and total > most else f", all {'on' if self.unit == 'day' else 'in'} {top[0]}" if total == most else "")

    def calendar(self, by: str) -> dict[str, Any]:
        """Every day of the year this period lies in, for the chosen measure: a number, or None for no record or not yet."""
        middle = self.first + timedelta(days=3) if self.period == "week" else self.first
        first = date(middle.year, 1, 1)
        size = (date(middle.year + 1, 1, 1) - first).days
        marks = [_midnight(first + timedelta(days=n), self.zi) for n in range(size + 1)]
        totals: list[int | None] = [0] * size
        for at, _, _ in self.scope.pieces[by]:
            n = bisect_right(marks, at) - 1
            if 0 <= n < size:
                totals[n] = (totals[n] or 0) + 1
        total, most = sum(x or 0 for x in totals), max(x or 0 for x in totals)
        top = first + timedelta(days=totals.index(most))
        totals = [x if self.state(marks[n], marks[n + 1], x or 0) in ("ok", "now") else None for n, x in enumerate(totals)]
        began = self.scope.began
        day = datetime.fromtimestamp(began, self.zi).date() if began is not None else None
        return {"year": middle.year, "days": totals, "today": (self.today - first).days if self.today.year == middle.year else None,
                "from": max(0, (self.first - first).days), "to": min(size, (self.edges[-1] - first).days),
                "began": day.isoformat() if day and day.year == middle.year else None,
                "title": f"{NAMES[by]} in {middle.year}, day by day: " + (f"{total:,}, the busiest day was {_day(top)} ({most:,})" if total else "nothing yet"),
                "note": f"The record starts {_day(day)}; hollow days before it have no record, which is not the same as zero." if day and day.year == middle.year and day > first else ""}

    def flow(self) -> dict[str, Any]:
        """Created against finished, and how many cards were open at the end of each bar."""
        ends = [min(m, self.now) for m in self.marks[1:]]
        opened: list[int | None] = [x if self.marks[n] <= self.now else None for n, x in enumerate(self.scope.open_at(ends))]
        created, finished = self.count("created"), self.count("finished")
        known = [x for x in opened if x is not None]
        live = self.scope.rec.live
        base = next(iter(self.scope.open_at([self.marks[0]])), None)
        a, b = sum(created), sum(finished)
        title = f"{b:,} finished against {a:,} created" + (": more was finished than filed" if b > a else "")
        said = ""
        if known:
            then = base if base is not None else known[0]
            said = f"{_n(known[-1], 'open card')} " + ("now" if ends[-1] >= self.now else "at the end") + (
                f", {abs(known[-1] - then):,} {'fewer' if known[-1] < then else 'more'} than " + ("at the start" if base is not None else "when the count began") if known[-1] != then else "")
        since = datetime.fromtimestamp(live, self.zi).date() if live is not None else None
        return {"created": created, "finished": finished, "open": opened, "title": title, "open_title": said, "open_rule": OPEN_RULE,
                "open_since": f"Counted from {_day(since)} {since.year}, when the record began to keep every change." if since else ""}

    def ai(self, got: Mapping[str, Any]) -> dict[str, Any]:
        """Which AI delivered the finished cards, and by hand against by AI over time."""
        models: dict[str, int] = defaultdict(int)
        for w in got["finished"].values():
            if not w["hand"] and not w["auto"] and (w["ai"] or w["key"]):
                models[w["ai"] if _A_MODEL.search(w["ai"]) else "AI not named"] += 1
        by_ai = lambda w: not w["hand"] and not w["auto"] and bool(w["ai"] or w["key"])                # noqa: E731
        hand, ais, total = self.count("finished", lambda w: w["hand"]), self.count("finished", by_ai), len(got["finished"])
        a, h = sum(ais), sum(hand)
        rest = total - a - h
        return {"models": [{"name": k, "total": v} for k, v in sorted(models.items(), key=lambda x: (-x[1], x[0]))], "hand": hand, "ai": ais,
                "rest": self.count("finished", lambda w: not w["hand"] and not by_ai(w)), "total": total,
                "title": f"Of {_n(total, 'finished card')}, AI delivered {a:,} and people {h:,} by hand" + (f"; {rest:,} {'does' if rest == 1 else 'do'} not say" if rest else "") if total else "Nothing finished yet"}

    # ── bests: only against whole periods the record knows, and never fewer than two of them
    def totals(self, measure: str, period: str, key: str | None = None) -> dict[date, int]:
        """Each recorded period up to this one, and its total for everybody or one person."""
        began = self.scope.began
        if began is None:
            return {}
        day, out = _start(period, datetime.fromtimestamp(began, self.zi).date()), {}
        while day < self.edges[-1] and day <= self.today:
            out[day] = 0
            day = _step(period, day, 1)
        marks, days = [_midnight(d, self.zi) for d in out], list(out)
        for at, _, w in self.scope.pieces[measure]:
            n = bisect_right(marks, at) - 1
            if n >= 0 and at < self.marks[-1] and (key is None or w["key"] == key):
                out[days[n]] += 1
        return out

    def best(self, measure: str, key: str | None = None) -> bool:
        totals = self.totals(measure, self.period, key)
        earlier = [v for d, v in totals.items() if d < self.first]
        return len(earlier) >= 2 and max(earlier) > 0 and totals.get(self.first, 0) > max(earlier)

    def trend(self, measure: str, key: str) -> list[dict[str, Any]]:
        """The last whole weeks up to the end of this period. The running week is left out: half a week would look like a fall."""
        whole = [(d, v) for d, v in self.totals(measure, "week", key).items() if d + timedelta(days=7) <= min(self.today, self.edges[-1])]
        return [{"at": name_of(d), "total": v} for d, v in whole[-TREND:]] if len(whole) >= 3 else []


def _firsts(scope: Scope, cuts: _Cuts, by: str, running: bool, period: str) -> list[dict[str, Any]]:
    """Records and round numbers of the whole team."""
    out: list[dict[str, Any]] = []
    done = scope.pieces["finished"]
    passed = [n for n in MILESTONES if n <= len(done) and cuts.slot_of(done[n - 1][0]) is not None]
    if passed:
        card = done[passed[-1] - 1][1]
        out.append({"kind": "milestone", "title": f"The {passed[-1]:,}th finished card", "card": card, "card_title": scope.rec.cards[card]["title"],
                    "why": "Counted since the record began, everyone together."})
    if cuts.best(by):
        n = cuts.totals(by, period)[cuts.first]
        out.append({"kind": "record", "title": f"A record {period}" + (" already" if running else ""), "card": None, "card_title": None,
                    "why": f"{NAMES[by]}: {n:,}, more than in any {period} before it on this record."})
    return out


def _people(got: Mapping[str, Any], old: Mapping[str, Any], by: str, me: str, rec: Record, cuts: _Cuts) -> list[dict[str, Any]]:
    names = {w["key"]: w["name"] for m in MEASURES for w in got[m].values() if w["key"]}
    when = {c: at for at, c, _ in cuts.scope.pieces["finished"] if c in got["finished"]}
    rows = []
    for key, name in names.items():
        slot = rec.slot[key]
        row: dict[str, Any] = {"id": f"p{slot}", "slot": slot if slot < COLOURS else None, "name": name, "you": bool(me) and key == me, "ais": []}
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
        row["series"] = {"hand": cuts.count(by, lambda w, k=key: w["key"] == k and w["hand"]), "ai": cuts.count(by, lambda w, k=key: w["key"] == k and not w["hand"])}
        row["trend"], row["best"] = cuts.trend(by, key), cuts.best(by, key)
        mine = sorted(((when[c], c) for c in row["finished"]["cards"]), reverse=True)[:8]
        row["recent"] = [{"card": c, "title": rec.cards[c]["title"], "at": at, "ai": "" if got["finished"][c]["hand"] else got["finished"][c]["ai"] or "AI"} for at, c in mine]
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


def _record(since: float | None, start: float, zi: tzinfo, began: float | None) -> dict[str, Any]:
    first = datetime.fromtimestamp(began, zi) if began is not None else None
    starts = {"starts": began, "starts_text": f"The record starts {_day(first.date())} {first.year}." if first else "Nothing is recorded yet."}
    if since is None:
        return {**starts, "since": None, "partly_old": True, "text": "The record does not yet say who is behind each change, so only names written before are shown."}
    day = datetime.fromtimestamp(since, zi)
    text = f"Since {day.day} {day:%B %Y} every change records the person and the AI behind it."
    if start < since:
        text += " Before that, only a name the server signed counts, and by hand or by AI is read from that name."
    return {**starts, "since": since, "partly_old": start < since, "text": text}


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


def _change(now: int, before: int, running: bool, period: str) -> str:
    """Up is said as a number; anything else only says what the period before had."""
    then = f"this time last {period}" if running else f"the {period} before"
    return f"{now - before:,} more than {then}" if now > before else f"the same as {then}" if now == before else f"{before:,} {then}"


def _plain(text: Any) -> str:
    """A name or a title inside Markdown: nothing in it may mention, link, format or break a table."""
    return re.sub(r"([\\`*_\[\]<>|#~])", r"\\\1", " ".join(str(text).split())).replace("@", "@\u200b")


def markdown(d: Mapping[str, Any]) -> str:
    """The period as a short text to paste in a chat."""
    t, period = d["team"], d["period"]
    lines = [f"**{'This' if d['running'] else 'The'} {period} on {_plain(d['project'] or 'all boards')}**, {d['days']}" + (" (so far)" if d["running"] else ""), ""]
    if d["quiet"]:
        lines.append(f"A quiet {period}: nothing finished, filed or decided" + (" yet." if d["running"] else "."))
    else:
        lines.append("Together: " + " · ".join(f"{NAMES[m].lower()} **{t[m]['total']:,}**" for m in MEASURES)
                     + (f" · freed **{t['freed']['total']:,}**" if t["freed"]["total"] else ""))
        if t[d["by"]]["total"]:
            lines.append(f"{NAMES[d['by']]}: {t[d['by']]['change']}." if t[d["by"]]["before"] is not None else d["record"]["starts_text"])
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
