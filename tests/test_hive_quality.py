"""What the 2026-12-09 audit of the backlog API found, pinned: bad input is refused with a sentence, never a 500 and never a silent success."""
from __future__ import annotations

import pytest


@pytest.fixture()
def hive(tmp_path):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    with TestClient(make_hive_app(str(tmp_path / "hive.db"))) as client:
        yield client


def _card(hive, title="A card", project="p", **metadata):
    return hive.post("/api/tasks", json={"title": title, "project": project, "metadata": metadata,
                                         "description": "**Accept.** the thing is true and checked."}).json()


class TestListing:
    def test_a_status_that_does_not_exist_is_refused_not_a_500(self, hive):
        r = hive.get("/api/tasks?project=p&status=bogus")
        assert r.status_code == 422 and "todo" in r.json()["detail"]

    @pytest.mark.parametrize("limit", [0, -5, 99_999_999])
    def test_a_limit_out_of_range_is_refused(self, hive, limit):
        assert hive.get(f"/api/tasks?project=p&limit={limit}").status_code == 422

    def test_a_list_cut_short_by_the_limit_says_so(self, hive):
        for n in range(3):
            _card(hive, title=f"card {n}")
        cut = hive.get("/api/tasks?project=p&limit=2").json()
        assert (cut["count"], cut["truncated"]) == (2, True)
        whole = hive.get("/api/tasks?project=p&limit=3").json()
        assert (whole["count"], whole["truncated"]) == (3, False)

    def test_a_real_status_and_limit_still_list(self, hive):
        _card(hive)
        assert hive.get("/api/tasks?project=p&status=todo&limit=10000").json()["count"] == 1


class TestWritesSayWhatTheyIgnored:
    def test_an_unknown_key_on_a_patch_is_refused(self, hive):
        t = _card(hive)
        r = hive.patch(f"/api/tasks/{t['id']}", json={"project": "other"})
        assert r.status_code == 422
        assert hive.get(f"/api/tasks/{t['id']}").json()["metadata"]["project"] == "p"

    def test_an_unknown_key_on_a_create_is_refused(self, hive):
        assert hive.post("/api/tasks", json={"title": "x", "project": "p", "sprint": "S1"}).status_code == 422
        assert hive.get("/api/tasks?project=p").json()["count"] == 0

    def test_metadata_is_merged_key_by_key_and_null_removes(self, hive):
        t = _card(hive, sprint="S1", badge="bug")
        m = hive.patch(f"/api/tasks/{t['id']}", json={"metadata": {"epic": "Z"}}).json()["metadata"]
        assert (m["sprint"], m["badge"], m["epic"]) == ("S1", "bug", "Z")
        m = hive.patch(f"/api/tasks/{t['id']}", json={"metadata": {"epic": None}}).json()["metadata"]
        assert "epic" not in m and m["sprint"] == "S1"


class TestUnknownCards:
    def test_the_timeline_and_files_of_a_card_that_does_not_exist_are_404(self, hive):
        ghost = "00000000-0000-0000-0000-000000000000"
        assert hive.get(f"/api/tasks/{ghost}/comments").status_code == 404
        assert hive.get(f"/api/tasks/{ghost}/attachments").status_code == 404

    def test_a_real_card_with_nothing_on_it_answers_empty(self, hive):
        t = _card(hive)
        assert hive.get(f"/api/tasks/{t['id']}/comments").json()["count"] == 0
        assert hive.get(f"/api/tasks/{t['id']}/attachments").json()["count"] == 0


class TestClaiming:
    def test_a_claim_without_a_project_is_refused_and_claims_nothing(self, hive):
        t = _card(hive, project="someone-elses")
        r = hive.post("/api/tasks/next?agent=a")
        assert r.status_code == 422 and "project" in r.json()["detail"]
        assert hive.get(f"/api/tasks/{t['id']}").json()["status"] == "todo"

    def test_a_work_card_whose_title_begins_with_the_word_decide_is_handed_out(self, hive):
        t = _card(hive, title="Decide, step 1: three forks on one seed")
        assert hive.post("/api/tasks/next?project=p&agent=a").json()["task"]["id"] == t["id"]

    def test_a_card_titled_DECIDE_in_capitals_is_never_handed_out(self, hive):
        _card(hive, title="DECIDE: which way")
        assert hive.post("/api/tasks/next?project=p&agent=a").json()["task"] is None

    def test_a_claim_with_a_project_still_works(self, hive):
        t = _card(hive)
        assert hive.post("/api/tasks/next?project=p&agent=a").json()["task"]["id"] == t["id"]


