"""Many teams on one server (teams.py): teams, requests between teams, safe dependencies, and the portfolio.

The story every test tells a part of: a web team (Maya, a maintainer, and her agent) and a payments team (Raj, a maintainer, and
Lee, a viewer) share one server in server mode. The web app needs an export endpoint that only the payments team can build.
"""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import people, task_actions, teams  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402

OPERATOR = "operator-token-for-the-test"
ACCEPT = "Export endpoint.\n\n**Accept.** GET /export returns the month as CSV, with a test."


@pytest.fixture()
def org(tmp_path, monkeypatch):
    monkeypatch.setenv("HIVE_SECRET", OPERATOR)
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    for k in ("HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    db = str(tmp_path / "org.db")
    with TestClient(make_hive_app(db)) as h:
        op = {"Authorization": f"Bearer {OPERATOR}"}
        for b in ("web-app", "payments-api", "payments-ledger"):
            assert h.post("/api/boards", json={"title": b, "name": b}, headers=op).status_code == 200
        _, maya = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=[], login="maya")
        _, raj = people.add_person(db, name="Raj", role=people.MAINTAINER, projects=[], login="raj")
        _, lee = people.add_person(db, name="Lee", role=people.VIEWER, projects=[], login="lee")
        web = h.post("/api/teams", json={"title": "Web", "boards": ["web-app"], "members": ["maya"], "leads": ["maya"]}, headers=op)
        pay = h.post("/api/teams", json={"title": "Payments", "boards": ["payments-api", "payments-ledger"],
                                         "members": ["raj", "lee"], "leads": ["raj"]}, headers=op)
        assert web.status_code == 200 and pay.status_code == 200, (web.text, pay.text)
        card = h.post("/api/tasks", json={"title": "Export button on the reports page", "project": "web-app",
                                          "description": "**Accept.** The button downloads the CSV."}, headers=op).json()["id"]
        secret = h.post("/api/tasks", json={"title": "Ledger rewrite (confidential)", "project": "payments-ledger",
                                            "description": "**Accept.** x"}, headers=op).json()["id"]
        yield {"h": h, "db": db, "op": op, "card": card, "secret": secret,
               "maya": {"Authorization": f"Bearer {maya}", "X-TR-Agent": "claude"},
               "raj": {"Authorization": f"Bearer {raj}", "X-TR-Agent": "claude"},
               "lee": {"Authorization": f"Bearer {lee}"}}


def test_a_team_gives_its_members_its_boards_and_nothing_else(org):
    h = org["h"]
    assert [b["name"] for b in h.get("/api/boards", headers=org["maya"]).json()["boards"]] == ["web-app"]
    assert sorted(b["name"] for b in h.get("/api/boards", headers=org["raj"]).json()["boards"]) == ["payments-api", "payments-ledger"]
    assert h.get(f"/api/tasks/{org['secret']}", headers=org["maya"]).status_code == 404
    teams_seen = {t["name"] for t in h.get("/api/teams", headers=org["maya"]).json()["teams"]}
    assert teams_seen == {"web"}                                     # she does not even learn the payments team's boards


def test_only_admins_make_teams_and_leads_manage_their_members(org):
    h, db = org["h"], org["db"]
    assert h.post("/api/teams", json={"title": "Rogue", "boards": ["payments-api"]}, headers=org["maya"]).status_code == 403
    _, sam = people.add_person(db, name="Sam", role=people.MAINTAINER, projects=[], login="sam")
    # Raj leads payments: he adds Sam, who then sees both payments boards
    r = h.patch("/api/teams/payments", json={"add_members": ["sam"]}, headers=org["raj"])
    assert r.status_code == 200, r.text
    sam_h = {"Authorization": f"Bearer {sam}"}
    assert sorted(b["name"] for b in h.get("/api/boards", headers=sam_h).json()["boards"]) == ["payments-api", "payments-ledger"]
    # a lead cannot widen the team's boards
    assert h.patch("/api/teams/payments", json={"add_boards": ["web-app"]}, headers=org["raj"]).status_code == 403
    # Maya leads web, not payments
    assert h.patch("/api/teams/payments", json={"remove_members": ["sam"]}, headers=org["maya"]).status_code == 404
    # leaving the team takes the boards away again, at once
    assert h.patch("/api/teams/payments", json={"remove_members": ["sam"]}, headers=org["raj"]).status_code == 200
    assert h.get("/api/boards", headers=sam_h).json()["boards"] == []


