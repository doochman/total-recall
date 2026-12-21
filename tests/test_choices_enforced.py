"""Anything that reaches a person is a choice, and the Hive enforces it (task_decisions.person_card_problem).

Chris, 21 Dec 2026: "I always want options presented to me." Until then the rule lived in skills and prompts, so some agents
followed it and some did not: decisions arrived with no options, and questions arrived as prose in a give-back.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

OPTS = [{"key": "a", "label": "Keep it"}, {"key": "b", "label": "Drop it", "detail": "and say why"}]


@pytest.fixture()
def hive(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app
    for k in ("HIVE_SECRET", "HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN", "TR_SERVER_MODE"):
        monkeypatch.delenv(k, raising=False)
    with TestClient(make_hive_app(str(tmp_path / "h.db"))) as client:
        client.db = str(tmp_path / "h.db")
        yield client


def _card(h, title, **meta):
    return h.post("/api/tasks", json={"title": title, "project": "p", "description": "**Accept.** checked.", "metadata": meta})


def _held(h, title="Work"):
    t = _card(h, title).json()["id"]
    assert h.post(f"/api/tasks/{t}/claim?agent=claude").status_code == 200
    return t


def test_a_decision_without_a_choice_is_refused_by_kind_or_by_title(hive):
    for title, meta in (("Pick a colour", {"kind": "decide"}), ("DECIDE: a colour", {}),
                        ("DECIDE: one option", {"options": OPTS[:1], "recommended": "a"}),
                        ("DECIDE: no pick", {"options": OPTS})):
        r = _card(hive, title, **meta)
        assert r.status_code == 422 and "metadata.options" in r.json()["detail"], title
    assert _card(hive, "DECIDE: a colour", options=OPTS, recommended="a").status_code == 200
    assert _card(hive, "Decide, step 1: three forks").status_code == 200, "a work card that starts with the word is work"
    assert _card(hive, "YOU: rotate the token", kind="you").status_code == 200, "a person's step comes with Done / Not now"


def test_a_work_card_cannot_be_turned_into_a_decision_without_options(hive):
    t = _card(hive, "Work").json()["id"]
    assert hive.patch(f"/api/tasks/{t}", json={"metadata": {"kind": "decide"}}).status_code == 422
    assert hive.patch(f"/api/tasks/{t}", json={"title": "DECIDE: work"}).status_code == 422
    assert hive.patch(f"/api/tasks/{t}", json={"metadata": {"kind": "decide", "options": OPTS, "recommended": "b"}}).status_code == 200
    assert hive.patch(f"/api/tasks/{t}", json={"metadata": {"options": None}}).status_code == 422, "nor have its options taken away"


def test_an_older_decision_without_options_can_still_be_edited_and_given_them(hive):
    t = _card(hive, "old").json()["id"]
    with sqlite3.connect(hive.db) as db:
        db.execute("UPDATE tasks SET title = 'DECIDE: old', metadata_json = ? WHERE id = ?", (json.dumps({"project": "p"}), t))
    assert hive.patch(f"/api/tasks/{t}", json={"priority": 3}).status_code == 200, "the groomer can still rank it"
    assert hive.patch(f"/api/tasks/{t}", json={"metadata": {"options": OPTS}}).status_code == 422, "half a choice is not one"
    assert hive.patch(f"/api/tasks/{t}", json={"metadata": {"options": OPTS, "recommended": "a"}}).status_code == 200


def test_a_give_back_that_asks_brings_options_and_one_that_does_not_need_any(hive):
    t = _held(hive)
    r = hive.post(f"/api/tasks/{t}/release?agent=claude&reason=Rows%20per%20order%3F")
    assert r.status_code == 422 and "options" in r.json()["detail"]
    bad = hive.post(f"/api/tasks/{t}/release?agent=claude&reason=Rows%20per%20order%3F", json={"options": OPTS, "recommended": "z"})
    assert bad.status_code == 422, "the recommendation must be one of the options"
    assert hive.get(f"/api/tasks/{t}").json()["status"] == "in-progress", "a refusal changes nothing"
    url = "Blocked on https://example.com/issue?id=7 being fixed"
    assert hive.post(f"/api/tasks/{t}/release", params={"agent": "claude", "reason": url}).status_code == 200, "a ?query is no question"


def test_a_question_on_a_decision_is_about_its_own_options(hive):
    d = _card(hive, "DECIDE: a colour", options=OPTS, recommended="a").json()["id"]
    r = hive.post(f"/api/tasks/{d}/comments", json={"body": "Should b also cover grey?", "author": "claude", "kind": "question"})
    assert r.status_code == 200 and r.json()["kind"] == "question"


def test_the_work_mcp_asks_with_options(hive, monkeypatch):
    from total_recall import work_mcp
    monkeypatch.setattr(work_mcp, "http", lambda m, p, b=None, raw=None: hive.request(m, p, json=b).json())
    t = _held(hive)
    out = work_mcp.call_tool("release", {"card": t, "reason": "Keep the old column?", "options": OPTS, "recommended": "a",
                                         "agent": "claude"})
    decision = hive.get(f"/api/tasks/{out['decision']}").json()
    assert decision["metadata"]["kind"] == "decide" and decision["metadata"]["recommended"] == "a"
    assert decision["metadata"]["created_by"] == "claude" and decision["metadata"]["asked_on"] == t
    w = _card(hive, "More work").json()["id"]
    q = work_mcp.call_tool("evidence", {"card": w, "kind": "question", "text": "Which estate?", "options": OPTS,
                                        "recommended": "b", "agent": "claude"})
    assert hive.get(f"/api/tasks/{q['decision']}").json()["title"] == "DECIDE: Which estate?"
    schema = {t["name"]: t["inputSchema"]["properties"] for t in work_mcp.TOOLS}
    assert {"options", "recommended"} <= set(schema["release"]) and {"options", "recommended"} <= set(schema["evidence"])


def test_tr_reads_options_from_one_flag():
    import importlib.machinery
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "scripts" / "tr"
    loader = importlib.machinery.SourceFileLoader("tr_script", str(path))
    spec = importlib.util.spec_from_loader("tr_script", loader)
    tr = importlib.util.module_from_spec(spec)
    loader.exec_module(tr)
    flags, _ = tr.opts(["--options", "a=Keep it|b=Drop it", "--rec", "a"])
    assert tr.choice(flags) == {"options": [{"key": "a", "label": "Keep it"}, {"key": "b", "label": "Drop it"}], "recommended": "a"}
    assert tr.choice({}) == {}


def test_the_inbox_shows_a_question_once_and_no_give_back_the_machine_made(hive):
    """The decision a question opened is the person's; the card that waits for it is not shown beside it. A lease that ran out
    asks nothing: the card is back in the queue, out of the person's way."""
    from total_recall import task_inbox
    t = _held(hive)
    d = hive.post(f"/api/tasks/{t}/release?agent=claude&reason=Rows%20per%20order%3F",
                  json={"options": OPTS, "recommended": "a"}).json()["decision"]
    ids = lambda: {i["id"]: i["kind"] for i in task_inbox.inbox(hive.db, "p")["items"]}  # noqa: E731
    assert ids() == {d: "decide"}, "one item: the decision"
    assert hive.post(f"/api/tasks/{d}/decide", json={"choice": "a"}).status_code == 200
    assert t not in ids(), "answered: the card goes back to the agents, not to the person"
    e = _held(hive, "Expires")
    with sqlite3.connect(hive.db) as db:
        m = json.loads(db.execute("SELECT metadata_json FROM tasks WHERE id = ?", (e,)).fetchone()[0])
        m.update(claimed_by=None, lease_expires=None, released={"by": "claude", "at": 1, "reason": "the lease ran out"})
        db.execute("UPDATE tasks SET status = 'todo', metadata_json = ? WHERE id = ?", (json.dumps(m), e))
    assert e not in ids(), "a lease that ran out is not a question"
    g = _held(hive, "Given back")
    hive.post(f"/api/tasks/{g}/release?agent=claude&reason=Needs%20the%20vault%20key%20from%20a%20person.")
    assert ids().get(g) == "returned", "a give-back that says what it needs still reaches the person"


