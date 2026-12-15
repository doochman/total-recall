"""The person on the loop (total_recall.task_inbox): one inbox ranked by what it frees, the later shelf, and the grooming queue."""
from __future__ import annotations

import json
import sqlite3
import time

import pytest

from total_recall import task_inbox

ACCEPT = "**Accept.** the thing is true and checked."
DECIDE = {"kind": "decide", "options": [{"key": "a", "label": "First"}, {"key": "b", "label": "Second"}], "recommended": "a"}


@pytest.fixture()
def hive(tmp_path):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    path = str(tmp_path / "hive.db")
    with TestClient(make_hive_app(path)) as client:
        client.db = path
        yield client


def card(hive, title, project="p", description=ACCEPT, **metadata):
    return hive.post("/api/tasks", json={"title": title, "project": project, "description": description, "metadata": metadata}).json()["id"]


def age(hive, task_id, days):
    conn = sqlite3.connect(hive.db)
    conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (time.time() - days * 86400, task_id))
    conn.commit()
    conn.close()


class TestInbox:
    def test_a_decision_that_frees_more_work_comes_first(self, hive):
        small = card(hive, "Decide the small thing", **DECIDE)
        big = card(hive, "Decide the big thing", **DECIDE)
        for n in range(3):
            card(hive, f"waits on big {n}", blocked_by=[big])
        card(hive, "waits on small", blocked_by=[small])
        items = hive.get("/api/inbox?project=p").json()["items"]
        assert [i["id"] for i in items] == [big, small]
        assert items[0]["unblocks"] == 3 and items[0]["label"] == "Decide" and items[0]["why"] == "Recommended: First"

    def test_work_waiting_behind_a_chain_counts_once_for_the_root(self, hive):
        root = card(hive, "Decide the root", **DECIDE)
        mid = card(hive, "middle", blocked_by=[root])
        card(hive, "leaf", blocked_by=[mid])
        top = hive.get("/api/inbox?project=p").json()["items"][0]
        assert top["id"] == root and top["unblocks"] == 2

    def test_an_answered_decision_and_ordinary_work_are_not_in_it(self, hive):
        d = card(hive, "Decide", **DECIDE)
        card(hive, "ordinary work")
        assert hive.post(f"/api/tasks/{d}/decide", json={"choice": "a"}).status_code == 200
        assert hive.get("/api/inbox?project=p").json()["items"] == []

    def test_a_card_given_back_asks_the_person_to_unblock_it(self, hive):
        t = card(hive, "work an agent took")
        assert hive.post("/api/tasks/next?project=p&agent=bot&lease_seconds=600").json()["task"]["id"] == t
        hive.post(f"/api/tasks/{t}/release?agent=bot&reason=" + "needs a key only Chris has")
        item = hive.get("/api/inbox?project=p").json()["items"][0]
        assert (item["id"], item["kind"]) == (t, "returned") and "needs a key" in item["why"] and "**" not in item["why"]

    def test_a_card_in_review_is_a_merge_and_a_person_task_is_a_do(self, hive):
        r = card(hive, "finished work")
        hive.patch(f"/api/tasks/{r}", json={"status": "needs-review"})
        y = card(hive, "YOU 3: sign the form", kind="you")
        kinds = {i["id"]: i["kind"] for i in hive.get("/api/inbox?project=p").json()["items"]}
        assert kinds == {r: "merge", y: "you"}

    def test_an_expired_lease_is_stalled_and_live_agents_are_listed(self, hive):
        live = card(hive, "being worked")
        hive.post("/api/tasks/next?project=p&agent=busy&lease_seconds=600")
        gone = card(hive, "abandoned")
        hive.patch(f"/api/tasks/{gone}", json={"status": "in-progress", "metadata": {"claimed_by": "ghost", "lease_expires": time.time() - 60}})
        r = hive.get("/api/inbox?project=p").json()
        assert [(i["id"], i["kind"]) for i in r["items"]] == [(gone, "stalled")]
        assert live in [w["id"] for w in r["working"]] and r["minutes"] > 0

    def test_a_blocker_in_another_project_still_counts(self, hive):
        d = card(hive, "Decide across", project="other", **DECIDE)
        card(hive, "waits across", project="p", blocked_by=[d])
        item = hive.get("/api/inbox?project=other").json()["items"][0]
        assert item["unblocks"] == 1