def test_a_board_two_teams_share_stays_while_one_of_them_still_gives_it(org):
    h, db, op = org["h"], org["db"], org["op"]
    assert h.post("/api/teams", json={"title": "Platform", "boards": ["payments-api"], "members": ["maya"]}, headers=op).status_code == 200
    assert "payments-api" in people.by_login(db, "maya")["projects"]
    h.patch("/api/teams/payments", json={"add_members": ["maya"]}, headers=op)
    h.patch("/api/teams/payments", json={"remove_members": ["maya"]}, headers=op)
    assert "payments-api" in people.by_login(db, "maya")["projects"]          # Platform still gives it
    assert "payments-ledger" not in people.by_login(db, "maya")["projects"]   # nobody else gives this one
    assert h.delete("/api/teams/platform", headers=op).status_code == 200
    assert people.by_login(db, "maya")["projects"] == ["web-app"]


def test_a_card_cannot_wait_on_a_hidden_card_or_one_that_does_not_exist(org):
    h = org["h"]
    hidden = h.patch(f"/api/tasks/{org['card']}", json={"metadata": {"blocked_by": [org["secret"]]}}, headers=org["maya"])
    assert hidden.status_code == 422 and "/ask" in hidden.json()["detail"]
    bogus = h.patch(f"/api/tasks/{org['card']}", json={"metadata": {"blocked_by": ["deadbeef-0000-0000"]}}, headers=org["maya"])
    assert bogus.status_code == 422 and "No card" in bogus.json()["detail"]
    made = h.post("/api/tasks", json={"title": "x", "project": "web-app", "metadata": {"blocked_by": [org["secret"]]}}, headers=org["maya"])
    assert made.status_code == 422


def test_a_hidden_blocker_set_by_the_operator_never_leaks_its_title(org):
    h = org["h"]
    assert h.patch(f"/api/tasks/{org['card']}", json={"metadata": {"blocked_by": [org["secret"]]}}, headers=org["op"]).status_code == 200
    card = h.get(f"/api/tasks/{org['card']}", headers=org["maya"]).json()
    assert card["blockers"] == [{"id": org["secret"], "board": "payments-ledger", "status": "todo", "visible": False, "title": None,
                                 "request": None}]
    pack = h.get(f"/api/tasks/{org['card']}/context", headers=org["maya"]).json()["text"]
    assert "confidential" not in pack and "payments-ledger that you cannot open" in pack
    assert "confidential" in h.get(f"/api/tasks/{org['card']}/context", headers=org["op"]).json()["text"]


