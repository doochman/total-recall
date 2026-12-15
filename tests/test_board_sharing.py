"""A shared board: who a caller is (total_recall.people) and what a guest may and may not do in the Explorer."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from total_recall import people

_spec = importlib.util.spec_from_file_location("memory_explorer_sharing", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

OWNER = {"Tailscale-User-Login": "owner@example.com", "Tailscale-User-Name": "Olive Owner", "X-Forwarded-For": "100.64.0.1"}
GUEST = {"Tailscale-User-Login": "guest@example.org", "Tailscale-User-Name": "Gus Guest", "X-Forwarded-For": "100.64.0.2"}
NAMELESS = {"X-Forwarded-For": "100.64.0.3"}


@pytest.fixture()
def shared(tmp_path, monkeypatch):
    monkeypatch.setenv("TR_BOARD_OWNERS", "owner@example.com")
    monkeypatch.setenv("TR_BOARD_GUEST_PROJECTS", "open-project")
    monkeypatch.delenv("TR_BOARD_DESK_NAME", raising=False)
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    c = TestClient(me.make_app(path, None), follow_redirects=False)
    ids = {}
    for project in ("open-project", "private-project"):
        r = c.post("/tasks", json={"title": f"A card in {project}", "project": project,
                                   "metadata": {"project": project, "kind": "decide", "options": [{"key": "a", "label": "First"}, {"key": "b", "label": "Second"}]}})
        assert r.status_code == 200, r.text
        ids[project] = r.json()["task_id"]
    return c, ids


# ── who ───────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_with_sharing_off_everyone_is_an_owner_as_before():
    assert people.who({}, {})["role"] == people.OWNER
    assert people.who({"tailscale-user-login": "anyone@example.org", "x-forwarded-for": "1.2.3.4"}, {})["role"] == people.OWNER


def test_a_listed_login_owns_another_is_a_guest_and_the_desk_owns():
    env = {"TR_BOARD_OWNERS": "Owner@Example.com", "TR_BOARD_GUEST_PROJECTS": "p1, p2"}
    assert people.who({"tailscale-user-login": "owner@example.com", "x-forwarded-for": "x"}, env)["role"] == people.OWNER
    guest = people.who({"tailscale-user-login": "g@example.org", "tailscale-user-name": "G", "x-forwarded-for": "x"}, env)
    assert (guest["role"], guest["projects"], guest["name"]) == (people.GUEST, ["p1", "p2"], "G")
    assert people.who({}, env)["role"] == people.OWNER                       # loopback, no proxy: the desk
    assert people.who({"x-forwarded-for": "x"}, env)["role"] == people.GUEST  # through the proxy, not named


def test_a_typed_name_is_cleaned_and_never_makes_an_owner():
    env = {"TR_BOARD_OWNERS": "owner@example.com"}
    p = people.who({"x-forwarded-for": "x", "x-board-name": "<b>Fay</b>\n" + "x" * 80}, env)
    assert p["role"] == people.GUEST and "<" not in p["name"] and len(p["name"]) <= 40


# ── what a guest sees ─────────────────────────────────────────────────────────────────────────────────────────────

def test_a_guest_sees_only_the_shared_projects(shared):
    c, ids = shared
    titles = [t["title"] for t in c.get("/tasks", headers=GUEST).json()["tasks"]]
    assert titles == ["A card in open-project"]
    assert [p["name"] for p in c.get("/tasks/projects", headers=GUEST).json()["projects"]] == ["open-project"]
    assert c.get("/tasks?project=private-project", headers=GUEST).json()["tasks"] == []
    assert c.get(f"/tasks/{ids['private-project']}/comments", headers=GUEST).status_code == 404
    assert len(c.get("/tasks", headers=OWNER).json()["tasks"]) == 2


def test_a_guest_cannot_reach_the_memory_store_or_change_a_card(shared):
    c, ids = shared
    card = ids["open-project"]
    for method, path in (("GET", "/api/query?q=x"), ("GET", "/api/graph"), ("GET", "/logged-prompts"), ("POST", "/api/store"),
                         ("POST", "/tasks"), ("PATCH", f"/tasks/{card}"), ("DELETE", f"/tasks/{card}"), ("POST", "/tasks/reorder"),
                         ("DELETE", "/attachments/x")):
        r = c.request(method, path, headers=GUEST, json={} if method != "GET" else None)
        assert r.status_code == 403, (method, path, r.status_code)
    assert c.get("/", headers=GUEST).headers["location"] == "/board"
    assert c.get("/board", headers=GUEST).status_code == 200


# ── what a guest does ─────────────────────────────────────────────────────────────────────────────────────────────

def test_a_guest_comment_is_named_as_a_guest_whatever_author_is_sent(shared):
    c, ids = shared
    r = c.post(f"/tasks/{ids['open-project']}/comments", headers=GUEST, json={"body": "Looks right.", "author": "Olive Owner"})
    assert r.status_code == 200 and r.json()["author"] == "Gus Guest (guest)"


def test_a_guest_answer_is_a_suggestion_and_the_card_stays_undecided(shared):
    c, ids = shared
    card = ids["open-project"]
    r = c.post(f"/tasks/{card}/decide", headers=GUEST, json={"choice": "b", "text": "cheaper"})
    assert r.status_code == 200 and r.json()["suggested"] is True
    assert r.json()["comment"]["body"] == "Suggests b: Second. cheaper"
    mine = next(t for t in c.get("/tasks", headers=OWNER).json()["tasks"] if t["id"] == card)
    assert not (mine["metadata"] or {}).get("decision")
    assert c.post(f"/tasks/{ids['private-project']}/decide", headers=GUEST, json={"choice": "a"}).status_code == 404


def test_an_owner_decides_under_the_name_the_proxy_gave(shared):
    c, ids = shared
    r = c.post(f"/tasks/{ids['open-project']}/decide", headers=OWNER, json={"choice": "a"})
    assert r.status_code == 200 and r.json()["decision"]["by"] == "Olive Owner"


def test_whoami_says_who_and_what(shared):
    c, _ = shared
    me_ = c.get("/whoami", headers=GUEST).json()
    assert {k: me_[k] for k in ("name", "login", "role", "projects", "sharing")} == {"name": "Gus Guest", "login": "guest@example.org", "role": "guest",
                                                                                    "projects": ["open-project"], "sharing": True}
    assert me_["can"] == ["comment", "read", "suggest"] and me_["links"] == []
    assert c.get("/whoami", headers=NAMELESS).json()["name"] == ""
    assert c.get("/whoami").json()["role"] == "admin"


# ── the vision page ───────────────────────────────────────────────────────────────────────────────────────────────
def test_vision_page_is_served_to_owners_and_refused_to_guests(shared):
    c, _ = shared
    r = c.get("/vision", headers=OWNER)
    assert r.status_code == 200 and "<title>Total Recall vision</title>" in r.text
    assert c.get("/vision", headers=GUEST).status_code == 403


def test_a_proposal_page_is_served_to_owners_only_and_names_are_checked(shared):
    c, _ = shared
    r = c.get("/proposals/night-shift", headers=OWNER)
    assert r.status_code == 200 and "<title>Night shift proposal</title>" in r.text
    assert c.get("/proposals/night-shift", headers=GUEST).status_code == 403
    assert c.get("/proposals/..%2Fvision", headers=OWNER).status_code == 404
    assert c.get("/proposals/nope", headers=OWNER).status_code == 404
