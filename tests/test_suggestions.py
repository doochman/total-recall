"""Partners' suggestions where the decision is taken: a guest's (or a Trello member's) answer is kept as a suggestion, and whoever
decides sees it next to the options in the inbox, and the decision records what had been suggested."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from total_recall import task_decisions, task_inbox

OPTIONS = [{"key": "a", "label": "Three projects, one seat"}, {"key": "b", "label": "Unlimited projects. One seat"}]


def note(body, author="Gus Guest (guest)", at=1.0, kind="note"):
    return {"body": body, "author": author, "at": at, "kind": kind}


class TestReadingSuggestions:
    def test_the_form_written_is_the_form_read(self):
        body = task_decisions.suggestion_body("b", "Unlimited projects. One seat", "cheaper to start")
        assert body == "Suggests b: Unlimited projects. One seat. cheaper to start"
        got = task_decisions.suggestions([note(body)], OPTIONS)
        assert got == [{"by": "Gus Guest (guest)", "choice": "b", "label": "Unlimited projects. One seat", "text": "cheaper to start", "at": 1.0}]

    def test_something_else_and_a_trello_suggestion_are_read(self):
        got = task_decisions.suggestions([
            note(task_decisions.suggestion_body("other", "", "a 30-day trial"), "Fay Founder (guest)"),
            note("Suggests a: Three projects, one seat. fits our pilots (from Trello)", "Sam Stakeholder (Trello)", at=2.0),
        ], OPTIONS)
        assert [(g["by"], g["choice"], g["text"]) for g in got] == [
            ("Fay Founder (guest)", "other", "a 30-day trial"), ("Sam Stakeholder (Trello)", "a", "fits our pilots")]

    def test_a_newer_suggestion_from_the_same_person_replaces_the_older(self):
        got = task_decisions.suggestions([note("Suggests a: Three projects, one seat.", at=1.0),
                                          note("Suggests b: Unlimited projects. One seat. changed my mind", at=2.0)], OPTIONS)
        assert len(got) == 1 and got[0]["choice"] == "b" and got[0]["text"] == "changed my mind"

    def test_ordinary_comments_and_unknown_keys_are_not_suggestions(self):
        assert task_decisions.suggestions([note("Suggests we wait a week."), note("Suggests z: Gone option."),
                                           note("Suggests a: Three projects, one seat.", kind="evidence"),
                                           note("Looks right to me.")], OPTIONS) == []


@pytest.fixture()
def hive(tmp_path):
    from fastapi.testclient import TestClient as HiveClient

    from total_recall.hive_server import make_hive_app

    path = str(tmp_path / "hive.db")
    with HiveClient(make_hive_app(path)) as client:
        client.db = path
        yield client


def decision(hive, title="DECIDE: free tier", project="p"):
    return hive.post("/api/tasks", json={"title": title, "project": project, "description": "**Accept.** decided.",
                                         "metadata": {"kind": "decide", "options": OPTIONS, "recommended": "a"}}).json()["id"]


class TestTheInbox:
    def test_a_decision_in_the_inbox_carries_its_suggestions(self, hive):
        task_id = decision(hive)
        hive.post(f"/api/tasks/{task_id}/comments", json={"body": "Suggests b: Unlimited projects. One seat. cheaper (from Trello)",
                                                          "author": "Sam Stakeholder (Trello)", "kind": "note"})
        item = next(i for i in task_inbox.inbox(hive.db)["items"] if i["id"] == task_id)
        assert item["kind"] == "decide"
        assert [(s["by"], s["choice"], s["text"]) for s in item["suggestions"]] == [("Sam Stakeholder (Trello)", "b", "cheaper")]

    def test_other_inbox_items_carry_an_empty_list(self, hive):
        hive.post("/api/tasks", json={"title": "Do the step", "project": "p", "description": "**Accept.** done.", "metadata": {"kind": "you"}})
        assert all(i["suggestions"] == [] for i in task_inbox.inbox(hive.db)["items"] if i["kind"] != "decide")

    def test_the_decision_records_what_had_been_suggested(self, hive):
        task_id = decision(hive)
        hive.post(f"/api/tasks/{task_id}/comments", json={"body": task_decisions.suggestion_body("b", OPTIONS[1]["label"]),
                                                          "author": "Fay Founder (guest)", "kind": "note"})
        got = task_decisions.decide(hive.db, task_id, "a", by="Chris")
        assert got["suggestions"] == [{"by": "Fay Founder (guest)", "choice": "b"}]
        assert got["followed_recommendation"] is True

    def test_a_decision_with_no_suggestions_records_none(self, hive):
        assert "suggestions" not in task_decisions.decide(hive.db, decision(hive), "a", by="Chris")


_spec = importlib.util.spec_from_file_location("memory_explorer_suggestions", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

OWNER = {"Tailscale-User-Login": "owner@example.com", "Tailscale-User-Name": "Olive Owner", "X-Forwarded-For": "100.64.0.1"}
GUEST = {"Tailscale-User-Login": "guest@example.org", "Tailscale-User-Name": "Gus Guest", "X-Forwarded-For": "100.64.0.2"}


def test_a_guest_suggests_on_the_board_and_the_owner_sees_it_in_the_inbox(tmp_path, monkeypatch):
    monkeypatch.setenv("TR_BOARD_OWNERS", "owner@example.com")
    monkeypatch.setenv("TR_BOARD_GUEST_PROJECTS", "open-project")
    monkeypatch.delenv("TR_BOARD_DESK_NAME", raising=False)
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    c = TestClient(me.make_app(path, None), follow_redirects=False)
    card = c.post("/tasks", json={"title": "DECIDE: free tier", "project": "open-project",
                                  "metadata": {"project": "open-project", "kind": "decide", "options": OPTIONS, "recommended": "a"}}).json()["task_id"]
    r = c.post(f"/tasks/{card}/decide", headers=GUEST, json={"choice": "b", "text": "cheaper to start"})
    assert r.status_code == 200 and r.json()["suggested"] is True
    inbox = c.get("/inbox?project=open-project", headers=OWNER).json()
    item = next(i for i in inbox["items"] if i["id"] == card)
    assert [(s["by"], s["choice"], s["text"]) for s in item["suggestions"]] == [("Gus Guest (guest)", "b", "cheaper to start")]
    decided = c.post(f"/tasks/{card}/decide", headers=OWNER, json={"choice": "a"}).json()["decision"]
    assert decided["suggestions"] == [{"by": "Gus Guest (guest)", "choice": "b"}]
