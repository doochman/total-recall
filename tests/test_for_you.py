"""For you: an inbox item addressed to a person by name (metadata.for, or @name in the title or the question that brought it),
marked for that person and kept on its own with ?for=me (total_recall.task_inbox.addressed, aliases, for_person)."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from total_recall import task_inbox

ACCEPT = "**Accept.** the thing is true and checked."
DECIDE = {"kind": "decide", "options": [{"key": "a", "label": "First"}, {"key": "b", "label": "Second"}], "recommended": "a"}


class TestAddressed:
    def test_metadata_for_a_title_mention_and_a_question_mention(self):
        got = task_inbox.addressed({"for": ["Fahed"]}, "Pricing for @Jeff", {"kind": "question", "body": "@chris and @Jeff: which tier?"})
        assert got == ["fahed", "jeff", "chris"]

    def test_an_email_address_is_not_a_mention_and_a_note_does_not_address(self):
        assert task_inbox.addressed({}, "Mail jeff@example.com about it", {"kind": "note", "body": "@chris FYI"}) == []

    def test_a_single_name_in_for_is_read_as_a_list(self):
        assert task_inbox.addressed({"for": "Jeff"}, "A card") == ["jeff"]


class TestAliases:
    def test_a_person_is_known_by_login_its_first_part_full_name_and_first_name(self):
        assert task_inbox.aliases({"login": "Jeff.Watson@Example.com", "name": "Jeff  Watson"}) == {
            "jeff.watson@example.com", "jeff.watson", "jeff watson", "jeffwatson", "jeff"}

    def test_a_link_only_login_is_not_a_name(self):
        assert task_inbox.aliases({"login": "link:ab12cd34", "name": "Fahed Saleh"}) == {"fahed saleh", "fahedsaleh", "fahed"}


@pytest.fixture()
def hive(tmp_path):
    from fastapi.testclient import TestClient as HiveClient

    from total_recall.hive_server import make_hive_app

    path = str(tmp_path / "hive.db")
    with HiveClient(make_hive_app(path)) as client:
        client.db = path
        yield client


def card(hive, title, **metadata):
    return hive.post("/api/tasks", json={"title": title, "project": "p", "description": ACCEPT, "metadata": metadata}).json()["id"]


class TestTheInbox:
    def test_metadata_for_is_kept_as_a_list(self, hive):
        task_id = card(hive, "DECIDE: launch date", **DECIDE, **{"for": " Jeff "})
        assert hive.get(f"/api/tasks/{task_id}").json()["metadata"]["for"] == ["Jeff"]

    def test_items_say_who_they_are_for_and_for_person_marks_and_keeps_them(self, hive):
        mine = card(hive, "DECIDE: launch date", **DECIDE, **{"for": ["Jeff"]})
        asked = card(hive, "Which customer first")
        r = hive.post(f"/api/tasks/{asked}/comments", json={"body": "@jeff which customer should the demo name?", "author": "claude",
                                                           "kind": "question", "options": [{"key": "a", "label": "Acme"},
                                                                                            {"key": "b", "label": "Bolt"}],
                                                           "recommended": "a"})
        asked = r.json()["decision"]   # a question is a choice: it reaches Jeff as a decision the card waits for
        card(hive, "DECIDE: queue backend", **DECIDE)
        box = task_inbox.inbox(hive.db)
        assert {i["id"]: i["for"] for i in box["items"]}[mine] == ["jeff"]
        jeff = {"login": "jeff@example.com", "name": "Jeff Watson"}
        marked = task_inbox.for_person(task_inbox.inbox(hive.db), jeff)
        assert marked["for_me"] == 2 and len(marked["items"]) == 3
        only = task_inbox.for_person(task_inbox.inbox(hive.db), jeff, only=True)
        assert {i["id"] for i in only["items"]} == {mine, asked}
        assert only["counts"]["decide"] == 2
        assert only["minutes"] == 2 + 2, "two decisions, two minutes each"

    def test_nothing_addressed_means_nothing_for_anyone(self, hive):
        card(hive, "DECIDE: queue backend", **DECIDE)
        box = task_inbox.for_person(task_inbox.inbox(hive.db), {"login": "fahed@example.com", "name": "Fahed"}, only=True)
        assert box["items"] == [] and box["for_me"] == 0 and box["minutes"] == 0


_spec = importlib.util.spec_from_file_location("memory_explorer_for_you", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

OWNER = {"Tailscale-User-Login": "owner@example.com", "Tailscale-User-Name": "Olive Owner", "X-Forwarded-For": "100.64.0.1"}
GUEST = {"Tailscale-User-Login": "gus@example.org", "Tailscale-User-Name": "Gus Guest", "X-Forwarded-For": "100.64.0.2"}


def test_a_guest_sees_what_is_addressed_to_them_and_can_keep_just_that(tmp_path, monkeypatch):
    monkeypatch.setenv("TR_BOARD_OWNERS", "owner@example.com")
    monkeypatch.setenv("TR_BOARD_GUEST_PROJECTS", "open-project")
    monkeypatch.delenv("TR_BOARD_DESK_NAME", raising=False)
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    c = TestClient(me.make_app(path, None), follow_redirects=False)
    ids = [c.post("/tasks", json={"title": title, "project": "open-project", "metadata": {"project": "open-project", **DECIDE}}).json()["task_id"]
           for title in ("DECIDE: pricing for @Gus", "DECIDE: queue backend")]
    everything = c.get("/inbox?project=open-project", headers=GUEST).json()
    assert everything["for_me"] == 1 and {i["id"]: i["for_me"] for i in everything["items"]} == {ids[0]: True, ids[1]: False}
    only = c.get("/inbox?project=open-project&for=me", headers=GUEST).json()
    assert [i["id"] for i in only["items"]] == [ids[0]]
    assert c.get("/inbox?project=open-project&for=me", headers=OWNER).json()["items"] == []