def test_the_whole_request_from_one_team_to_another(org):
    h = org["h"]
    # 1. Maya's agent asks the payments team, from the card that needs it
    asked = h.post(f"/api/tasks/{org['card']}/ask", json={"board": "payments-api", "title": "GET /export for the reports page",
                                                          "description": ACCEPT}, headers=org["maya"])
    assert asked.status_code == 200, asked.text
    req = asked.json()["request"]
    rid = req["id"]
    assert req["metadata"]["project"] == "payments-api" and req["metadata"]["request"]["state"] == "waiting"
    assert req["metadata"]["request"]["by"] == "claude (Maya)"
    # her card waits on it; she can read the request and comment, not work it
    assert h.post("/api/tasks/next?project=web-app&agent=claude", headers=org["maya"]).json()["task"] is None
    assert h.get(f"/api/tasks/{rid}", headers=org["maya"]).status_code == 200
    assert h.post(f"/api/tasks/{rid}/comments", json={"body": "CSV, not Excel please"}, headers=org["maya"]).status_code == 200
    assert h.patch(f"/api/tasks/{rid}", json={"title": "x"}, headers=org["maya"]).status_code == 403
    assert h.post(f"/api/tasks/{rid}/claim?agent=claude", headers=org["maya"]).status_code == 403
    # 2. nobody on payments gets it as work until a person accepts it: it is a choice in their inbox
    assert h.post("/api/tasks/next?project=payments-api&agent=claude", headers=org["raj"]).json()["task"] is None
    assert h.post(f"/api/tasks/{rid}/claim?agent=claude", headers=org["raj"]).status_code in (409, 422)
    box = h.get("/api/inbox?project=payments-api", headers=org["raj"]).json()["items"]
    item = next(i for i in box if i["id"] == rid)
    assert item["kind"] == "request" and item["choice_rec"] == "accept" and {c["key"] for c in item["choices"]} >= {"accept", "decline"}
    # an agent's token cannot triage it (people do, on the board); the board (operator) can, for a person
    assert h.post(f"/api/tasks/{rid}/act", json={"action": "accept"}, headers=org["raj"]).status_code == 403
    assert h.post(f"/api/tasks/{rid}/act", json={"action": "accept", "by": "Raj"}, headers=org["op"]).status_code == 200
    # 3. it is work now: Raj's agent takes it and finishes it with a hand-in note
    got = h.post("/api/tasks/next?project=payments-api&agent=claude", headers=org["raj"]).json()["task"]
    assert got["id"] == rid
    assert h.post(f"/api/tasks/{rid}/handoff", json={"summary": "GET /export?month=YYYY-MM returns CSV; see api/export.py"},
                  headers=org["raj"]).status_code == 200
    assert h.patch(f"/api/tasks/{rid}", json={"status": "done"}, headers={**org["raj"], "X-TR-Anyway": "this test is about something else"}).status_code == 200
    # 4. Maya's card is workable again, and her agent reads what they handed in
    pack = h.get(f"/api/tasks/{org['card']}/context", headers=org["maya"]).json()["text"]
    assert "GET /export?month=YYYY-MM returns CSV" in pack
    got = h.post("/api/tasks/next?project=web-app&agent=claude", headers=org["maya"]).json()["task"]
    assert got["id"] == org["card"]
    notes = h.get(f"/api/tasks/{org['card']}/comments", headers=org["maya"]).json()
    bodies = " ".join(c["body"] for c in notes["results"])
    assert "accepted the request" in bodies and "delivered" in bodies


def test_a_declined_request_comes_back_as_a_question_for_the_asking_team(org):
    h, db = org["h"], org["db"]
    rid = h.post(f"/api/tasks/{org['card']}/ask", json={"board": "payments-api", "title": "Export", "description": ACCEPT},
                 headers=org["maya"]).json()["request"]["id"]
    with pytest.raises(task_actions.ActionError):
        task_actions.act(db, rid, "decline", "", "Raj")              # a decline needs a reason
    task_actions.act(db, rid, "decline", "The reports service already has /export: use that.", "Raj")
    assert h.get(f"/api/tasks/{rid}", headers=org["op"]).json()["status"] == "rejected"
    box = h.get("/api/inbox?project=web-app", headers=org["maya"]).json()["items"]
    item = next(i for i in box if i["id"] == org["card"])
    assert item["kind"] == "question" and "declined" in item["why"]


def test_a_request_needs_an_accept_line_and_a_real_other_board(org):
    h = org["h"]
    no_accept = h.post(f"/api/tasks/{org['card']}/ask", json={"board": "payments-api", "title": "x", "description": "please"}, headers=org["maya"])
    assert no_accept.status_code == 422 and "Accept" in no_accept.json()["detail"]
    nowhere = h.post(f"/api/tasks/{org['card']}/ask", json={"board": "nope", "title": "x", "description": ACCEPT}, headers=org["maya"])
    assert nowhere.status_code == 422
    same = h.post(f"/api/tasks/{org['card']}/ask", json={"board": "web-app", "title": "x", "description": ACCEPT}, headers=org["maya"])
    assert same.status_code == 422
    # Lee, a viewer, cannot ask on behalf of a board
    assert h.post(f"/api/tasks/{org['secret']}/ask", json={"board": "web-app", "title": "x", "description": ACCEPT},
                  headers=org["lee"]).status_code == 403


