"""The leaderboard (total_recall.leaders): what counts, what stands apart, who may see it, the borders of a week, a month and a
year, and the charts, whose bars must add up to the table.

The store is written here row by row, with made-up people, so that every number can be checked by hand."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from starlette.testclient import TestClient

from total_recall import board_settings, bulk, leaders, people, task_events, task_notes, who
from total_recall.hive_server import make_hive_app

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("memory_explorer_leaders", ROOT / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

DAY = 86400.0
MON = datetime(2026, 12, 14, tzinfo=ZoneInfo("UTC")).timestamp()       # Monday of 2026-W51
NOW = MON + 9 * DAY                                                    # the Wednesday after
WEEK = "2026-W51"


class Store:
    def __init__(self, path: str):
        self.path, self.n, self.t = path, 0, MON + 3600
        with TestClient(make_hive_app(path)):
            pass                                                       # its start makes the task table
        task_notes._conn(path).close()
        self.db = sqlite3.connect(path)
        task_events.ensure(self.db)
        who.ensure(self.db)
        self.db.commit()
        self.login = {}
        for name in ("Maya", "Priya", "Sam"):
            self.login[name] = people.add_person(path, name, "maintainer", None, login=f"{name.lower()}@example.com")[0]["login"]

    def tick(self, at=None, step=600.0):
        if at is None:
            self.t += step
            return self.t
        return at

    def by(self, name="", ai="", hand=None, agent="", basis=who.SIGNED):
        return {"person": name, "pid": who.pid(self.login.get(name)), "ai": ai, "agent": agent or (f"claude-{ai}" if ai else ""), "basis": basis,
                "hand": (not ai) if hand is None else hand}

    def card(self, w=None, at=None, status="todo", project="web-app", title=None, created_by="agent", **meta):
        self.n += 1
        cid, at = f"card-{self.n:04d}", self.tick(at)
        self.db.execute("INSERT INTO tasks(id, title, description, status, priority, branch, created_at, updated_at, metadata_json) VALUES (?,?,'',?,10,'',?,?,?)",
                        (cid, title or f"Card {self.n}", status, at, at, json.dumps({"project": project, "created_by": created_by, **meta})))
        if w:
            who.write(self.db, cid, "made", {**w, "at": at})
        self.db.commit()
        return cid

    def event(self, card, kind, w=None, at=None, actor="api", **data):
        at = self.tick(at)
        token = who.CURRENT.set(w)
        try:
            task_events.record(self.db, kind, card, actor, {k.rstrip("_"): v for k, v in data.items()}, at=at)
        finally:
            who.CURRENT.reset(token)
        if data.get("to"):
            self.db.execute("UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?", (data["to"], at, card))
        self.db.commit()
        return at

    def move(self, card, to, w=None, at=None, was="in-progress", actor="api"):
        return self.event(card, "status", w, at, actor, from_=was, to=to)

    def decide(self, card, w=None, at=None, actor="api"):
        at = self.event(card, "decided", w, at, actor, choice="a")
        m = json.loads(self.db.execute("SELECT metadata_json FROM tasks WHERE id = ?", (card,)).fetchone()[0])
        m["decision"] = {"choice": "a", "by": actor, "at": at}
        self.db.execute("UPDATE tasks SET status = 'done', metadata_json = ? WHERE id = ?", (json.dumps(m), card))
        self.db.commit()

    def note(self, card, kind, w=None, body="text", at=None, author="api"):
        self.db.execute("INSERT INTO task_comments(id, task_id, at, author, kind, body, who) VALUES (?,?,?,?,?,?,?)",
                        (f"n{self.tick(None, 0.001)}", card, self.tick(at), author, kind, body, json.dumps(w) if w else None))
        self.db.commit()

    def finish(self, w, **kw):
        c = self.card(w, **kw)
        self.move(c, "done", w)
        return c

    def board(self, week=WEEK, **kw):
        return leaders.leaderboard(self.path, week, now=kw.pop("now", NOW), **kw)


@pytest.fixture()
def s(tmp_path, monkeypatch):
    for v in ("TR_BOARD_OWNERS", "TR_BOARD_GUEST_PROJECTS", "TR_BOARD_DESK_NAME", "TR_SERVER_MODE"):
        monkeypatch.delenv(v, raising=False)
    return Store(str(tmp_path / "t.db"))


def row(d, name):
    return next((r for r in d["people"] if r["name"] == name), None)


def score(d, name, measure):
    r = row(d, name)
    return r[measure]["total"] if r else 0


# ── what is counted ─────────────────────────────────────────────────────────────────────────────────────────────────────
def test_by_hand_and_by_ai_are_kept_apart_and_the_ais_stand_under_their_person(s):
    s.finish(s.by("Maya"))
    s.finish(s.by("Maya", ai="Opus 5.6"))
    s.finish(s.by("Maya", ai="Opus 5.6"))
    s.finish(s.by("Priya", ai="Sonnet 5.6"))
    d = s.board()
    r = row(d, "Maya")
    assert (r["finished"]["total"], r["finished"]["hand"], r["finished"]["ai"], r["place"]) == (3, 1, 2, 1)
    assert r["ais"] == [{"name": "Opus 5.6", "finished": 2, "created": 2, "helped": 0}]
    assert d["team"]["finished"]["total"] == 4 and row(d, "Priya")["place"] == 2


def test_the_same_card_moved_to_done_twice_counts_once_and_a_reopened_one_comes_off(s):
    w = s.by("Maya")
    twice = s.finish(w)
    s.move(twice, "in-progress", w, was="done")
    s.move(twice, "done", w)
    reopened = s.finish(w)
    s.move(reopened, "in-progress", w, was="done")
    d = s.board()
    assert row(d, "Maya")["finished"]["cards"] == [twice]
    assert d["team"]["finished"]["total"] == 1


def test_who_delivered_it_is_credited_not_who_accepted_it(s):
    ai, sam = s.by("Priya", ai="Opus 5.6"), s.by("Sam")
    c = s.card(s.by("Priya"))
    s.move(c, "needs-review", ai)
    s.move(c, "done", sam, was="needs-review")
    d = s.board()
    assert score(d, "Priya", "finished") == 1 and score(d, "Sam", "finished") == 0
    assert row(d, "Sam")["helped"]["cards"] == [c]                      # the review is help
    # a hand-in nobody signed, then closed by the pull request sync: the holder's name on the card decides
    c = s.card(claimed_by="claude-opus-5-6 (Priya)")
    s.move(c, "needs-review")
    s.move(c, "done", s.by(agent="pr-sync", basis=""), was="needs-review", actor="pr-sync")
    assert score(s.board(), "Priya", "finished") == 2


def test_automation_is_nobody_and_what_no_one_is_named_for_has_its_own_line(s):
    s.move(s.card(), "done", s.by(agent="pr-sync", basis=""), actor="pr-sync")
    s.move(s.card(claimed_by="loopd-20261215T1"), "done", s.by("Maya", agent="loopd", hand=False))
    s.move(s.card(), "done")
    d = s.board()
    assert d["people"] == [] and d["team"]["finished"]["total"] == 3
    assert d["automation"]["finished"]["total"] == 2 and d["unnamed"]["finished"]["total"] == 1


def test_the_lines_add_up_to_the_team(s):
    s.finish(s.by("Maya"))
    s.finish(s.by("Sam", ai="Opus 5.6"))
    s.move(s.card(), "done")
    d = s.board()
    for m in ("finished", "created"):
        assert d["team"][m]["total"] == sum(r[m]["total"] for r in d["people"]) + d["unnamed"][m]["total"] + d["automation"][m]["total"]


def test_created_counts_only_cards_still_wanted(s):
    w = s.by("Maya")
    keep = s.card(w)
    s.card(w, status="rejected")
    s.card(w, joined_into="card-0001")
    s.card(w, status="done", verdict={"verdict": "duplicate"})
    assert row(s.board(), "Maya")["created"]["cards"] == [keep]


# ── decided ─────────────────────────────────────────────────────────────────────────────────────────────────────────────
def decision(s, **kw):
    return s.card(kind="decide", options=[{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], **kw)


def test_an_ai_cannot_score_decided(s):
    s.decide(decision(s), s.by("Maya"), actor="Maya")
    s.decide(decision(s), s.by("Maya", ai="Opus 5.6"), actor="Maya")                    # her AI answered, signed with her name
    s.decide(decision(s), s.by("", agent="", basis="", hand=False), actor="Maya")       # the shared token, "by": "Maya"
    s.decide(decision(s), None, actor="claude-opus-5-6 (Maya)")                         # an old record of the same
    d = s.board()
    r = row(d, "Maya")
    assert (r["decided"]["total"], r["decided"]["hand"], r["decided"]["ai"]) == (1, 1, 0)
    assert d["answered_by_ai"]["total"] == 3 and d["team"]["decided"]["total"] == 1
    assert score(d, "Maya", "finished") == 0                                            # an answer is not also a finished card


def test_an_answer_withdrawn_does_not_count_and_one_from_trello_is_a_persons(s):
    gone = decision(s)
    s.decide(gone, s.by("Maya"), actor="Maya")
    s.db.execute("UPDATE tasks SET status = 'todo', metadata_json = '{\"project\": \"web-app\", \"kind\": \"decide\"}' WHERE id = ?", (gone,))
    ticked = decision(s)
    s.decide(ticked, s.by(agent="trello", basis="", hand=False), actor="Priya (Trello)")
    d = s.board()
    assert row(d, "Maya") is None and row(d, "Priya")["decided"]["cards"] == [ticked]


def test_freed_is_only_what_waited_for_that_answer_and_nothing_else(s):
    q, other = decision(s), s.card()
    ready = [s.card(blocked_by=[q]), s.card(blocked_by=[q])]
    s.card(blocked_by=[q, other])                                   # still waits for another card
    was_done = s.card(blocked_by=[q])
    s.move(was_done, "done", s.by("Sam"))                           # was finished before the answer came
    s.decide(q, s.by("Maya"), actor="Maya")
    s.card(blocked_by=[q])                                          # filed after the answer
    d = s.board()
    assert row(d, "Maya")["freed"]["cards"] == ready == d["team"]["freed"]["cards"]
    h = next(h for h in d["highlights"] if h["kind"] == "freed")
    assert h["card"] == q and "2 cards could start" in h["why"]


# ── helped ──────────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_helped_is_other_peoples_cards_and_never_your_own(s):
    mayas = s.card(s.by("Maya"))
    for kind in ("evidence", "opinion", "evidence"):
        s.note(mayas, kind, s.by("Priya", ai="Opus 5.6"))
    s.note(mayas, "note", s.by("Priya"), "Just saying hello")         # a plain note moves nothing on
    s.note(mayas, "evidence", s.by("Maya"))                           # her own card
    unknown = s.card()
    s.note(unknown, "evidence", s.by("Priya"))                        # nobody knows whose card it is
    held = s.card(s.by("Maya"), claimed_by="claude-opus-5-6 (Sam)")
    s.note(held, "evidence", s.by("Sam", ai="Opus 5.6"))              # Sam is working it: that is his work, not help
    s.note(mayas, "note", s.by("Sam"), "**Answer:** use the second one")
    d = s.board()
    assert row(d, "Priya")["helped"] == {"total": 1, "hand": 0, "ai": 1, "before": 0, "cards": [mayas]}
    assert score(d, "Maya", "helped") == 0 and row(d, "Sam")["helped"]["cards"] == [mayas]
    assert d["team"]["helped"]["total"] == 2                          # one card, two helpers: the lines still add up to the team


# ── imports and bulk ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_an_import_does_not_lift_anybody(s):
    t = MON + DAY
    for i in range(30):
        s.card({**s.by("Maya"), "agent": "trello-sync", "basis": who.ADMIN_SAID, "hand": False}, at=t + i, created_by="trello-sync")
    s.card(None, at=t + 90, created_by="trello-sync (Priya)")
    s.card(s.by("Sam"))
    d = s.board(by="created")
    assert [r["name"] for r in d["people"]] == ["Sam"] and d["team"]["created"]["total"] == 1
    assert [x["text"] for x in d["imports"]] == ["30 cards imported from Trello, Maya's", "1 card imported from Trello"]


def test_four_hundred_bulk_edits_are_one_bulk_line(s):
    w, cards = s.by("Maya", ai="Opus 5.6"), []
    for i in range(400):
        cards.append(s.card(None, at=MON - 30 * DAY + i * 120))
    for i, c in enumerate(cards):
        s.event(c, "meta", w, at=MON + DAY + i)
        s.note(c, "evidence", w, at=MON + DAY + i)
        s.move(c, "done", w, at=MON + DAY + i, was="todo")
    real = s.finish(s.by("Priya"))
    d = s.board()
    assert [r["name"] for r in d["people"]] == ["Priya"] and d["team"]["finished"]["cards"] == [real]
    assert len(d["bulk"]) == 1 and d["bulk"][0]["total"] == 400 == d["bulk_total"]
    assert d["bulk"][0]["text"] == "400 cards changed in bulk by Maya's AI (Opus 5.6)"
    assert len(d["bulk"][0]["cards"]) == leaders.SHOWN


def test_a_small_batch_from_the_bulk_tool_is_bulk_too(s):
    w = s.by("Maya")
    cards = [s.card(s.by("Sam")) for _ in range(3)]
    token = who.CURRENT.set(w)
    try:
        assert bulk.changes(s.path, [{"id": c, "status": "done"} for c in cards], "tidy", "Maya", apply=True)["applied"]
    finally:
        who.CURRENT.reset(token)
    d = leaders.leaderboard(s.path)
    assert d["team"]["finished"]["total"] == 0 and d["bulk"][0]["text"] == "3 cards changed in bulk by Maya"


def test_a_steady_pace_is_work_and_a_burst_over_the_week_border_is_still_a_burst(s):
    w = s.by("Maya", ai="Opus 5.6")
    for i in range(25):
        s.card(w, at=MON + DAY + i * 90)                              # a minute and a half each
    assert score(s.board(), "Maya", "created") == 25
    for i in range(24):
        s.card(w, at=MON - 12 + i)                                    # half before midnight, half after
    assert score(s.board(), "Maya", "created") == 25


def test_a_person_may_clear_their_inbox_in_one_sitting_but_not_without_reading(s):
    for i in range(22):
        s.decide(decision(s, at=MON), s.by("Maya"), at=MON + DAY + i * 12, actor="Maya")
        s.decide(decision(s, at=MON), s.by("Sam"), at=MON + DAY + i * 2, actor="Sam")
    d = s.board()
    assert score(d, "Maya", "decided") == 22 and score(d, "Sam", "decided") == 0


def test_work_handed_in_card_by_card_counts_when_it_was_accepted_in_one_go(s):
    ai, cards = s.by("Priya", ai="Opus 5.6"), []
    for _ in range(25):
        c = s.card(s.by("Priya"))
        s.move(c, "needs-review", ai)
        cards.append(c)
    for i, c in enumerate(cards):
        s.move(c, "done", s.by("Maya"), at=MON + 5 * DAY + i, was="needs-review")
    d = s.board()
    assert score(d, "Priya", "finished") == 25 and score(d, "Maya", "helped") == 0    # accepted at a stroke: nobody reviewed them


# ── old records, odd cards, quiet weeks ─────────────────────────────────────────────────────────────────────────────────
def test_old_records_count_a_signed_name_and_no_other(s):
    s.move(s.card(created_by="claude-opus-5-6 (Maya)"), "done", None, actor="claude-opus-5-6 (Maya)")
    s.move(s.card(created_by="claude-opus-5-6 (Mallory)"), "done", None, actor="claude-opus-5-6 (Mallory)")   # nobody on this board
    d = s.board()
    r = row(d, "Maya")
    assert (r["finished"]["ai"], r["created"]["ai"], r["ais"][0]["name"]) == (1, 1, "Opus 5.6")
    assert [x["name"] for x in d["people"]] == ["Maya"] and d["unnamed"]["finished"]["total"] == 1
    assert "Mallory" not in json.dumps(d)
    assert d["record"]["partly_old"] is True
    s.event(s.card(), "meta", s.by("Maya"), at=MON - DAY)
    d = s.board("2026-W51")
    assert d["record"]["text"].startswith("Since ")


def test_an_odd_card_does_not_blank_the_page(s):
    good = s.finish(s.by("Maya"))
    odd = ("[]", "null", json.dumps({"project": ["a"], "blocked_by": good, "claimed_by": 7, "created_by": {"a": 1}, "verdict": ["x"], "decision": 3}))
    for i, raw in enumerate(odd):
        s.db.execute("INSERT INTO tasks(id, title, description, status, priority, branch, created_at, updated_at, metadata_json) VALUES (?,?,'','done',1,'',?,?,?)",
                     (f"odd-{i}", "", MON + 60 if i else "yesterday", MON, raw))
        s.db.execute("INSERT INTO events(at, actor, card, kind, data, who) VALUES (?,?,?,?,?,?)", (MON + 99 + i, "x", f"odd-{i}", "status", "nonsense", "{bad"))
        s.db.execute("INSERT INTO events(at, actor, card, kind, data, who) VALUES (?,?,?,?,?,?)", (MON + 199 + i, "x", f"odd-{i}", "status", '{"to": "done"}', "[1]"))
    s.event("a-card-since-deleted", "status", s.by("Maya"), to="done")
    s.db.commit()
    d = s.board()
    assert row(d, "Maya")["finished"]["cards"] == [good] and d["text"]


def test_an_empty_store_and_a_quiet_week_are_a_calm_answer(tmp_path, s):
    empty = str(tmp_path / "empty.db")
    sqlite3.connect(empty).close()
    d = leaders.leaderboard(empty)
    assert d["quiet"] and d["people"] == [] and "A quiet week" in d["text"]
    s.finish(s.by("Maya"))
    d = s.board("2026-W52")
    assert d["quiet"] and d["last"] == {"at": WEEK, "finished": 1, "created": 1, "decided": 0, "helped": 0}


def test_a_running_week_is_compared_with_the_same_moment_of_the_week_before(s):
    w = s.by("Maya")
    s.card(w, at=MON + DAY)                          # last Tuesday
    s.card(w, at=MON + 4 * DAY)                      # last Friday: this Wednesday has no Friday yet
    d = s.board("2026-W52", by="created")
    assert d["running"] and d["team"]["created"]["before"] == 1
    assert s.board()["team"]["created"]["total"] == 2


# ── weeks ───────────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_the_week_starts_on_monday_in_the_viewers_time_zone(s):
    w = s.by("Maya")
    last, first = s.card(w, at=MON - 1), s.card(w, at=MON)
    early = s.card(w, at=MON + 7 * DAY - 1800)       # Sunday 23:30 in UTC, Monday 00:30 in Paris
    assert row(s.board(), "Maya")["created"]["cards"] == [first, early]
    paris = row(s.board(tz="Europe/Paris"), "Maya")["created"]["cards"]
    assert paris == [last, first]                    # both lie after midnight there; the Sunday evening card is next week's


@pytest.mark.parametrize("day,week,start", [
    ("2026-12-31", "2026-W53", "2026-12-28"), ("2027-01-01", "2026-W53", "2026-12-28"), ("2027-01-03", "2026-W53", "2026-12-28"),
    ("2027-01-04", "2027-W01", "2027-01-04"), ("2024-12-30", "2025-W01", "2024-12-30")])
def test_iso_weeks_at_the_turn_of_the_year(s, day, week, start):
    z = ZoneInfo("Europe/Dublin")
    d = leaders.leaderboard(s.path, tz="Europe/Dublin", now=datetime.fromisoformat(day).replace(hour=12, tzinfo=z).timestamp())
    assert (d["week"], datetime.fromtimestamp(d["start"], z).isoformat()[:16]) == (week, start + "T00:00") and d["running"] and d["later"] is None


def test_the_week_the_clocks_change_is_an_hour_longer_or_shorter(s):
    late = datetime(2026, 12, 1, tzinfo=ZoneInfo("UTC")).timestamp()
    hours = [(d["end"] - d["start"]) / 3600 for d in (leaders.leaderboard(s.path, w, tz="Europe/Dublin", now=late) for w in ("2026-W13", "2026-W14", "2026-W43"))]
    assert hours == [167, 168, 169]


@pytest.mark.parametrize("ask,says", [({"week": "last"}, "write it as 2026-W53"), ({"week": "2025-W53"}, "is not a week"), ({"week": "0001-W01"}, "is not a week"),
                                      ({"week": "2026-W53"}, "has not started"), ({"tz": "Mars/Base"}, "time zone"), ({"tz": "../etc"}, "time zone"),
                                      ({"by": "points"}, "by is one of")])
def test_a_question_it_cannot_answer_is_refused_with_a_sentence(s, ask, says):
    with pytest.raises(leaders.LeadersError, match=says):
        leaders.leaderboard(s.path, now=NOW, **ask)


# ── months, years and the charts ────────────────────────────────────────────────────────────────────────────────────────
def day(text, zone="UTC"):
    return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone)).timestamp()


def done_at(s, w, at):
    c = s.card(w, at=at - 600)
    s.move(c, "done", w, at=at)
    return c


def ask(s, period, at=None, **kw):
    return leaders.leaderboard(s.path, period=period, at=at, now=kw.pop("now", day("2027-01-12T12:00")), **kw)


@pytest.fixture()
def year(s):
    """Work on both sides of every border: the ends of months, of the ISO year, of the clocks."""
    who_ = [s.by("Maya"), s.by("Maya", ai="Opus 5.6"), s.by("Priya", ai="Sonnet 5.6"), s.by("Sam")]
    times = ["2026-03-28T23:30", "2026-03-29T00:30", "2026-03-29T01:30", "2026-03-31T23:59", "2026-04-01T00:00", "2026-10-25T00:30", "2026-10-25T01:30",
             "2026-10-31T23:30", "2026-11-30T23:59", "2026-12-01T00:00", "2026-12-27T23:59", "2026-12-28T00:00", "2026-12-31T23:59", "2027-01-01T00:00",
             "2027-01-03T23:59", "2027-01-04T00:00"]
    for i, t in enumerate(times):
        c = s.card(who_[i % 4], at=day(t) - 7200)
        s.move(c, "done", who_[(i + 1) % 4], at=day(t))
        s.note(c, "opinion", who_[(i + 3) % 4], at=day(t) + 60)
        s.note(c, "opinion", who_[(i + 3) % 4], at=day(t) + 40 * DAY)           # helped again later: still once, the first time
    s.move(s.card(None, at=day("2026-11-05T10:00")), "done", at=day("2026-11-06T10:00"))
    q = decision(s, at=day("2026-12-29T09:00"))
    s.decide(q, s.by("Maya"), at=day("2026-12-31T23:00"), actor="Maya")
    return s


@pytest.mark.parametrize("tz", ["UTC", "Europe/Dublin", "Pacific/Auckland"])
@pytest.mark.parametrize("by", leaders.MEASURES)
def test_the_bars_add_up_to_the_table_the_months_to_the_year_and_the_calendar_to_both(year, tz, by):
    whole = ask(year, "year", "2026", tz=tz, by=by)
    months = [ask(year, "month", f"2026-{m:02d}", tz=tz, by=by) for m in range(1, 13)]
    for m in leaders.MEASURES:
        assert whole["team"][m]["total"] == sum(d["team"][m]["total"] for d in months), m
    assert [b["total"] for b in whole["series"]["bars"]] == [d["team"][by]["total"] for d in months]
    assert sum(x or 0 for x in whole["calendar"]["days"]) == whole["team"][by]["total"]
    for d in (whole, *months, ask(year, "week", "2026-W53", tz=tz, by=by), ask(year, "week", "2026-W13", tz=tz, by=by)):
        s = d["series"]
        assert sum(b["total"] for b in s["bars"]) == sum(sum(x["values"]) for x in s["lines"]) == d["team"][by]["total"]
        for r in d["people"]:
            assert sum(r["series"]["hand"]) == r[by]["hand"] and sum(r["series"]["ai"]) == r[by]["ai"]
            line = next((x for x in s["lines"] if x["id"] == r["id"]), {"values": []})
            assert sum(line["values"]) == r[by]["total"]
        assert sum(d["flow"]["created"]) == d["team"]["created"]["total"] and sum(d["flow"]["finished"]) == d["team"]["finished"]["total"]
        assert sum(d["ai"]["hand"]) + sum(d["ai"]["ai"]) + sum(d["ai"]["rest"]) == d["ai"]["total"] == d["team"]["finished"]["total"]


def test_a_month_ends_at_midnight_where_the_reader_is(year):
    dublin = ask(year, "month", "2026-03", tz="Europe/Dublin")                 # 31 March 23:59 in UTC is 1 April there
    assert (ask(year, "month", "2026-03")["team"]["finished"]["total"], dublin["team"]["finished"]["total"]) == (4, 3)
    assert (dublin["end"] - dublin["start"]) / 3600 == 31 * 24 - 1             # the clocks go forward
    assert (lambda d: (d["end"] - d["start"]) / 3600)(ask(year, "month", "2026-10", tz="Europe/Dublin")) == 31 * 24 + 1
    assert len(dublin["series"]["bars"]) == 31 and len(ask(year, "month", "2024-02")["series"]["bars"]) == 29


def test_week_53_belongs_to_two_years_and_its_days_to_one_each(year):
    d = ask(year, "week", "2026-W53")
    assert [b["day"] for b in d["series"]["bars"]][::6] == ["2026-12-28", "2027-01-03"] and d["calendar"]["year"] == 2026
    assert d["team"]["finished"]["total"] == 4                                 # 28 and 31 December, 1 and 3 January
    assert (ask(year, "year", "2026")["series"]["bars"][11]["total"], ask(year, "year", "2027")["team"]["finished"]["total"]) == (4, 3)
    assert d["switch"] == {"week": "2026-W53", "month": "2027-01", "year": "2027"}


def test_the_steps_and_the_names_of_a_period(year):
    d = ask(year, "month", "2026-12")
    assert (d["name"], d["days"], d["earlier"], d["later"], d["running"]) == ("December 2026", "December 2026", "2026-11", "2027-01", False)
    assert ask(year, None, "2026")["period"] == "year" and ask(year, None, "2026-12")["period"] == "month" and ask(year, None, "2026-W50")["period"] == "week"
    d = ask(year, "year")
    assert (d["at"], d["running"], d["later"], d["switch"]) == ("2027", True, None, {"week": "", "month": "", "year": ""})
    assert d["text"].startswith("**This year on all boards**, 2027 (so far)")
    assert "Cards that ended done" in d["measures"][0]["rule"] and "week" not in " ".join(m["rule"] for m in d["measures"])


@pytest.mark.parametrize("now,period,then", [
    ("2026-12-10T12:00", "month", 2), ("2026-03-31T12:00", "month", 1), ("2026-12-10T12:00", "year", 3), ("2026-12-10T12:00", "week", 1)])
def test_a_running_period_is_compared_with_the_same_moment_of_the_one_before(s, now, period, then):
    w = s.by("Maya")
    for t in ("2025-02-01T09:00", "2025-03-01T09:00", "2025-12-10T09:00", "2025-12-10T13:00", "2026-02-28T23:00", "2026-11-02T09:00", "2026-11-10T11:00",
              "2026-11-10T13:00", "2026-12-03T10:00", "2026-12-03T13:00"):
        done_at(s, w, day(t))
    d = leaders.leaderboard(s.path, period=period, now=day(now))
    assert d["running"] and d["team"]["finished"]["before"] == then


@pytest.mark.parametrize("q,says", [({"period": "day"}, "period is one of"), ({"period": "month", "at": "2026-13"}, "is not a month; write it as 2026-12"),
                                    ({"period": "month", "at": "2026-W12"}, "is not a month"), ({"period": "year", "at": "26"}, "is not a year; write it as 2026"),
                                    ({"period": "year", "at": "0001"}, "is not a year"), ({"at": "9999-12"}, "is not a month"), ({"at": "2028"}, "has not started"),
                                    ({"at": "2027-02"}, "February 2027 has not started"), ({"at": "soon"}, "is not a week"),
                                    ({"week": "2026-W50", "at": "2026"}, "not both"), ({"week": "2026-W50", "period": "year"}, "not both")])
def test_a_period_it_cannot_read_is_refused_with_a_sentence(s, q, says):
    with pytest.raises(leaders.LeadersError, match=says):
        leaders.leaderboard(s.path, now=day("2027-01-12T12:00"), **q)


def test_before_the_record_is_not_zero_and_there_is_nothing_to_compare_with(s):
    s.card(s.by("Maya"), at=day("2026-10-08T10:00"))                           # filed early, untouched: the record starts with the first act
    done_at(s, s.by("Maya"), day("2026-12-08T09:00"))
    now = day("2026-12-20T12:00")
    d = ask(s, "year", now=now, by="created")
    assert [b["state"] for b in d["series"]["bars"]] == ["none"] * 9 + ["ok", "none", "now"]
    assert d["series"]["began"] == {"bar": 11, "text": "The record starts 8 December"} and d["record"]["starts_text"] == "The record starts 8 December 2026."
    d = ask(s, "month", now=now)
    assert [b["state"] for b in d["series"]["bars"]] == ["none"] * 7 + ["ok"] * 12 + ["now"] + ["later"] * 11
    assert d["team"]["finished"]["before"] is None and "nothing recorded before" in d["team"]["finished"]["change"] and "week before" not in d["text"]
    assert d["calendar"]["days"][:341] == [None] * 341 and d["calendar"]["days"][341:354] == [1] + [0] * 12 and d["calendar"]["days"][354:] == [None] * 11
    d = ask(s, "month", "2026-11", now=now)
    assert d["no_record"] and d["quiet"]
    assert ask(s, "week", "2026-W51", now=now)["no_record"] is False


def test_open_cards_are_counted_from_the_ledger_and_only_since_it_keeps_every_change(s):
    old = s.card(None, at=day("2026-11-20T10:00"))
    s.db.execute("INSERT INTO events(at, actor, card, kind, data) VALUES (?,?,?,?,?)", (day("2026-11-21T10:00"), "x", old, "status", '{"to": "todo", "backfilled": true}'))
    s.event(old, "meta", s.by("Maya"), at=day("2026-12-02T08:00"))             # the first change the ledger saw itself
    a, b = s.card(None, at=day("2026-12-03T10:00")), s.card(None, at=day("2026-12-03T11:00"))
    s.move(a, "done", s.by("Maya"), at=day("2026-12-04T10:00"))
    s.move(a, "in-progress", s.by("Maya"), at=day("2026-12-05T10:00"), was="done")
    s.move(b, "rejected", s.by("Maya"), at=day("2026-12-05T11:00"), was="todo")
    q = decision(s, at=day("2026-12-05T12:00"))
    s.decide(q, s.by("Maya"), at=day("2026-12-06T12:00"), actor="Maya")
    s.card(None, at=day("2026-12-03T12:00"), status="done")                    # filed already closed: never open
    f = ask(s, "month", now=day("2026-12-07T12:00"))["flow"]
    assert f["open"][:8] == [None, 1, 3, 2, 3, 2, 2, None]
    assert f["open_since"].startswith("Counted from 2 December 2026")
    assert f["open"][6] == s.db.execute("SELECT count(*) FROM tasks WHERE status NOT IN ('done','rejected')").fetchone()[0]
    assert ask(s, "month", "2026-11", now=day("2026-12-07T12:00"))["flow"]["open"] == [None] * 30


def test_bulk_and_imports_are_in_no_chart(s):
    w = s.by("Maya", ai="Opus 5.6")
    for i in range(30):
        s.move(s.card(w, at=MON + 100 + i), "done", w, at=MON + DAY + i)
        s.card(None, at=MON + i, created_by="trello-sync")
    for by in leaders.MEASURES:
        d = s.board(by=by)
        assert not any(b["total"] for b in d["series"]["bars"]) and not any(d["calendar"]["days"]) and not d["series"]["lines"]
    assert not any(d["flow"]["created"] + d["flow"]["finished"]) and d["ai"]["total"] == 0


def test_a_person_keeps_their_colour_in_every_period_for_every_reader(year):
    slots = {r["name"]: (r["id"], r["slot"]) for at in ("2026-03", "2026-12", "2026") for r in ask(year, None, at)["people"]}
    assert sorted(slots.values()) == [("p0", 0), ("p1", 1), ("p2", 2)]
    for at in ("2026-04", "2026-10", "2026-W53", "2027"):
        d = ask(year, None, at, by="created")
        assert all(slots[r["name"]] == (r["id"], r["slot"]) for r in d["people"]) and all(d["names"][x["id"]] == x["name"] for x in d["series"]["lines"] if x["slot"] is not None)


def test_the_ninth_person_shares_a_line_and_no_colour_is_made_up(s):
    for i in range(10):
        s.login[f"P{i}"] = people.add_person(s.path, f"P{i}", "maintainer", None, login=f"p{i}@example.com")[0]["login"]
        s.finish(s.by(f"P{i}"))
    d = s.board()
    assert [x["id"] for x in d["series"]["lines"]] == [f"p{i}" for i in range(8)] + ["others"] and sum(d["series"]["lines"][-1]["values"]) == 2
    assert [r["slot"] for r in sorted(d["people"], key=lambda r: r["name"])][-2:] == [None, None]


def test_a_best_a_record_and_a_round_number_need_the_record_behind_them(s):
    w = s.by("Maya")
    for week, many in enumerate((1, 2, 3)):
        for i in range(many):
            done_at(s, w, MON + (7 * week) * DAY + (i + 1) * 3600)
    late = MON + 30 * DAY
    kinds = lambda d: {h["kind"] for h in d["highlights"]}                                       # noqa: E731
    second, third = s.board("2026-W52", now=late), s.board("2026-W53", now=late)
    assert row(third, "Maya")["best"] and "record" in kinds(third) and row(third, "Maya")["trend"] == [
        {"at": "2026-W51", "total": 1}, {"at": "2026-W52", "total": 2}, {"at": "2026-W53", "total": 3}]
    assert not row(second, "Maya")["best"] and row(second, "Maya")["trend"] == []                 # one week before it proves nothing, two points are no trend
    for i in range(5):
        done_at(s, s.by("Sam"), MON + 28 * DAY + (i + 1) * 3600)
    d = s.board("2027-W02", now=MON + 40 * DAY)
    h = next(h for h in d["highlights"] if h["kind"] == "milestone")
    assert h["title"] == "The 10th finished card" and len(d["highlights"]) <= 4 and row(d, "Sam")["finished"]["total"] == 5
    assert "milestone" not in kinds(s.board("2026-W53", now=MON + 40 * DAY))


def test_help_given_twice_counts_once_on_the_day_it_first_came(s):
    c = s.card(s.by("Maya"), at=MON)
    s.note(c, "opinion", s.by("Priya"), at=MON + DAY)
    s.note(c, "evidence", s.by("Priya"), at=MON + 8 * DAY)
    assert score(s.board("2026-W51"), "Priya", "helped") == 1 and score(s.board("2026-W52"), "Priya", "helped") == 0


def test_a_guests_charts_hold_only_their_boards(s):
    w = s.by("Maya")
    s.finish(w, title="Open to all")
    s.finish(s.by("Priya"), project="secret", title="A hidden title")
    s.move(s.card(None, project="secret"), "todo", w)
    guest = {"name": "Gil", "login": "gil@example.com", "role": "guest", "projects": ["web-app"]}
    for period in leaders.PERIODS:
        d = leaders.leaderboard(s.path, period=period, person=guest, now=NOW - 3 * DAY)
        assert sum(b["total"] for b in d["series"]["bars"]) == 1 == sum(x or 0 for x in d["calendar"]["days"]) == d["ai"]["total"]
        assert max(x or 0 for x in d["flow"]["open"]) == 0 and "Priya" not in json.dumps(d) and "hidden" not in json.dumps(d)
        assert list(d["names"].values()) == ["Maya"]


def test_a_new_event_is_counted_at_once(s):
    s.finish(s.by("Maya"))
    assert s.board()["team"]["finished"]["total"] == 1 == s.board()["team"]["finished"]["total"]
    s.finish(s.by("Maya"))
    assert s.board()["team"]["finished"]["total"] == 2
    s.db.execute("UPDATE tasks SET status = 'todo'")                           # changed under the ledger's feet
    s.db.commit()
    assert s.board()["team"]["finished"]["total"] == 0


def test_a_year_is_counted_once_not_week_by_week(year, monkeypatch):
    made = []
    init = leaders.Record.__init__
    monkeypatch.setattr(leaders.Record, "__init__", lambda self, conn: (made.append(1), init(self, conn))[1])
    s = Store(year.path + ".2")
    s.finish(s.by("Maya"))
    for period in ("year", "month", "week"):
        ask(s, period)
    assert len(made) == 1


# ── who may see what ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_a_guest_sees_only_their_boards(s):
    w = s.by("Maya", ai="Opus 5.6")
    s.finish(w, title="Open to all")
    s.finish(w, project="secret", title="A hidden title")
    for i in range(40):                                              # a bulk edit that touches five cards of the guest's board
        s.move(s.card(None, at=MON - 9 * DAY + i * 90, project="web-app" if i < 5 else "secret"), "done", w, at=MON + DAY + i)
    guest = {"name": "Gil", "login": "gil@example.com", "role": "guest", "projects": ["web-app"]}
    d = s.board(person=guest)
    assert d["team"]["finished"]["total"] == 1 and score(d, "Maya", "finished") == 1
    assert d["bulk"][0]["total"] == 5                                # five of a bulk edit are bulk, though five alone would not be
    assert "hidden" not in json.dumps(d) and "secret" not in json.dumps(d)
    with pytest.raises(leaders.Hidden):
        s.board(person=guest, project="secret")
    assert s.board(person={**guest, "projects": []})["quiet"]
    assert s.board(project="secret")["team"]["finished"]["total"] == 1


@pytest.fixture()
def both(s):
    s.finish(s.by("Maya"), title="Open to all", at=time.time() - 60)
    s.finish(s.by("Maya"), project="secret", title="A hidden title", at=time.time() - 60)
    s.db.execute("UPDATE events SET at = ?", (time.time() - 1,))
    s.db.commit()
    return s


@pytest.mark.parametrize("role", ["viewer", "guest", "maintainer", "admin"])
def test_every_role_reads_it_for_their_boards_on_the_board_and_the_hive(both, role):
    token = people.add_person(both.path, "Pat", role, ["web-app"], login="pat@example.com")[1]
    h = {"X-Forwarded-For": "100.64.0.9", "Authorization": f"Bearer {token}"}
    board = TestClient(me.make_app(both.path, None))
    with TestClient(make_hive_app(both.path)) as hive:
        for c, path in ((board, "/leaderboard"), (hive, "/api/leaderboard")):
            r = c.get(path, headers=h)
            assert r.status_code == 200, r.text
            assert r.json()["team"]["finished"]["total"] == 1 and "@example.com" not in r.text and "hidden" not in r.text
            assert c.get(path + "?project=secret", headers=h).status_code == 404
            assert c.get(path + "?week=soon", headers=h).status_code == 422
            assert c.get(path + "?period=month&at=2026-14", headers=h).status_code == 422
            for period in leaders.PERIODS:
                d = c.get(path, params={"period": period}, headers=h).json()
                assert d["period"] == period and sum(b["total"] for b in d["series"]["bars"]) == 1
        assert board.put("/settings/leaderboard", headers=h, json={"on": False}).status_code == (200 if role == "admin" else 403)
        assert hive.get("/api/leaderboard").json()["team"]["finished"]["total"] == 2 if role != "admin" else True


def test_somebody_with_no_access_sees_nothing(both):
    board = TestClient(me.make_app(both.path, None))
    r = board.get("/leaderboard", headers={"X-Forwarded-For": "100.64.0.9"})       # a guest of no board
    assert r.status_code == 200 and r.json()["quiet"] and r.json()["people"] == []


def test_an_admin_switches_it_off_for_everyone(both):
    board = TestClient(me.make_app(both.path, None))
    assert board.get("/settings").json()["leaderboard"] is True
    assert board.put("/settings/leaderboard", json={"on": "no"}).status_code == 422
    assert board.put("/settings/leaderboard", json={"on": False}).json() == {"leaderboard": False}
    assert board.get("/settings").json()["leaderboard"] is False
    r = board.get("/leaderboard")
    assert r.status_code == 403 and "switched off" in r.json()["error"]
    with TestClient(make_hive_app(both.path)) as hive:
        r = hive.get("/api/leaderboard")
        assert r.status_code == 403 and "Settings" in r.json()["detail"]
    board.put("/settings/leaderboard", json={"on": True})
    assert board.get("/leaderboard").status_code == 200


# ── the text, the shell, the speed ──────────────────────────────────────────────────────────────────────────────────────
def test_the_text_is_markdown_and_a_name_or_title_cannot_break_it(s):
    q = decision(s, title="Ship *it* [now](http://evil.example) @channel")
    s.card(blocked_by=[q])
    s.card(blocked_by=[q])
    s.decide(q, s.by("Maya"), actor="Maya")
    s.finish(s.by("Maya"))
    d = s.board()
    assert d["text"].startswith("**The week on all boards**, 14 to 20 December 2026")
    assert "- **Maya**: finished 1, created 1, decided 1 (freeing 2)" in d["text"]
    assert "\\[now\\]" in d["text"] and "@channel" not in d["text"]


def test_it_is_read_through_an_index_and_stays_quick(s):
    for i in range(3000):
        s.db.execute("INSERT INTO tasks(id, title, description, status, priority, branch, created_at, updated_at, metadata_json) VALUES (?,?,'','todo',10,'',?,?,?)",
                     (f"t{i}", f"T {i}", MON + i, MON + i, json.dumps({"project": "web-app", "text": "x" * 600})))
        s.db.executemany("INSERT INTO events(at, actor, card, kind, data) VALUES (?,?,?,?,?)",
                         [(MON + i + k, "claude", f"t{i}", "meta", "{}") for k in range(6)])
    s.db.commit()
    plan = s.db.execute("EXPLAIN QUERY PLAN SELECT id FROM task_comments WHERE at >= ?", (MON,)).fetchall()
    assert "task_comments_at" in str(plan)
    assert "events_at" in str(s.db.execute("EXPLAIN QUERY PLAN SELECT id FROM events WHERE at >= ?", (MON,)).fetchall())
    best = min(_timed(s) for _ in range(3))
    assert best < 1.5, best                                          # a loose bound for slow machines; measured far below 0.3 s


def _timed(s):
    t = time.perf_counter()
    s.board()
    return time.perf_counter() - t


def test_the_setting_is_kept_with_the_board(s):
    assert leaders.is_on(s.path)
    board_settings.put(s.path, leaders.SETTING, {"on": False}, "Maya")
    assert not leaders.is_on(s.path)


def test_tr_leaders_is_in_the_help():
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "tr"), "--help"], capture_output=True, text=True)
    assert "tr leaders [project]" in out.stdout and "--month" in out.stdout
