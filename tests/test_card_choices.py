"""Every card that waits on a person is a choice (task_actions.py): options, a recommendation, something else, and Trash."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import people, task_actions, task_inbox  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402

_spec = importlib.util.spec_from_file_location("memory_explorer_choices", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]
ACCEPT = "**Do.** x\n\n**Accept.** y"


@pytest.fixture()
def hive(tmp_path, monkeypatch):
    for k in ("HIVE_SECRET", "HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN", "TR_SERVER_MODE"):
        monkeypatch.delenv(k, raising=False)
    db = str(tmp_path / "c.db")
    with TestClient(make_hive_app(db)) as h:
        h.db = db
        yield h


def _card(h, title, **meta):
    return h.post("/api/tasks", json={"title": title, "project": "web", "description": ACCEPT, "metadata": meta}).json()["id"]


def _item(h, tid):
    return next(i for i in task_inbox.inbox(h.db, "web")["items"] if i["id"] == tid)


def test_every_kind_in_the_inbox_comes_with_choices_and_one_recommended(hive):
    you = _card(hive, "YOU: renew the domain", kind="you")
    work = _card(hive, "Export as CSV")
    hive.post("/api/tasks/next?project=web&agent=bot")
    hive.post(f"/api/tasks/{work}/release?agent=bot&reason=the%20tests%20could%20not%20run")
    for tid, kind, rec in ((you, "you", "done"), (work, "returned", "back")):
        i = _item(hive, tid)
        assert i["kind"] == kind and i["choice_rec"] == rec and {c["key"] for c in i["choices"]} >= {rec, "later"}


def test_a_give_back_that_needs_a_person_is_recommended_for_the_shelf_not_a_retry(hive):
    t = _card(hive, "Phone check")
    hive.post("/api/tasks/next?project=web&agent=bot")
    hive.post(f"/api/tasks/{t}/release?agent=bot&reason=Accept%20needs%20Chris's%20phone%20check%2C%20only%20a%20person%20can")
    assert _item(hive, t)["choice_rec"] == "later"


def test_a_card_that_brings_its_own_options_offers_them_and_its_recommendation(hive):
    t = _card(hive, "YOU: pick a hosting region", kind="you",
              options=[{"key": "eu", "label": "Frankfurt"}, {"key": "us", "label": "Iowa"}], recommended="eu")
    i = _item(hive, t)                       # a person's step with options is a decision: its own options, its recommendation
    assert i["kind"] == "decide" and [o["key"] for o in i["options"]] == ["eu", "us"] and i["recommended"] == "eu"
    q = _card(hive, "Which CSV separator?")
    hive.post("/api/tasks/next?project=web&agent=bot")
    hive.post(f"/api/tasks/{q}/comments", json={"body": "Comma or semicolon?", "kind": "question", "author": "bot"})
    hive.post(f"/api/tasks/{q}/release?agent=bot&reason=a%20question")
    from total_recall import task_actions as ta
    ch, rec = ta.choices_for("question", {"options": [{"key": "c", "label": "Comma"}, {"key": "s", "label": "Semicolon"}], "recommended": "s"})
    assert [c["key"] for c in ch] == ["c", "s", "later"] and rec == "s"      # an agent's question with options keeps them


def test_back_later_done_other_trash_and_restore(hive):
    t = _card(hive, "Export as CSV")
    hive.post("/api/tasks/next?project=web&agent=bot")
    hive.post(f"/api/tasks/{t}/release?agent=bot&reason=stuck")
    r = task_actions.act(hive.db, t, "other", "Use the semicolon as the separator", "Chris")
    got = hive.get(f"/api/tasks/{t}").json()
    assert r["status"] == "todo" and not got["metadata"].get("released") and not got["metadata"].get("claimed_by")
    assert any("semicolon" in c["body"] for c in hive.get(f"/api/tasks/{t}/comments").json()["results"])
    task_actions.act(hive.db, t, "later", "", "Chris")
    assert hive.get(f"/api/tasks/{t}").json()["metadata"]["shelf"] == "later"
    task_actions.act(hive.db, t, "back", "", "Chris")
    assert "shelf" not in hive.get(f"/api/tasks/{t}").json()["metadata"]
    task_actions.act(hive.db, t, "trash", "superseded by the export page", "Chris")
    got = hive.get(f"/api/tasks/{t}").json()
    assert got["status"] == "rejected" and got["metadata"]["trashed"]["reason"] == "superseded by the export page"
    assert task_actions.act(hive.db, t, "restore", "", "Chris")["status"] == "todo"
    assert "trashed" not in hive.get(f"/api/tasks/{t}").json()["metadata"]
    with pytest.raises(task_actions.ActionError):
        task_actions.act(hive.db, t, "other", "", "Chris")                      # something else needs words
    with pytest.raises(task_actions.ActionError):
        task_actions.act(hive.db, t, "delete", "", "Chris")
    assert task_actions.act(hive.db, _card(hive, "YOU: sign", kind="you"), "done", "", "Chris")["status"] == "done"


def test_through_the_hive_the_board_and_never_an_agents_token(hive):
    t = _card(hive, "Old idea")
    assert hive.post(f"/api/tasks/{t}/act", json={"action": "trash", "text": "no longer relevant", "by": "Chris"}).json()["status"] == "rejected"
    assert hive.post(f"/api/tasks/{t}/act", json={"action": "restore"}).json()["status"] == "todo"
    assert hive.post(f"/api/tasks/{t}/act", json={"action": "bogus"}).status_code == 422
    _, tok = people.add_person(hive.db, name="Maya", role=people.MAINTAINER, projects=["web"])
    assert hive.post(f"/api/tasks/{t}/act", json={"action": "trash"}, headers={"Authorization": f"Bearer {tok}"}).status_code == 403
    board = TestClient(me.make_app(hive.db, None))
    assert board.post(f"/tasks/{t}/act", json={"action": "later"}).json()["status"] == "todo"
    assert hive.get(f"/api/tasks/{t}").json()["metadata"]["shelf"] == "later"


def test_the_board_renders_choices_trash_and_restore():
    html = (Path(__file__).resolve().parent.parent / "tools" / "board.html").read_text()
    for needle in ("data-act=", "data-trash=", "data-restore=", "function undoToast", "i.choice_rec", "data-needstext", "asked by"):
        assert needle in html, needle


def test_finished_work_without_a_pull_request_is_accepted_here_not_sent_to_github(hive):
    t = _card(hive, "Wind")
    hive.patch(f"/api/tasks/{t}", json={"status": "needs-review"})
    i = _item(hive, t)
    keys = [c["key"] for c in i["choices"]]
    assert i["kind"] == "merge" and i["choice_rec"] == "done" and "pr" not in keys and "back" in keys
    hive.patch(f"/api/tasks/{t}", json={"metadata": {"prs": [{"repo": "a/b", "number": 3, "state": "review", "url": "https://x"}]}})
    assert _item(hive, t)["choice_rec"] == "pr"


def test_sending_finished_work_back_needs_words_and_the_box_opens_for_it(hive):
    t = _card(hive, "Health bars")
    hive.patch(f"/api/tasks/{t}", json={"status": "needs-review"})
    back = next(c for c in _item(hive, t)["choices"] if c["key"] == "back")
    assert back.get("needs_text")
    with pytest.raises(task_actions.ActionError):
        task_actions.act(hive.db, t, "back", "", "Kai")
    assert task_actions.act(hive.db, t, "back", "the clouds hide the wind arrow", "Kai")["status"] == "todo"


def test_a_give_back_that_asks_a_question_recommends_answering_it_and_says_who_asks(hive):
    t = _card(hive, "Score table")
    hive.post("/api/tasks/next?project=web&agent=ana-agent")
    q = "release?agent=ana-agent&reason=One%20row%20per%20order%20or%20per%20item%3F"
    refused = hive.post(f"/api/tasks/{t}/{q}")
    assert refused.status_code == 422 and "options" in refused.json()["detail"], "a question with no choice never reaches a person"
    assert hive.get(f"/api/tasks/{t}").json()["status"] == "in-progress", "and nothing changed"
    r = hive.post(f"/api/tasks/{t}/{q}", json={"options": [{"key": "order", "label": "One row per order"},
                                                           {"key": "item", "label": "One row per item"}], "recommended": "order"})
    assert r.status_code == 200 and r.json()["status"] == "todo"
    d = _item(hive, r.json()["decision"])
    assert d["kind"] == "decide" and d["recommended"] == "order" and [o["key"] for o in d["options"]] == ["order", "item"]
    assert hive.get(f"/api/tasks/{t}").json()["metadata"]["blocked_by"] == [r.json()["decision"]], "the card waits for the answer"
    assert hive.post("/api/tasks/next?project=web&agent=ana-agent").json()["task"] is None, "and is not handed out before it"
    assert hive.post(f"/api/tasks/{r.json()['decision']}/decide", json={"choice": "item"}).status_code == 200
    assert hive.post("/api/tasks/next?project=web&agent=ana-agent").json()["task"]["id"] == t, "answered: the work is free again"


def test_a_give_back_without_a_question_keeps_its_choices(hive):
    t = _card(hive, "Score table")
    hive.post("/api/tasks/next?project=web&agent=ana-agent")
    assert hive.post(f"/api/tasks/{t}/release?agent=ana-agent&reason=Waits%20for%20flux%20%23159").status_code == 200
    i = _item(hive, t)
    assert i["kind"] == "returned" and i["choice_rec"] and len(i["choices"]) >= 2 and i["asked_by"]


def test_a_decision_can_be_undone_by_its_maker_for_ten_minutes(hive, monkeypatch):
    """1e93a5aa: Decide has Undo, as Trash does. The answer written on the card that asked is withdrawn there too."""
    from total_recall import task_decisions
    work = _card(hive, "Ship the export")
    opts = [{"key": "csv", "label": "CSV"}, {"key": "xlsx", "label": "Excel"}]
    d = _card(hive, "DECIDE: which format", kind="decide", options=opts, recommended="csv", asked_on=work)
    task_decisions.decide(hive.db, d, "csv", "", "Chris")
    with pytest.raises(task_actions.ActionError, match="only Chris"):
        task_actions.act(hive.db, d, "undecide", "", "Fahed")
    assert task_actions.act(hive.db, d, "undecide", "", "Chris")["status"] == "todo"
    got = hive.get(f"/api/tasks/{d}").json()
    assert "decision" not in got["metadata"] and got["metadata"]["undone"]["was"] == "CSV"
    assert any("Answer withdrawn" in c["body"] for c in hive.get(f"/api/tasks/{work}/comments").json()["results"])
    assert _item(hive, d)["id"] == d, "it waits in the inbox again"
    with pytest.raises(task_actions.ActionError, match="no decision"):
        task_actions.act(hive.db, d, "undecide", "", "Chris")
    task_decisions.decide(hive.db, d, "xlsx", "", "Chris")
    real = task_actions.time.time
    monkeypatch.setattr(task_actions.time, "time", lambda: real() + task_actions.UNDO_SECONDS + 5)
    with pytest.raises(task_actions.ActionError, match="ten minutes"):
        task_actions.act(hive.db, d, "undecide", "", "Chris")
