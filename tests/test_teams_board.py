"""Many teams, from the board's side (tools/memory_explorer.py): ask another team from a card, read and comment on the request
from the asking board, triage it on the receiving board, the directory of boards to ask, a board that closes requests, and the
portfolio page. The Hive's side is in test_teams.py."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from total_recall import teams

_spec = importlib.util.spec_from_file_location("memory_explorer_teams", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

AWAY = {"X-Forwarded-For": "100.64.0.9"}


def _add(c, name, role, projects, login):
    r = c.post("/people", json={"name": name, "role": role, "projects": projects, "login": login})
    assert r.status_code == 200, r.text
    return {**AWAY, "Authorization": f"Bearer {r.json()['link'].split('t=', 1)[1]}"}


@pytest.fixture()
def org(tmp_path, monkeypatch):
    for v in ("TR_BOARD_OWNERS", "TR_BOARD_GUEST_PROJECTS", "TR_BOARD_DESK_NAME", "TR_SERVER_MODE"):
        monkeypatch.delenv(v, raising=False)
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    c = TestClient(me.make_app(path, None), follow_redirects=False)
    for title in ("Web app", "Payments API", "Payments ledger"):
        assert c.post("/boards", json={"title": title}).status_code == 200
    h = {"maya": _add(c, "Maya", "maintainer", [], "maya@x.com"), "raj": _add(c, "Raj", "maintainer", [], "raj@x.com"),
         "vic": _add(c, "Vic", "viewer", [], "vic@x.com")}
    teams.create_team(path, None, "Web", boards_=["web-app"], members=["maya@x.com", "vic@x.com"], leads=["maya@x.com"])
    teams.create_team(path, None, "Payments", boards_=["payments-api", "payments-ledger"], members=["raj@x.com"], leads=["raj@x.com"])
    card = c.post("/tasks", headers=h["maya"], json={"title": "Show refund status at checkout", "project": "web-app"}).json()["task_id"]
    return {"c": c, "db": path, "h": h, "card": card}


def _ask(org, who="maya", **over):
    body = {"board": "payments-api", "title": "Expose refund status", "accept": "GET /refunds/{id} returns its status",
            "description": "Checkout shows it."} | over
    return org["c"].post(f"/tasks/{org['card']}/ask", headers=org["h"][who], json=body)


def test_the_whole_request_on_the_board(org):
    c, h = org["c"], org["h"]
    r = _ask(org)
    assert r.status_code == 200, r.text
    rid = r.json()["request"]["id"]
    assert "**Accept.** GET /refunds/{id}" in r.json()["request"]["description"]

    # The asking board: the request is not on its board, but it is there to read, and the card waits on it.
    mine = c.get("/tasks", headers=h["maya"]).json()
    assert rid not in {t["id"] for t in mine["tasks"]} and rid in {t["id"] for t in mine["shared"]}
    waiting = next(t for t in mine["tasks"] if t["id"] == org["card"])
    assert rid in waiting["metadata"]["blocked_by"]
    assert c.post(f"/tasks/{rid}/comments", headers=h["maya"], json={"body": "By Friday, please", "kind": "question"}).status_code == 200
    assert c.get(f"/tasks/{rid}/comments", headers=h["maya"]).status_code == 200
    for method, path, body in (("PATCH", f"/tasks/{rid}", {"title": "mine now"}), ("POST", f"/tasks/{rid}/act", {"action": "accept"}),
                               ("POST", f"/tasks/{rid}/ask", {"board": "web-app", "title": "x", "accept": "y"})):
        assert c.request(method, path, headers=h["maya"], json=body).status_code in (403, 404), (method, path)
    assert rid in {t["id"] for t in c.get("/tasks", headers=h["vic"]).json()["shared"]}          # the whole team reads it
    assert c.post(f"/tasks/{rid}/comments", headers=h["vic"], json={"body": "x"}).status_code == 403  # a viewer does not comment

    # The receiving board: on its board and in its inbox as a request to triage.
    theirs = c.get("/tasks", headers=h["raj"]).json()
    assert rid in {t["id"] for t in theirs["tasks"]} and org["card"] not in {t["id"] for t in theirs["tasks"] + theirs["shared"]}
    items = [i for i in c.get("/inbox", headers=h["raj"]).json()["items"] if i["id"] == rid]
    assert items and items[0]["kind"] == "request" and {"accept", "decline"} <= {ch["key"] for ch in items[0]["choices"]}
    assert c.post(f"/tasks/{rid}/act", headers=h["raj"], json={"action": "accept"}).status_code == 200
    req = next(t for t in c.get("/tasks", headers=h["raj"]).json()["tasks"] if t["id"] == rid)["metadata"]["request"]
    assert req["state"] == "accepted" and req["triaged_by"] == "Raj"


def test_a_decline_on_the_board_needs_a_reason_and_comes_back(org):
    c, h = org["c"], org["h"]
    rid = _ask(org).json()["request"]["id"]
    assert c.post(f"/tasks/{rid}/act", headers=h["raj"], json={"action": "decline"}).status_code == 422
    assert c.post(f"/tasks/{rid}/act", headers=h["raj"], json={"action": "decline", "text": "The ledger team owns refunds"}).status_code == 200
    notes = c.get(f"/tasks/{org['card']}/comments", headers=h["maya"]).json()["results"]
    assert any("declined the request" in n["body"] and "ledger team owns refunds" in n["body"] for n in notes)


def test_the_directory_of_boards_to_ask_and_a_closed_board(org):
    c, h = org["c"], org["h"]
    names = [b["name"] for b in c.get("/request-boards?exclude=web-app", headers=h["maya"]).json()["boards"]]
    assert names == ["payments-api", "payments-ledger"]
    assert c.patch("/boards/payments-ledger", json={"requests": "closed"}).status_code == 200
    assert "payments-ledger" not in [b["name"] for b in c.get("/request-boards", headers=h["maya"]).json()["boards"]]
    r = _ask(org, board="payments-ledger")
    assert r.status_code == 422 and "does not take requests" in r.json()["error"]
    assert c.patch("/boards/payments-ledger", json={"requests": "maybe"}).status_code in (400, 422)


def test_who_may_ask_on_the_board(org):
    assert _ask(org, who="vic").status_code == 403                 # a viewer reads; asking is work
    assert _ask(org, who="raj").status_code == 404                 # not his card's board
    assert _ask(org, accept="").status_code == 422                 # no Accept line, no request
    assert _ask(org, board="web-app").status_code == 422           # not its own board


def test_the_portfolio_page_and_its_numbers_are_scoped(org):
    c, h = org["c"], org["h"]
    _ask(org)
    page = c.get("/portfolio", headers=h["maya"])
    assert page.status_code == 200 and "portfolio.json" in page.text
    mine = c.get("/portfolio.json", headers=h["maya"]).json()
    assert {b["name"] for b in mine["boards"]} == {"web-app"} and [t["name"] for t in mine["teams"]] == ["web"]
    everyone = c.get("/portfolio.json").json()
    assert {"from": "web-app", "to": "payments-api", "open": 1} in everyone["dependencies"]
    api = next(b for b in everyone["boards"] if b["name"] == "payments-api")
    assert api["requests_waiting"] == 1 and api["requests_in"] == 1
    assert [t["name"] for t in c.get("/teams", headers=h["raj"]).json()["teams"]] == ["payments"]


def test_settings_teams_on_the_board_admin_makes_lead_adds_viewer_cannot(org):
    c, h = org["c"], org["h"]
    sam = _add(c, "Sam", "maintainer", [], "sam@x.com")
    # the host (an admin) makes a team from Settings › Teams
    r = c.post("/teams", json={"title": "Data", "boards": ["payments-ledger"], "members": ["sam@x.com"], "leads": ["sam@x.com"]})
    assert r.status_code == 200, r.text
    assert "payments-ledger" in [b["name"] for b in c.get("/boards", headers=sam).json()["boards"]]
    # a maintainer cannot make one; a lead adds and removes members of their own team only
    assert c.post("/teams", headers=h["maya"], json={"title": "Rogue"}).status_code == 403
    assert c.patch("/teams/web", headers=h["maya"], json={"add_members": ["sam@x.com"]}).status_code == 200
    assert "web-app" in [b["name"] for b in c.get("/boards", headers=sam).json()["boards"]]
    assert c.patch("/teams/web", headers=h["maya"], json={"add_boards": ["payments-api"]}).status_code == 403
    assert c.patch("/teams/payments", headers=h["maya"], json={"remove_members": ["raj@x.com"]}).status_code in (403, 404)
    assert c.patch("/teams/web", headers=h["vic"], json={"remove_members": ["maya@x.com"]}).status_code == 403
    assert c.delete("/teams/data", headers=h["maya"]).status_code == 403
    assert c.delete("/teams/data").status_code == 200
    assert "payments-ledger" not in [b["name"] for b in c.get("/boards", headers=sam).json()["boards"]]


def test_settings_webhooks_on_the_board(org, monkeypatch):
    from total_recall import board_hooks
    c, h, db = org["c"], org["h"], org["db"]
    monkeypatch.setenv("TR_WEBHOOK_ALLOW_PRIVATE", "1")
    got = []
    # Maya leads the web team: she sets up its board's hook on the board; Vic (a viewer on the team) cannot even list them
    r = c.post("/boards/web-app/webhooks", headers=h["maya"], json={"url": "http://127.0.0.1:9/hook", "kinds": ["comment"]})
    assert r.status_code == 200, r.text
    hook = r.json()["webhook"]
    assert c.get("/boards/web-app/webhooks", headers=h["vic"]).status_code == 403
    assert c.post("/boards/payments-api/webhooks", headers=h["maya"], json={"url": "http://127.0.0.1:9/x"}).status_code == 404
    c.post(f"/tasks/{org['card']}/comments", headers=h["maya"], json={"body": "hello"})
    sent = board_hooks.look(db, post=lambda url, body, head: got.append((url, body, head)) or 204)
    assert sent[hook["id"]] == 1 and got[0][0] == "http://127.0.0.1:9/hook"
    from total_recall import webhooks
    assert webhooks.verify(hook["secret"], got[0][1], got[0][2]["X-TR-Signature"])
    assert c.patch(f"/boards/web-app/webhooks/{hook['id']}", headers=h["maya"], json={"paused": True}).json()["webhook"]["paused"]
    assert c.delete(f"/boards/web-app/webhooks/{hook['id']}", headers=h["maya"]).json()["ok"]