class TestShelf:
    def test_only_old_ordinary_cards_are_offered_and_nothing_moves_without_apply(self, hive):
        old = card(hive, "old idea")
        age(hive, old, 40)
        young = card(hive, "fresh idea")
        dec = card(hive, "Decide old", **DECIDE)
        age(hive, dec, 40)
        sprint = card(hive, "old but this sprint", sprint="S1")
        age(hive, sprint, 40)
        r = hive.post("/api/shelf?project=p").json()
        assert (r["applied"], [c["id"] for c in r["cards"]]) == (False, [old])
        assert "shelf" not in hive.get(f"/api/tasks/{old}").json()["metadata"]
        assert young not in [c["id"] for c in r["cards"]]

    def test_apply_shelves_hides_from_the_inbox_and_unshelve_brings_it_back(self, hive):
        old = card(hive, "YOU old step", kind="you")
        stale = card(hive, "stale idea")
        age(hive, stale, 45)
        before = hive.get(f"/api/tasks/{stale}").json()["updated_at"]
        assert hive.post("/api/shelf?project=p&apply=true").json()["count"] == 1
        got = hive.get(f"/api/tasks/{stale}").json()
        assert got["metadata"]["shelf"] == "later" and got["updated_at"] == pytest.approx(before)
        assert hive.get("/api/inbox?project=p").json()["shelved"] == 1
        notes = hive.get(f"/api/tasks/{stale}/comments").json()
        assert any("later shelf" in n["body"] and n["kind"] == "event" for n in notes["results"])
        assert hive.post(f"/api/tasks/{stale}/unshelve").status_code == 200
        assert "shelf" not in hive.get(f"/api/tasks/{stale}").json()["metadata"]
        assert old in [i["id"] for i in hive.get("/api/inbox?project=p").json()["items"]]

    def test_zero_days_is_refused(self, hive):
        assert hive.post("/api/shelf?days=0").status_code == 422

    def test_unshelve_of_a_missing_card_is_404(self, hive):
        assert hive.post("/api/tasks/nope/unshelve").status_code == 404


class TestGroom:
    def test_reasons_are_in_words_and_lenses_wait_for_an_opinion(self, hive):
        vague = card(hive, "vague idea", description="make it better")
        fork = card(hive, "pick a storage engine", badge="fork", lenses=["fork", "ux"])
        q = {i["id"]: i for i in hive.get("/api/groom?project=p").json()["queue"]}
        assert "no Accept line" in q[vague]["reasons"][0]
        assert {"asks for a second opinion (fork) and has none", "asks for a second opinion (ux) and has none"} <= set(q[fork]["reasons"])
        assert q[fork]["score"] > q[vague]["score"]
        assert hive.post(f"/api/tasks/{fork}/comments", json={"author": "reviewer", "kind": "opinion", "body": "Lens: fork\n\nTwo paths..."}).status_code == 200
        q = {i["id"]: i for i in hive.get("/api/groom?project=p").json()["queue"]}
        assert q[fork]["reasons"] == ["asks for a second opinion (ux) and has none"]

    def test_a_card_whose_blockers_all_closed_can_move_up(self, hive):
        a = card(hive, "first")
        b = card(hive, "second", blocked_by=[a])
        hive.patch(f"/api/tasks/{a}", json={"status": "done"})
        reasons = {i["id"]: i["reasons"] for i in hive.get("/api/groom?project=p").json()["queue"]}
        assert reasons[b] == ["every card it waited on is closed: it can move up"]

    def test_lenses_are_published_with_their_questions(self, hive):
        assert set(hive.get("/api/groom").json()["lenses"]) == set(task_inbox.LENSES)


def test_opinions_are_grouped_by_lens():
    got = task_inbox.opinions([{"kind": "opinion", "body": "Lens: UX\n\nfine"}, {"kind": "opinion", "body": "no lens line"},
                               {"kind": "note", "body": "Lens: ux"}])
    assert {k: len(v) for k, v in got.items()} == {"ux": 1, "general": 1}


def test_a_card_with_unreadable_metadata_does_not_stop_the_inbox(tmp_path):
    from total_recall.hive_server import make_hive_app  # noqa: F401  (creates nothing; the table is made below)
    path = str(tmp_path / "t.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tasks (id TEXT, title TEXT, description TEXT, status TEXT, priority INT, branch TEXT, created_at REAL, updated_at REAL, metadata_json TEXT)")
    conn.execute("INSERT INTO tasks VALUES ('x', 'broken', '', 'todo', 1, '', 0, 0, '{not json')")
    conn.execute("INSERT INTO tasks VALUES ('y', 'Decide', '', 'todo', 1, '', 0, 0, ?)", (json.dumps(DECIDE),))
    conn.commit()
    conn.close()
    assert [i["id"] for i in task_inbox.inbox(path)["items"]] == ["y"]


def test_lenses_written_as_text_become_a_clean_list(hive):
    t = card(hive, "a card", lenses="UX, fork ux")
    assert hive.get(f"/api/tasks/{t}").json()["metadata"]["lenses"] == ["ux", "fork"]