def test_the_portfolio_shows_each_team_its_own_and_the_operator_everything(org):
    h = org["h"]
    h.post(f"/api/tasks/{org['card']}/ask", json={"board": "payments-api", "title": "Export", "description": ACCEPT}, headers=org["maya"])
    h.post("/api/tasks", json={"title": "DECIDE: CSV or JSON", "project": "payments-api",
                               "metadata": {"kind": "decide", "options": [{"key": "csv", "label": "CSV"}, {"key": "json", "label": "JSON"}],
                                            "recommended": "csv"}}, headers=org["op"])
    full = h.get("/api/portfolio", headers=org["op"]).json()
    byb = {b["name"]: b for b in full["boards"]}
    assert byb["payments-api"]["requests_waiting"] == 1 and byb["payments-api"]["decisions"] == 1
    assert byb["web-app"]["requests_out"] == 1 and byb["web-app"]["waits_on_other_boards"] == 1
    assert full["dependencies"] == [{"from": "web-app", "to": "payments-api", "open": 1}]
    assert {t["name"]: t["members"] for t in full["teams"]} == {"payments": 2, "web": 1}
    mine = h.get("/api/portfolio", headers=org["maya"]).json()
    assert [b["name"] for b in mine["boards"]] == ["web-app"] and [t["name"] for t in mine["teams"]] == ["web"]
    assert mine["dependencies"] == []                                  # the other end is not one of her boards


def test_a_board_can_refuse_requests(org):
    from total_recall import board_settings, boards
    entry = boards.get(org["db"], "payments-ledger")
    board_settings.put(org["db"], boards.key("payments-ledger"), {**entry, "requests": "closed"})
    r = org["h"].post(f"/api/tasks/{org['card']}/ask", json={"board": "payments-ledger", "title": "x", "description": ACCEPT},
                      headers=org["maya"])
    assert r.status_code == 422 and "does not take requests" in r.json()["detail"]


def test_teams_module_refuses_unknown_people_and_boards(org):
    with pytest.raises(ValueError):
        teams.create_team(org["db"], None, "Ghosts", members=["nobody"])
    with pytest.raises(ValueError):
        teams.create_team(org["db"], None, "Nowhere", boards_=["no-such-board"])
    with pytest.raises(teams.Conflict):
        teams.create_team(org["db"], None, "Web")


def test_a_request_nobody_accepted_is_not_worked_closed_or_edited_into_accepted(org):
    """Found by scripts/team-rehearsal: a maintainer's token closed a waiting request with status done, skipping triage, and the
    asking card was told it was delivered."""
    h = org["h"]
    rid = h.post(f"/api/tasks/{org['card']}/ask", json={"board": "payments-api", "title": "Export", "description": ACCEPT},
                 headers=org["maya"]).json()["request"]["id"]
    for status in ("in-progress", "needs-review", "done"):
        r = h.patch(f"/api/tasks/{rid}", json={"status": status}, headers=org["raj"])
        assert r.status_code == 409 and "accepts it" in r.json()["detail"], status
    r = h.patch(f"/api/tasks/{rid}", json={"metadata": {"request": {"state": "accepted"}}}, headers=org["raj"])
    assert r.status_code == 409
    assert h.post(f"/api/tasks/{rid}/act", json={"action": "done", "by": "Raj"}, headers=org["op"]).status_code in (409, 422)
    assert h.patch(f"/api/tasks/{rid}", json={"priority": 3}, headers=org["raj"]).status_code == 200     # ranking it is fine
    notes = h.get(f"/api/tasks/{org['card']}/comments", headers=org["maya"]).json()["results"]
    assert not any("delivered" in n["body"] for n in notes)


def test_the_portfolio_lists_the_requests_each_side_can_read(org):
    h = org["h"]
    r = h.post(f"/api/tasks/{org['card']}/ask", json={"board": "payments-api", "title": "Export endpoint", "description": ACCEPT},
               headers=org["maya"])
    assert r.status_code == 200, r.text
    rid = r.json()["request"]["id"]
    maya = h.get("/api/portfolio", headers=org["maya"]).json()["requests"]
    assert [(x["id"], x["state"], x["outgoing"], x["incoming"]) for x in maya] == [(rid, "waiting", True, False)]
    assert maya[0]["from_card"] == org["card"] and maya[0]["to_board"] == "payments-api"
    raj = h.get("/api/portfolio", headers=org["raj"]).json()["requests"]
    assert [(x["id"], x["incoming"], x["from_card"]) for x in raj] == [(rid, True, None)]   # he does not learn the asking card's id
    # a declined request shows its reason to the asking side
    assert h.post(f"/api/tasks/{rid}/act", json={"action": "decline", "text": "Not this quarter"}, headers=org["op"]).status_code == 200
    maya = h.get("/api/portfolio", headers=org["maya"]).json()["requests"]
    assert maya[0]["state"] == "declined" and maya[0]["reason"] == "Not this quarter"
