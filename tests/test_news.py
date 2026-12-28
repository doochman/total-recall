"""What changed since you looked (news.py): answers, merges, closed cards and other people's changes, per caller and per board."""
from __future__ import annotations

import sqlite3
import time

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import news, people  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402

BOT = {"Authorization": "Bearer op", "X-TR-Agent": "claude-opus-5-6", "X-TR-Person": "Maya"}
SAM = {"Authorization": "Bearer op", "X-TR-Agent": "sam-bot", "X-TR-Person": "Sam"}
ANYWAY = {**SAM, "X-TR-Anyway": "Maya asked me to"}
NOBODY = {"Authorization": "Bearer op"}
ASK = {"kind": "decide", "options": [{"key": "a", "label": "Blue"}, {"key": "b", "label": "Green"}], "recommended": "a"}


@pytest.fixture()
def hive(tmp_path, monkeypatch):
    monkeypatch.setenv("HIVE_SECRET", "op")
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    db = str(tmp_path / "news.db")
    vic = people.add_person(db, name="Vic", role=people.VIEWER, projects=["web"])[1]
    with TestClient(make_hive_app(db)) as h:
        h.db, h.vic = db, {"Authorization": f"Bearer {vic}"}
        yield h


def ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def card(h, title, project="web", headers=SAM, **meta):
    return ok(h.post("/api/tasks", json={"title": title, "project": project, "description": "**Accept.** It works.", "metadata": meta}, headers=headers))["id"]


def look(h, headers=BOT, project="web", since="last"):
    return ok(h.get("/api/news", params={"project": project, "since": since}, headers=headers))


def read(h, headers=BOT, project="web", **kw):
    return ok(h.post("/api/news/seen", json={"project": project, **kw}, headers=headers))


def shift(h, seconds):
    """Everything on the ledger happened this much earlier."""
    conn = sqlite3.connect(h.db)
    conn.execute("UPDATE events SET at = at - ?", (seconds,))
    conn.commit()
    conn.close()


def ids(section):
    return [i["id"] for i in section["items"]]


def test_an_answered_decision_a_merge_and_a_closed_card_are_told_and_only_once(hive):
    ask = card(hive, "DECIDE: which blue", **ASK)
    card(hive, "Paint it", blocked_by=[ask])
    work = card(hive, "The header", prs=[{"repo": "acme/web", "number": 7, "state": "green"}])
    read(hive)
    assert look(hive)["count"] == 0
    ok(hive.post(f"/api/tasks/{ask}/decide", json={"choice": "b", "text": "It is calmer", "by": "Maya"}, headers=SAM))
    ok(hive.patch(f"/api/tasks/{work}", json={"status": "done", "metadata": {"prs": [
        {"repo": "acme/web", "number": 7, "state": "merged", "title": "New header", "merged_at": "2026-01-01T00:00:00Z", "checked_at": time.time()}]}}, headers=SAM))
    got = look(hive)
    d, p = got["decisions"]["items"][0], got["prs"]["items"][0]
    assert (d["id"], d["answer"], d["text"], d["frees"]) == (ask, "Green", "It is calmer", 1)
    assert (p["number"], p["state"], p["cards"]) == (7, "merged", [work])
    assert ids(got["closed"]) == [work] and got["count"] == 3                    # the decision is not told a second time as a closed card
    assert any("Green" in x for x in got["lines"]) and any(x.startswith("MERGED") for x in got["lines"])
    assert look(hive)["count"] == 3                                               # reading marks nothing
    read(hive, at=got["until"])
    assert look(hive)["count"] == 0 and look(hive, SAM)["count"] > 0              # and each caller has a mark of their own


def test_the_merge_of_35_minutes_ago_is_there_without_any_mark(hive):
    work = card(hive, "The header")
    ok(hive.post("/api/events", json={"kind": "pr.merged", "card": work, "actor": "pr-sync", "data": {"repo": "acme/web", "number": 9, "title": "Header"}}, headers=SAM))
    shift(hive, 35 * 60)
    got = look(hive)
    assert got["first_look"] and got["prs"]["items"][0]["number"] == 9
    assert look(hive, since="30m")["prs"]["count"] == 0 and look(hive, since="1h")["prs"]["count"] == 1