def test_next_never_hands_out_a_shelved_card_or_a_person_step(hive):
    shelved = card(hive, "resting idea")
    hive.patch(f"/api/tasks/{shelved}", json={"metadata": {"shelf": "later"}})
    card(hive, "YOU: sign the form", kind="you")
    assert hive.post("/api/tasks/next?project=p&agent=bot").json()["task"] is None
    hive.post(f"/api/tasks/{shelved}/unshelve")
    assert hive.post("/api/tasks/next?project=p&agent=bot").json()["task"]["id"] == shelved


def test_a_closed_card_gives_up_its_lease_but_keeps_who_claimed_it(hive):
    t = card(hive, "claimed work")
    hive.post("/api/tasks/next?project=p&agent=bot&lease_seconds=600")
    assert "lease_expires" in hive.get(f"/api/tasks/{t}").json()["metadata"]
    hive.patch(f"/api/tasks/{t}", json={"status": "done"})
    meta = hive.get(f"/api/tasks/{t}").json()["metadata"]
    assert meta["claimed_by"] == "bot" and "lease_expires" not in meta


def test_closing_a_card_that_still_waits_says_so_and_is_not_refused(hive):
    first = card(hive, "first")
    later = card(hive, "later", blocked_by=[first])
    r = hive.patch(f"/api/tasks/{later}", json={"status": "done"})
    assert r.status_code == 200 and r.json()["closed_with_open_blockers"] == [first]
    events = [n["body"] for n in hive.get(f"/api/tasks/{later}/comments").json()["results"] if n["kind"] == "event"]
    assert any(f"while still waiting for {first[:8]}" in e for e in events)
    free = card(hive, "free")
    r = hive.patch(f"/api/tasks/{free}", json={"status": "done"})
    assert "closed_with_open_blockers" not in r.json()


def test_next_withholds_a_card_whose_blocker_is_open_even_by_a_short_id_and_after_the_same_agent_held_it(hive):
    dec = card(hive, "Decide first", kind="decide", options=[{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], recommended="a")
    work = card(hive, "work after the decision")
    assert hive.post("/api/tasks/next?project=p&agent=bot").json()["task"]["id"] == work      # claimed before the block existed
    hive.post(f"/api/tasks/{work}/release?agent=bot&reason=wait")
    conn = sqlite3.connect(hive.db)                                                         # a short id written past the API's cleaning
    conn.execute("UPDATE tasks SET metadata_json = json_set(metadata_json, '$.blocked_by', json_array(?)) WHERE id = ?", (dec[:8], work))
    conn.commit()
    conn.close()
    assert hive.post("/api/tasks/next?project=p&agent=bot").json()["task"] is None
    hive.post(f"/api/tasks/{dec}/decide", json={"choice": "a"})
    assert hive.post("/api/tasks/next?project=p&agent=bot").json()["task"]["id"] == work


@pytest.mark.parametrize("sprint,prio,warned", [("S1", 50, False), ("S1", 150, True), ("S2", 150, False), ("S2", 20, True),
                                                ("later", 250, False), ("later", 199, True)])
def test_the_linter_warns_when_priority_and_sprint_disagree(sprint, prio, warned):
    from total_recall import task_schema
    t = {"title": "x", "status": "todo", "priority": prio, "description": ACCEPT,
         "metadata": {"project": "p", "sprint": sprint, "badge": "bug", "size": "S", "model_tier": "capable", "model_why": "x"}}
    assert any(p["field"] == "priority" for p in task_schema.lint(t)) is warned


def test_a_priority_below_one_is_refused(hive):
    assert hive.post("/api/tasks", json={"title": "x", "project": "p", "priority": 0}).status_code == 422
    t = card(hive, "y")
    assert hive.patch(f"/api/tasks/{t}", json={"priority": -1}).status_code == 422


def test_a_person_step_is_never_handed_out_and_the_linter_accepts_it(hive):
    # card 959f14a9: a step only a person can take is kind "you": next skips it, the linter asks no Accept line, the schema lists it
    from total_recall import task_schema
    person = hive.post("/api/tasks", json={"title": "YOU: review PR 1307", "project": "p", "priority": 1, "metadata": {"kind": "you"}}).json()["id"]
    hive.post("/api/tasks", json={"title": "old name", "project": "p", "priority": 1, "metadata": {"kind": "person"}})
    work = hive.post("/api/tasks", json={"title": "work", "project": "p", "priority": 2, "description": ACCEPT}).json()["id"]
    assert hive.post("/api/tasks/next?project=p&agent=bot").json()["task"]["id"] == work
    assert hive.post("/api/tasks/next?project=p&agent=bot2").json()["task"] is None
    assert task_schema.lint({"title": "YOU: review", "status": "todo", "priority": 1, "description": "",
                             "metadata": {"project": "p", "sprint": "S1", "badge": "no-regret", "kind": "you"}}) == []
    assert "you" in hive.get("/api/schema").json()["kinds"]
    assert hive.get(f"/api/tasks/{person}").json()["status"] == "todo"