class TestDeciding:
    def test_a_work_card_cannot_be_closed_through_decide(self, hive):
        t = _card(hive)
        r = hive.post(f"/api/tasks/{t['id']}/decide", json={"choice": "other", "text": "just close it"})
        assert r.status_code == 422 and "not a decision" in r.json()["detail"]
        assert hive.get(f"/api/tasks/{t['id']}").json()["status"] == "todo"

    def test_a_decision_without_options_still_takes_something_else(self, hive, tmp_path):
        # The Hive no longer takes such a card (task_decisions.person_card_problem); one written before that still answers.
        import json
        import sqlite3
        t = _card(hive, title="which way")
        with sqlite3.connect(tmp_path / "hive.db") as db:
            db.execute("UPDATE tasks SET title = 'DECIDE: which way', metadata_json = ? WHERE id = ?",
                       (json.dumps({"project": "p", "kind": "decide"}), t["id"]))
        r = hive.post(f"/api/tasks/{t['id']}/decide", json={"choice": "other", "text": "the third way"})
        assert r.status_code == 200 and r.json()["task"]["status"] == "done"

    def test_a_decision_with_options_takes_one_of_them(self, hive):
        t = _card(hive, title="DECIDE: a or b", kind="decide", recommended="a",
                  options=[{"key": "a", "label": "A", "detail": ""}, {"key": "b", "label": "B", "detail": ""}])
        d = hive.post(f"/api/tasks/{t['id']}/decide", json={"choice": "b"}).json()["decision"]
        assert d["label"] == "B" and d["followed_recommendation"] is False


class TestLoopReport:
    def test_done_then_reopened_is_not_reported_done_and_a_later_release_is_reported(self, hive):
        t = _card(hive)
        hive.post("/api/timers/loop?minutes=5")
        hive.patch(f"/api/tasks/{t['id']}", json={"status": "done"})
        hive.patch(f"/api/tasks/{t['id']}", json={"status": "todo"})
        assert hive.post("/api/tasks/next?project=p&agent=a").json()["task"]["id"] == t["id"]
        hive.post(f"/api/tasks/{t['id']}/release?agent=a&reason=not+mine")
        rep = hive.get("/api/timers/loop/report").json()
        assert rep["done"] == []
        assert [r["id"] for r in rep["released"]] == [t["id"]]

    def test_given_back_then_done_is_reported_done_once(self, hive):
        t = _card(hive)
        hive.post("/api/timers/loop?minutes=5")
        hive.post("/api/tasks/next?project=p&agent=a")
        hive.post(f"/api/tasks/{t['id']}/release?agent=a&reason=later")
        hive.post("/api/tasks/next?project=p&agent=a")
        hive.patch(f"/api/tasks/{t['id']}", json={"status": "done"})
        rep = hive.get("/api/timers/loop/report").json()
        assert [r["id"] for r in rep["done"]] == [t["id"]] and rep["released"] == []


def test_strict_mode_refuses_a_card_the_linter_fails_and_lets_a_good_one_in(tmp_path, monkeypatch):
    """HIVE_STRICT_CARDS=1: create and edit are linted first; errors refuse with 422, warnings pass; off by default (card 0e719015)."""
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app
    for k in ("HIVE_SECRET", "HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN", "TR_SERVER_MODE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("HIVE_STRICT_CARDS", raising=False)
    with TestClient(make_hive_app(str(tmp_path / "s.db"))) as h:
        assert h.post("/api/tasks", json={"title": "", "project": "web"}).status_code in (200, 422)   # off: as before
        monkeypatch.setenv("HIVE_STRICT_CARDS", "1")
        r = h.post("/api/tasks", json={"title": "", "project": "web"})
        assert r.status_code == 422 and any(e["field"] == "title" for e in r.json()["detail"]["errors"])
        good = h.post("/api/tasks", json={"title": "Export as CSV", "project": "web", "description": "**Do.** Add the button.\n\n**Accept.** A CSV downloads."})
        assert good.status_code == 200
        bad_edit = h.patch(f"/api/tasks/{good.json()['id']}", json={"title": ""})
        assert bad_edit.status_code == 422
        assert h.get(f"/api/tasks/{good.json()['id']}").json()["title"] == "Export as CSV"      # nothing was written
        assert h.patch(f"/api/tasks/{good.json()['id']}", json={"priority": 5}).status_code == 200