def test_what_others_changed_on_a_card_i_hold_and_a_hold_that_was_ended(hive):
    mine, taken, own = card(hive, "I hold this"), card(hive, "Sam stops this one"), card(hive, "Only I touched it")
    for i in (mine, taken, own):
        ok(hive.post(f"/api/tasks/{i}/claim", params={"agent": "claude-opus-5-6"}, headers=BOT))
    ok(hive.patch(f"/api/tasks/{own}", json={"priority": 3}, headers=BOT))
    ok(hive.patch(f"/api/tasks/{mine}", json={"description": "**Accept.** It works on a phone."}, headers=ANYWAY))
    ok(hive.post(f"/api/tasks/{mine}/comments", json={"author": "sam-bot", "body": "On a phone too, please"}, headers=SAM))
    ok(hive.patch(f"/api/tasks/{taken}", json={"status": "todo"}, headers=ANYWAY))
    got = look(hive)
    assert ids(got["held"]) == [mine] and {"text edited", "a comment"} <= set(got["held"]["items"][0]["what"])
    assert "Sam" in " ".join(got["held"]["items"][0]["by"])
    assert ids(got["holds_ended"]) == [taken] and "Sam" in got["holds_ended"]["items"][0]["by"]
    assert got["lines"][0].startswith("NOT YOURS NOW")
    assert look(hive, SAM)["held"]["count"] == 0


def test_my_own_closing_is_counted_not_listed_and_a_reopened_card_is_no_news(hive):
    a, b = card(hive, "I close this"), card(hive, "Closed and opened again")
    ok(hive.patch(f"/api/tasks/{a}", json={"status": "done"}, headers={**BOT, "X-TR-Anyway": "this test is about something else"}))
    ok(hive.patch(f"/api/tasks/{b}", json={"status": "done"}, headers={**SAM, "X-TR-Anyway": "this test is about something else"}))
    ok(hive.patch(f"/api/tasks/{b}", json={"status": "todo"}, headers=SAM))
    got = look(hive)
    assert got["closed"]["count"] == 0 and got["closed_by_you"] == 1


def test_only_the_boards_the_caller_sees(hive):
    a, b = card(hive, "On web"), card(hive, "On the other board", project="secret")
    for i in (a, b):
        ok(hive.patch(f"/api/tasks/{i}", json={"status": "done"}, headers={**SAM, "X-TR-Anyway": "this test is about something else"}))
    assert ids(ok(hive.get("/api/news?project=web", headers=hive.vic))["closed"]) == [a]
    assert hive.get("/api/news?project=secret", headers=hive.vic).status_code in (403, 404)
    assert hive.get("/api/news", headers=hive.vic).status_code != 200 or "On the other board" not in hive.get("/api/news", headers=hive.vic).text
    assert read(hive, hive.vic)["remembered"]                                     # a viewer may remember what they read
    assert set(ids(look(hive, project=None)["closed"])) == {a, b}


def test_a_caller_without_a_name_is_told_so_and_a_bad_since_is_refused(hive):
    got = read(hive, NOBODY)
    assert got["remembered"] is False and "TR_AGENT" in got["why"]
    for bad in ("yesterday", "2h30", "2999-01-01", "-5", "nan"):
        r = hive.get("/api/news", params={"project": "web", "since": bad}, headers=BOT)
        assert r.status_code == 422 and "since is" in r.json()["detail"], bad
    assert hive.post("/api/news/seen", json={"project": "web", "at": "soon"}, headers=BOT).status_code == 422
    assert news.since_ts("2026-01-02T00:00", 1e12) == news.since_ts("2026-01-02T00:00Z", 1e12)
    read(hive)
    before = look(hive)["since"]
    read(hive, at=5)
    assert look(hive)["since"] == before                                          # a mark never goes back


def test_the_context_pack_starts_with_the_news_and_stays_in_its_budget(hive):
    t = card(hive, "Next work")
    ctx = lambda n=16000: ok(hive.get(f"/api/tasks/{t}/context?budget={n}", headers=BOT))["text"]  # noqa: E731
    read(hive)
    assert "News" not in ctx()
    for n in range(8):
        ok(hive.patch(f"/api/tasks/{card(hive, f'Closed number {n}')}", json={"status": "done"}, headers={**SAM, "X-TR-Anyway": "this test is about something else"}))
    text = ctx()
    assert text.index("read this before you ask a person") < text.index("Next work") + 400 and "and 6 more cards closed" in text
    assert len(ctx(2000)) <= 2000
    assert "News" not in ok(hive.get(f"/api/tasks/{t}/context", headers=NOBODY))["text"]
    assert look(hive)["count"] == 8                                               # the pack does not mark it as read
