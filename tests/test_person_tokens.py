"""A person's own token on the Hive (hive_scope.py): a teammate's Claude Code works their boards, as that person, and no others."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import people  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402

OPERATOR = "operator-token-for-the-test"


@pytest.fixture()
def team(tmp_path, monkeypatch):
    monkeypatch.setenv("HIVE_SECRET", OPERATOR)
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    for k in ("HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    db = str(tmp_path / "team.db")
    with TestClient(make_hive_app(db)) as h:
        op = {"Authorization": f"Bearer {OPERATOR}"}
        cards = {p: h.post("/api/tasks", json={"title": f"A card on {p}", "project": p, "metadata": {"accept": "it is done"}}, headers=op).json()["id"]
                 for p in ("web-app", "api")}
        _, maya = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=["web-app"])
        _, vic = people.add_person(db, name="Vic", role=people.VIEWER, projects=["api"])
        yield h, db, cards, {"Authorization": f"Bearer {maya}"}, {"Authorization": f"Bearer {vic}"}, op


def test_a_maintainer_sees_their_board_and_nothing_else(team):
    h, _, cards, maya, _, _ = team
    mine = h.get("/api/tasks", headers=maya)                     # one board: it is filled in
    assert mine.status_code == 200 and [t["metadata"]["project"] for t in mine.json()["results"]] == ["web-app"]
    assert h.get(f"/api/tasks/{cards['web-app'][:8]}", headers=maya).status_code == 200
    assert h.get(f"/api/tasks/{cards['api']}", headers=maya).status_code == 404
    assert h.get("/api/tasks?project=api", headers=maya).status_code == 404
    assert h.get("/api/inbox?project=api", headers=maya).status_code == 404
    assert h.get(f"/api/tasks/{cards['api']}/context", headers=maya).status_code == 404


def test_their_agent_claims_and_works_as_them(team):
    h, _, cards, maya, _, op = team
    got = h.post("/api/tasks/next?project=web-app&agent=claude", headers=maya)
    assert got.status_code == 200 and got.json()["task"]["id"] == cards["web-app"]
    held = h.get(f"/api/tasks/{cards['web-app']}", headers=op).json()["metadata"]
    assert "claude (Maya)" in str(held)                           # the lease names the person behind the agent
    assert h.post(f"/api/tasks/{cards['web-app']}/heartbeat?agent=claude", headers=maya).status_code == 200
    c = h.post(f"/api/tasks/{cards['web-app']}/comments", json={"body": "evidence: tests pass", "author": "claude", "kind": "evidence"}, headers=maya)
    assert c.status_code == 200 and c.json()["author"] == "claude (Maya)"
    assert h.post(f"/api/tasks/{cards['web-app']}/release?agent=claude&reason=a%20question", headers=maya).status_code == 200


def test_cards_they_create_or_move_stay_on_their_boards(team):
    h, _, cards, maya, _, _ = team
    made = h.post("/api/tasks", json={"title": "Export as CSV", "metadata": {"accept": "a test passes"}}, headers=maya)
    assert made.status_code == 200 and made.json()["metadata"]["project"] == "web-app"
    assert h.post("/api/tasks", json={"title": "x", "project": "api"}, headers=maya).status_code == 403
    assert h.patch(f"/api/tasks/{cards['web-app']}", json={"metadata": {"project": "api"}}, headers=maya).status_code == 403


def test_roles_hold_on_the_api(team):
    h, _, cards, maya, vic, _ = team
    assert h.delete(f"/api/tasks/{cards['web-app']}", headers=maya).status_code == 403          # deleting is for admins
    assert h.get("/api/tasks?project=api", headers=vic).status_code == 200                       # a viewer reads
    assert h.post("/api/tasks/next?project=api&agent=bot", headers=vic).status_code == 403       # and claims nothing
    assert h.post(f"/api/tasks/{cards['api']}/comments", json={"body": "hi"}, headers=vic).status_code == 403


def test_the_memory_library_and_all_boards_stay_with_the_operator(team):
    h, _, _, maya, _, op = team
    for path in ("/api/search?q=x", "/api/stats", "/api/nightshift"):
        assert h.get(path, headers=maya).status_code == 403, path
    assert h.get("/api/events", headers=maya).status_code == 403                                 # the whole ledger
    assert h.get("/api/links", headers=op).status_code == 200                                    # the operator's token is unchanged
    assert len(h.get("/api/tasks", headers=op).json()["results"]) == 2


def test_a_removed_person_s_agent_stops(team):
    h, db, _, maya, _, _ = team
    login = people.list_people(db)[0]["login"]
    people.remove_person(db, login)
    assert h.get("/api/tasks", headers=maya).status_code in (401, 403)


def test_links_are_their_boards_only(team):
    h, db, _, maya, _, op = team
    from total_recall import board_settings
    for p in ("web-app", "api"):
        board_settings.put(db, board_settings.links_key(p), [{"kind": "repo", "label": p, "url": f"https://example.org/{p}"}])
    assert set(h.get("/api/links", headers=maya).json()["boards"]) == {"web-app"}
    assert set(h.get("/api/links", headers=op).json()["boards"]) == {"web-app", "api"}


def test_a_claim_over_someone_else_s_live_lease_is_refused(team):
    h, db, cards, maya, _, op = team
    _, alice = people.add_person(db, name="Alice", role=people.MAINTAINER, projects=["web-app"])
    assert h.post("/api/tasks/next?project=web-app&agent=claude", headers={"Authorization": f"Bearer {alice}"}).json()["task"]["id"] == cards["web-app"]
    took = h.patch(f"/api/tasks/{cards['web-app']}", json={"status": "in-progress", "metadata": {"claimed_by": "claude"}}, headers=maya)
    assert took.status_code == 409 and "Alice" in took.json()["detail"]
    assert h.get(f"/api/tasks/{cards['web-app']}", headers=op).json()["metadata"]["claimed_by"] == "claude (Alice)"


def test_a_person_s_token_never_answers_a_decision(team):
    h, _, _, maya, _, op = team
    dec = h.post("/api/tasks", json={"title": "Decide: x", "project": "web-app", "metadata": {"kind": "decide",
                 "options": [{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], "recommended": "a"}}, headers=op).json()["id"]
    r = h.post(f"/api/tasks/{dec}/decide", json={"choice": "a", "by": "someone else"}, headers=maya)
    assert r.status_code == 403 and "people on the board" in r.json()["detail"]
    assert h.post(f"/api/tasks/{dec}/decide", json={"choice": "a", "by": "Maya"}, headers=op).status_code == 200   # a bridge, for a person


def test_no_token_closes_a_decision_by_moving_it(team):
    """An agent once closed a decision with done (PATCH status=done): the Hive refuses that for every token; /decide still works."""
    h, db, _, maya, _, op = team
    dec = h.post("/api/tasks", json={"title": "Pick a runner", "project": "web-app", "metadata": {"kind": "decide",
                 "options": [{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], "recommended": "a"}}, headers=op).json()["id"]
    for who in (maya, op):
        for status in ("done", "rejected"):
            r = h.patch(f"/api/tasks/{dec}", json={"status": status}, headers=who)
            assert r.status_code == 403 and "A decision is a person's" in r.json()["detail"]
    assert h.get(f"/api/tasks/{dec}", headers=op).json()["status"] == "todo"
    assert h.patch(f"/api/tasks/{dec}", json={"priority": 5}, headers=maya).status_code == 200     # other edits are fine
    titled = h.post("/api/tasks", json={"title": "DECIDE: a or b", "project": "web-app", "metadata": {"options": [{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], "recommended": "a"}}, headers=op).json()["id"]
    assert h.patch(f"/api/tasks/{titled}", json={"status": "done"}, headers=maya).status_code == 403
    assert h.post(f"/api/tasks/{dec}/decide", json={"choice": "a", "by": "Maya"}, headers=op).status_code == 200
    assert h.get(f"/api/tasks/{dec}", headers=op).json()["status"] == "done"


def test_claim_one_named_card(team):
    h, db, cards, maya, vic, op = team
    got = h.post(f"/api/tasks/{cards['web-app'][:8]}/claim?agent=claude", headers=maya)
    assert got.status_code == 200 and got.json()["task"]["metadata"]["claimed_by"] == "claude (Maya)"
    assert got.json()["task"]["status"] == "in-progress"
    _, alice = people.add_person(db, name="Alice", role=people.MAINTAINER, projects=["web-app"])
    taken = h.post(f"/api/tasks/{cards['web-app']}/claim?agent=claude", headers={"Authorization": f"Bearer {alice}"})
    assert taken.status_code == 409 and "Maya" in taken.json()["detail"]
    assert h.post(f"/api/tasks/{cards['web-app']}/claim?agent=claude", headers=maya).status_code == 200   # their own again
    assert h.post(f"/api/tasks/{cards['api']}/claim?agent=claude", headers=maya).status_code == 404       # not their board
    assert h.post(f"/api/tasks/{cards['api']}/claim?agent=claude", headers=vic).status_code == 403        # a viewer claims nothing
    dec = h.post("/api/tasks", json={"title": "Pick", "project": "web-app", "metadata": {"kind": "decide",
                 "options": [{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], "recommended": "a"}}, headers=op).json()["id"]
    r = h.post(f"/api/tasks/{dec}/claim?agent=claude", headers=maya)
    assert r.status_code == 422 and "person" in r.json()["detail"]


def test_the_whole_card_through_to_done_then_a_removed_person_is_refused_at_once(team):
    """Claim, evidence, done with the person's token; once the host removes them, the same token gets 401 (card 71fd219c)."""
    h, db, cards, maya, _, op = team
    assert h.post("/api/tasks/next?project=web-app&agent=claude", headers=maya).json()["task"]["id"] == cards["web-app"]
    assert h.post(f"/api/tasks/{cards['web-app']}/comments", json={"body": "tests pass", "kind": "evidence"}, headers=maya).status_code == 200
    done = h.patch(f"/api/tasks/{cards['web-app']}", json={"status": "done"}, headers=maya)
    assert done.status_code == 200 and done.json()["status"] == "done"
    login = next(p["login"] for p in people.list_people(db) if p["name"] == "Maya")
    assert people.remove_person(db, login)
    assert h.get("/api/tasks", headers=maya).status_code == 401
    assert h.get("/api/tasks?project=web-app", headers=op).status_code == 200       # the operator is untouched


def test_a_person_token_is_scoped_on_a_desk_too(tmp_path, monkeypatch):
    """Without server mode (a desk that shares its board) a person's token still reaches only their boards."""
    monkeypatch.setenv("HIVE_SECRET", OPERATOR)
    monkeypatch.delenv("TR_SERVER_MODE", raising=False)
    db = str(tmp_path / "desk.db")
    with TestClient(make_hive_app(db)) as h:
        op = {"Authorization": f"Bearer {OPERATOR}"}
        other = h.post("/api/tasks", json={"title": "Not yours", "project": "api", "metadata": {"accept": "x"}}, headers=op).json()["id"]
        _, tok = people.add_person(db, name="Sam", role=people.MAINTAINER, projects=["web-app"])
        sam = {"Authorization": f"Bearer {tok}"}
        assert h.get(f"/api/tasks/{other}", headers=sam).status_code == 404
        assert h.get("/api/tasks?project=api", headers=sam).status_code == 404
        assert h.get("/api/tasks", headers=sam).status_code == 200