def test_the_answer_is_written_on_the_card_that_asked(hive):
    t = _held(hive)
    d = hive.post(f"/api/tasks/{t}/release?agent=claude&reason=Rows%20per%20order%3F",
                  json={"options": OPTS, "recommended": "a"}).json()["decision"]
    hive.post(f"/api/tasks/{d}/decide", json={"choice": "b", "text": "per item is what finance reads"})
    last = hive.get(f"/api/tasks/{t}/comments").json()["results"][-1]
    assert last["body"].startswith(f"**Answered in {d[:8]}: Drop it.**") and "finance" in last["body"]


def test_a_label_in_kind_is_refused_with_where_it_goes(hive):
    r = _card(hive, "Copilot reads the rail", kind="api")
    assert r.status_code == 422 and "metadata.area" in r.json()["detail"]
    t = _card(hive, "Copilot reads the rail", area="api").json()["id"]
    assert hive.patch(f"/api/tasks/{t}", json={"metadata": {"kind": "build"}}).status_code == 422
    assert hive.patch(f"/api/tasks/{t}", json={"metadata": {"kind": None}}).status_code == 200, "clearing it is fine"


def test_a_question_asked_later_on_a_given_back_card_answers_its_give_back(hive):
    """A groomer (or the person) turns an old prose give-back into a decision with a question comment: once answered, the
    card goes to the agents and does not come back to the inbox."""
    from total_recall import task_inbox
    t = _held(hive)
    hive.post(f"/api/tasks/{t}/release?agent=claude&reason=Left%20the%20part%20nobody%20named.")
    d = hive.post(f"/api/tasks/{t}/comments", json={"body": "Which part next?", "author": "groomer", "kind": "question",
                                                    "options": OPTS, "recommended": "a"}).json()["decision"]
    ids = lambda: {i["id"] for i in task_inbox.inbox(hive.db, "p")["items"]}  # noqa: E731
    assert ids() == {d}
    hive.post(f"/api/tasks/{d}/decide", json={"choice": "a"})
    assert t not in ids()
