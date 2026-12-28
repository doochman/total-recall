"""Pull requests on cards (total_recall.task_prs, tools/pr_sync.py): links, states, the merge queue, and the sync's events."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from total_recall import task_prs

_spec = importlib.util.spec_from_file_location("pr_sync", Path(__file__).resolve().parent.parent / "tools" / "pr_sync.py")
pr_sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr_sync)  # type: ignore[union-attr]

ACCEPT = "**Accept.** the thing is true."


@pytest.fixture()
def hive(tmp_path):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    with TestClient(make_hive_app(str(tmp_path / "hive.db"))) as client:
        yield client


def card(hive, title, **meta):
    return hive.post("/api/tasks", json={"title": title, "project": "p", "description": ACCEPT, "metadata": meta}).json()["id"]


class TestLinks:
    def test_urls_short_forms_and_dicts_become_one_link_each(self):
        got = task_prs.clean(["https://github.com/o/r/pull/12", "o/r#12 o/r#13", {"repo": "o/r", "number": "14"}, "not a link"])
        assert [(p["repo"], p["number"]) for p in got] == [("o/r", 12), ("o/r", 13), ("o/r", 14)]
        assert got[0]["url"] == "https://github.com/o/r/pull/12"

    def test_a_string_written_by_a_person_is_stored_as_a_list(self, hive):
        t = card(hive, "a card", prs="https://github.com/o/r/pull/7")
        assert hive.get(f"/api/tasks/{t}").json()["metadata"]["prs"] == [{"repo": "o/r", "number": 7, "url": "https://github.com/o/r/pull/7"}]

    def test_the_most_urgent_open_state_speaks_for_the_card(self):
        assert task_prs.card_state([{"state": "green"}, {"state": "red"}, {"state": "merged"}]) == "red"
        assert task_prs.card_state([{"state": "merged"}, {"state": "closed"}]) == "merged"
        assert task_prs.card_state([]) is None


class TestQueue:
    def test_a_stack_is_merged_bottom_up_and_says_so(self, hive):
        top = card(hive, "top of the stack", prs=[{"repo": "o/r", "number": 5, "state": "green", "base": "feat/a", "head": "feat/b"}])
        bottom = card(hive, "bottom", prs=[{"repo": "o/r", "number": 9, "state": "review", "base": "main", "head": "feat/a"}])
        card(hive, "merged already", prs=[{"repo": "o/r", "number": 3, "state": "merged"}])
        q = hive.get("/api/prs").json()["queue"]
        assert [(p["number"], p["card"]) for p in q] == [(9, bottom), (5, top)]
        assert q[1]["needs"] == "#9 first, then merge it" and q[0]["needs"] == "a review"


class TestInbox:
    def test_a_red_pull_request_asks_for_a_fix_and_a_green_one_for_a_merge(self, hive):
        red = card(hive, "red work", pr_state="red", prs=[{"repo": "o/r", "number": 1, "state": "red"}])
        green = card(hive, "green work", pr_state="green", prs=[{"repo": "o/r", "number": 2, "state": "green"}])
        card(hive, "still running", pr_state="open", prs=[{"repo": "o/r", "number": 3, "state": "open"}])
        items = {i["id"]: i for i in hive.get("/api/inbox?project=p").json()["items"]}
        assert set(items) == {red, green}
        assert (items[red]["kind"], items[red]["why"]) == ("red", "o/r#1 checks failed")
        assert (items[green]["kind"], items[green]["why"]) == ("merge", "o/r#2 is green: merge it")


class FakeGH:
    def __init__(self):
        self.open, self.closed = {}, {}

    def open_prs(self, repo):
        return [p for (r, _), p in self.open.items() if r == repo]

    def pr(self, repo, number):
        return self.open.get((repo, number)) or self.closed[(repo, number)]


class HiveOverClient:
    def __init__(self, client):
        self.c = client

    def call(self, method, path, body=None):
        r = self.c.request(method, path, json=body)
        assert r.status_code < 400, r.text
        return r.json()

    def cards(self):
        return self.call("GET", "/api/tasks?limit=10000")["results"]


def gh_pr(number, head, **kw):
    return {"number": number, "title": "a change", "url": f"https://github.com/o/r/pull/{number}", "state": "OPEN", "isDraft": False,
            "mergeable": "MERGEABLE", "reviewDecision": "", "statusCheckRollup": [{"name": "tests", "conclusion": "SUCCESS"}],
            "baseRefName": "main", "headRefName": head, "mergedAt": None, "body": "", **kw}


class TestSync:
    def test_a_card_moves_through_open_red_green_merged_with_one_event_each(self, hive):
        t = card(hive, "work on a branch")
        hive.patch(f"/api/tasks/{t}", json={"status": "needs-review"})
        gh, h = FakeGH(), HiveOverClient(hive)
        steps = [({"statusCheckRollup": [{"name": "tests", "status": "IN_PROGRESS", "conclusion": None}]}, "open"),
                 ({"statusCheckRollup": [{"name": "tests", "conclusion": "FAILURE"}]}, "red"),
                 ({}, "green")]
        for kw, want in steps:
            gh.open[("o/r", 4)] = gh_pr(4, f"tr/{t[:8]}", **kw)
            assert len(pr_sync.sync(h, gh, ["o/r"], log=lambda *_: None)) == 1
            got = hive.get(f"/api/tasks/{t}").json()
            assert got["metadata"]["pr_state"] == want and got["metadata"]["prs"][0]["state"] == want
        assert pr_sync.sync(h, gh, ["o/r"], log=lambda *_: None) == []      # nothing changed: nothing written
        gh.closed[("o/r", 4)] = gh_pr(4, f"tr/{t[:8]}", state="MERGED", mergedAt="2026-12-13T10:00:00Z")
        del gh.open[("o/r", 4)]
        pr_sync.sync(h, gh, ["o/r"], log=lambda *_: None)
        got = hive.get(f"/api/tasks/{t}").json()
        assert got["status"] == "done" and got["metadata"]["pr_state"] == "merged"
        events = [n["body"] for n in hive.get(f"/api/tasks/{t}/comments").json()["results"] if n["author"] == "pr-sync"]
        assert len(events) == 4 and "checks failed" in events[1] and "card closed" in events[3]

    def test_a_card_named_in_the_body_is_linked_and_a_cla_failure_is_not_red(self, hive):
        t = card(hive, "named card")
        gh = FakeGH()
        gh.open[("o/r", 8)] = gh_pr(8, "feature/x", body=f"Fixes card {t[:8]}.",
                                    statusCheckRollup=[{"name": "CLA signature check", "conclusion": "FAILURE"}, {"name": "tests", "conclusion": "SUCCESS"}])
        pr_sync.sync(HiveOverClient(hive), gh, ["o/r"], log=lambda *_: None)
        assert hive.get(f"/api/tasks/{t}").json()["metadata"]["pr_state"] == "green"

    def test_every_open_pull_request_goes_to_the_queue_with_a_card_or_without(self, hive):
        cid, gh = card(hive, "Named"), FakeGH()
        gh.open = {("o/r", 1): gh_pr(1, f"tr/{cid[:8]}"), ("o/r", 2): gh_pr(2, "bot/packages")}
        pr_sync.sync(HiveOverClient(hive), gh, ["o/r"], log=lambda *_: None)
        got = hive.get("/api/prs").json()
        assert {(p["number"], (p["card"] or "")[:8]) for p in got["queue"]} == {(1, cid[:8]), (2, "")} and got["repos"] == ["o/r"] and not got["stale"]
        gh.open = {}
        pr_sync.sync(HiveOverClient(hive), gh, ["o/r"], log=lambda *_: None, dry_run=True)
        assert len(hive.get("/api/prs").json()["queue"]) == 2                    # a dry run saves nothing

    def test_a_hive_that_does_not_know_the_queue_still_gets_its_cards(self, hive):
        class Old(HiveOverClient):
            def call(self, method, path, body=None):
                if path == "/api/prs":
                    raise RuntimeError("404")
                return super().call(method, path, body)
        cid, gh = card(hive, "Named"), FakeGH()
        gh.open = {("o/r", 1): gh_pr(1, f"tr/{cid[:8]}")}
        assert len(pr_sync.sync(Old(hive), gh, ["o/r"], log=lambda *_: None)) == 1

    def test_dry_run_writes_nothing(self, hive):
        t = card(hive, "dry")
        gh = FakeGH()
        gh.open[("o/r", 2)] = gh_pr(2, f"tr/{t[:8]}")
        assert len(pr_sync.sync(HiveOverClient(hive), gh, ["o/r"], dry_run=True, log=lambda *_: None)) == 1
        assert "prs" not in hive.get(f"/api/tasks/{t}").json()["metadata"]

    def test_one_repository_out_of_reach_does_not_stop_the_rest(self, hive):
        class Broken(FakeGH):
            def open_prs(self, repo):
                if repo == "down/repo":
                    raise RuntimeError("no access")
                return super().open_prs(repo)
        t = card(hive, "still synced")
        gh = Broken()
        gh.open[("o/r", 3)] = gh_pr(3, f"tr/{t[:8]}")
        pr_sync.sync(HiveOverClient(hive), gh, ["down/repo", "o/r"], log=lambda *_: None)
        assert hive.get(f"/api/tasks/{t}").json()["metadata"]["pr_state"] == "green"


@pytest.mark.parametrize("pr,want", [
    ({"state": "OPEN", "isDraft": True}, "draft"),
    ({"state": "OPEN", "mergeable": "CONFLICTING"}, "conflict"),
    ({"state": "OPEN", "reviewDecision": "CHANGES_REQUESTED", "statusCheckRollup": [{"name": "t", "conclusion": "SUCCESS"}]}, "review"),
    ({"state": "CLOSED"}, "closed"),
    ({"state": "MERGED"}, "merged"),
])
def test_classify(pr, want):
    assert pr_sync.classify(pr) == want


def test_one_pull_request_for_several_cards_is_one_inbox_item(hive):
    pr = [{"repo": "o/r", "number": 13, "state": "green"}]
    a = card(hive, "first card", pr_state="green", prs=pr)
    b = card(hive, "second card", pr_state="green", prs=pr)
    items = hive.get("/api/inbox?project=p").json()["items"]
    assert len(items) == 1 and set(items[0]["cards"]) == {a, b} and items[0]["title"] == "o/r#13: 2 cards"


def test_a_pr_that_closes_a_cards_issue_is_linked_to_that_card(hive):
    t = card(hive, "handed to claude", issue="https://github.com/o/r/issues/12", worker="claude")
    gh = FakeGH()
    gh.open[("o/r", 30)] = gh_pr(30, "claude/issue-12-export", body="Adds the export button.\n\nFixes #12")
    pr_sync.sync(HiveOverClient(hive), gh, ["o/r"], log=lambda *_: None)
    got = hive.get(f"/api/tasks/{t}").json()["metadata"]
    assert got["prs"][0]["number"] == 30 and got["pr_state"] == "green"


class TestWaiting:
    """A card that waits for a pull request (waits_for_pr): kept from next, and let go by the sync with a note."""

    def test_a_link_in_any_form_is_stored_once_and_anything_else_is_refused(self, hive):
        t = card(hive, "after the merge", waits_for_pr="https://github.com/o/r/pull/7, O/R#7 o/r#8")
        assert hive.get(f"/api/tasks/{t}").json()["metadata"]["waits_for_pr"] == [
            {"repo": "O/R", "number": 7, "url": "https://github.com/O/R/pull/7"}, {"repo": "o/r", "number": 8, "url": "https://github.com/o/r/pull/8"}]
        evil = {"repo": "o/r", "number": 9, "url": "javascript:alert(1)"}
        got = hive.patch(f"/api/tasks/{t}", json={"metadata": {"waits_for_pr": evil}}).json()
        assert got["metadata"]["waits_for_pr"] == [{"repo": "o/r", "number": 9, "url": "https://github.com/o/r/pull/9"}]
        for bad in ("the header one", 12, ["o/r#1", {"number": 4}]):
            r = hive.patch(f"/api/tasks/{t}", json={"metadata": {"waits_for_pr": bad}})
            assert r.status_code == 422 and "owner/repo#12" in r.json()["detail"], bad
        assert "waits_for_pr" not in hive.patch(f"/api/tasks/{t}", json={"metadata": {"waits_for_pr": []}}).json()["metadata"]

    def test_next_passes_it_by_and_the_inbox_does_not_ask_about_it(self, hive):
        t = card(hive, "after the merge", waits_for_pr="o/r#7")
        hive.post(f"/api/tasks/{t}/comments", json={"author": "a", "kind": "question", "body": "Can it start?"})
        assert hive.post("/api/tasks/next?project=p&agent=a").json()["task"] is None
        assert hive.get("/api/inbox?project=p").json()["items"] == []
        assert "https://github.com/o/r/pull/7: it waits for this pull request" in hive.get(f"/api/tasks/{t}/context").json()["text"]
        hive.patch(f"/api/tasks/{t}", json={"metadata": {"waits_for_pr": None}})
        assert hive.post("/api/tasks/next?project=p&agent=a").json()["task"]["id"] == t

    def test_the_merge_lets_every_card_go_with_a_note_and_is_asked_for_once(self, hive):
        both = card(hive, "waits for two", waits_for_pr="o/r#7 o/r#8")
        one = card(hive, "waits for one", waits_for_pr="O/R#7")
        done = card(hive, "closed long ago", waits_for_pr="o/r#7")
        hive.patch(f"/api/tasks/{done}", json={"status": "done"})
        hive.post(f"/api/tasks/{one}/claim?agent=somebody", headers={"X-TR-Agent": "somebody"})       # a hold does not stop what already happened
        gh, h, asked = FakeGH(), HiveOverClient(hive), []
        gh.closed = {("o/r", 7): gh_pr(7, "x", state="MERGED", mergedAt="2026-12-13T10:00:00Z")}
        gh.open = {("o/r", 8): gh_pr(8, "y")}
        view = gh.pr
        gh.pr = lambda repo, n: asked.append(n) or view(repo.lower(), n)
        quiet = {"log": lambda *_: None}
        assert len(pr_sync.sync(h, gh, ["o/r"], dry_run=True, **quiet)) == 2 and hive.get(f"/api/tasks/{one}").json()["metadata"]["waits_for_pr"]
        asked.clear()
        assert len(pr_sync.sync(h, gh, ["o/r"], **quiet)) == 2 and asked == [7]
        assert "waits_for_pr" not in hive.get(f"/api/tasks/{one}").json()["metadata"]
        assert [p["number"] for p in hive.get(f"/api/tasks/{both}").json()["metadata"]["waits_for_pr"]] == [8]
        said = [n["body"] for n in hive.get(f"/api/tasks/{both}/comments").json()["results"] if n["author"] == "pr-sync"]
        assert len(said) == 1 and "was merged" in said[0] and "still waits for o/r#8" in said[0]
        assert hive.get(f"/api/tasks/{done}").json()["metadata"]["waits_for_pr"]
        assert pr_sync.sync(h, gh, ["o/r"], **quiet) == []
        prs = hive.get("/api/news?project=p&since=1h").json()["prs"]
        assert prs["count"] == 1 and set(prs["items"][0]["cards"]) == {both, one}

    def test_closed_without_merging_says_something_else(self, hive):
        t = card(hive, "waits", waits_for_pr="o/r#7")
        gh = FakeGH()
        gh.closed = {("o/r", 7): gh_pr(7, "x", state="CLOSED")}
        pr_sync.sync(HiveOverClient(hive), gh, [], log=lambda *_: None)
        body = hive.get(f"/api/tasks/{t}/comments").json()["results"][-1]["body"]
        assert "without merging" in body and "check that it still makes sense" in body

    def test_an_unreadable_value_on_an_old_card_is_reported_and_blocks_no_other_edit(self, hive):
        from total_recall import task_schema
        old = {"title": "t", "status": "todo", "priority": 3, "description": ACCEPT, "metadata": {"project": "p", "waits_for_pr": "the header one"}}
        assert any(p["field"] == "metadata.waits_for_pr" and p["level"] == "error" for p in task_schema.lint(old))
        assert task_prs.waits(old["metadata"]) == []
