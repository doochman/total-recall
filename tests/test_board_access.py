"""Sharing a board from the board's side (boards.access / boards.set_access), its links, the roles in words, and the holes the
access review closed. The full matrix: role x own board / someone else's board x action, an archived board, removal taking effect
at once, the Hive's scoping, and that no existing ``projects`` list changes meaning."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from total_recall import boards, people

_spec = importlib.util.spec_from_file_location("memory_explorer_access", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

AWAY = {"X-Forwarded-For": "100.64.0.9"}
LINKS = [{"kind": "docs", "label": "Docs", "url": "https://example.com/docs"}]


def _add(c, name, role, projects, login):
    r = c.post("/people", json={"name": name, "role": role, "projects": projects, "login": login})
    assert r.status_code == 200, r.text
    return {**AWAY, "Authorization": f"Bearer {r.json()['link'].split('t=', 1)[1]}"}


@pytest.fixture()
def team(tmp_path, monkeypatch):
    for v in ("TR_BOARD_OWNERS", "TR_BOARD_GUEST_PROJECTS", "TR_BOARD_DESK_NAME", "TR_SERVER_MODE"):
        monkeypatch.delenv(v, raising=False)
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    c = TestClient(me.make_app(path, None), follow_redirects=False)
    ids = {}
    for project in ("alpha", "beta"):
        r = c.post("/tasks", json={"title": f"A card in {project}", "project": project})
        ids[project] = r.json()["task_id"]
    h = {
        "ada": _add(c, "Ada", "admin", None, "ada@x.com"),           # admin, every board
        "ari": _add(c, "Ari", "admin", ["alpha"], "ari@x.com"),      # admin given one board
        "max": _add(c, "Max", "maintainer", None, "max@x.com"),      # maintainer, every board
        "mo": _add(c, "Mo", "maintainer", ["alpha"], "mo@x.com"),    # maintainer, one board
        "gus": _add(c, "Gus", "guest", ["alpha"], "gus@x.com"),
        "vic": _add(c, "Vic", "viewer", ["alpha"], "vic@x.com"),
        "nia": _add(c, "Nia", "viewer", ["beta"], "nia@x.com"),
    }
    r = c.post("/boards", headers=h["mo"], json={"title": "Mo's"})
    assert r.status_code == 200 and r.json()["board"]["name"] == "mos"
    ids["mos"] = c.post("/tasks", headers=h["mo"], json={"title": "First on mos", "project": "mos"}).json()["task_id"]
    return c, path, h, ids


def _sees(c, hdr, board):
    return board in [b["name"] for b in c.get("/boards?archived=1", headers=hdr).json()["boards"]]


# ── the matrix ─────────────────────────────────────────────────────────────────────────────────────────────────────
# Who reads who sees a board: everyone who sees it. 404 for the rest (a board you do not see does not exist for you).
@pytest.mark.parametrize("who,board,status,manage", [
    ("mo", "mos", 200, True), ("ada", "mos", 200, True), ("max", "mos", 200, False), ("ari", "mos", 404, None),
    ("gus", "mos", 404, None), ("vic", "mos", 404, None),
    ("mo", "alpha", 200, False), ("ada", "alpha", 200, True), ("ari", "alpha", 200, True), ("gus", "alpha", 200, False),
    ("vic", "alpha", 200, False), ("nia", "alpha", 404, None),
])
def test_who_reads_a_boards_access(team, who, board, status, manage):
    c, _, h, _ = team
    r = c.get(f"/boards/{board}/access", headers=h[who])
    assert r.status_code == status, r.text
    if status == 200:
        j = r.json()
        assert j["can_manage"] is manage
        assert all(bool(p["login"]) == manage or p["via"] == "host" for p in j["people"])   # logins only for managers
        assert (j["candidates"] != []) is manage


# Who shares: the board's creator (maintainer or above) and admins; never a maintainer on someone else's board, a guest or a viewer.
@pytest.mark.parametrize("who,board,status", [
    ("mo", "mos", 200), ("ada", "mos", 200), ("max", "mos", 403), ("ari", "mos", 404), ("gus", "mos", 403), ("vic", "mos", 403),
    ("mo", "alpha", 403), ("ada", "alpha", 200), ("ari", "alpha", 200), ("gus", "alpha", 403), ("vic", "alpha", 403),
])
def test_who_shares_a_board(team, who, board, status):
    c, _, h, _ = team
    r = c.patch(f"/boards/{board}/access", headers=h[who], json={"add": ["nia@x.com"]})
    assert r.status_code == status, r.text
    assert _sees(c, h["nia"], board) is (status == 200)


@pytest.mark.parametrize("who,board,status", [
    ("mo", "mos", 200), ("ada", "mos", 200), ("max", "mos", 403), ("gus", "mos", 403), ("vic", "mos", 403),
    ("mo", "alpha", 403), ("ada", "alpha", 200), ("gus", "alpha", 403),
])
def test_who_sets_a_boards_links(team, who, board, status):
    c, _, h, _ = team
    assert c.put(f"/settings/links/{board}", headers=h[who], json={"links": LINKS}).status_code == status


def test_the_access_answer_says_who_and_why(team):
    c, _, h, _ = team
    j = c.get("/boards/mos/access", headers=h["mo"]).json()
    rows = {p["name"]: p for p in j["people"]}
    assert j["people"][0]["name"] == "Mo" and rows["Mo"]["is_you"] and rows["Mo"]["is_creator"]
    assert rows["Mo"]["via"] == "shared" and rows["Mo"]["removable"] is False          # a creator never removes themselves
    assert rows["Ada"]["via"] == "every_board" and rows["Ada"]["role_name"] == "Admin" and not rows["Ada"]["removable"]
    assert rows["Max"]["via"] == "every_board"
    assert rows["Owner"]["via"] == "host" and j["people"][-1]["via"] == "host"
    assert {"Gus", "Vic", "Nia", "Ari"} <= {p["name"] for p in j["candidates"]} and "Max" not in {p["name"] for p in j["candidates"]}
    assert j["only_you"] is False and j["can_invite"] is False and j["board"]["created_by"] == "mo@x.com"
    assert all(p["why"] for p in j["people"])


def test_only_you_on_a_new_board_of_your_own(team, tmp_path):
    c, path, h, _ = team
    db = str(tmp_path / "solo.db")
    people.add_person(db, "Solo", people.MAINTAINER, ["x"], login="solo@x.com")
    solo = people.by_login(db, "solo@x.com")
    boards.create(db, solo, "Mine")
    solo = people.by_login(db, "solo@x.com")
    a = boards.access(db, solo, "mine")
    assert a["only_you"] is True
    assert next(b for b in boards.list_boards(db, solo) if b["name"] == "mine")["audience"] == {"count": 1, "only_you": True}


def test_removal_takes_effect_at_once(team):
    c, _, h, ids = team
    assert c.patch("/boards/mos/access", headers=h["mo"], json={"add": ["vic@x.com"]}).status_code == 200
    assert c.get(f"/tasks/{ids['mos']}/comments", headers=h["vic"]).status_code == 200
    r = c.patch("/boards/mos/access", headers=h["mo"], json={"remove": ["vic@x.com"]})
    assert r.status_code == 200 and r.json()["changed"] == {"added": [], "removed": ["vic@x.com"]}
    assert c.get(f"/tasks/{ids['mos']}/comments", headers=h["vic"]).status_code == 404
    assert ids["mos"] not in [t["id"] for t in c.get("/tasks", headers=h["vic"]).json()["tasks"]]
    assert c.get("/boards/mos/access", headers=h["vic"]).status_code == 404


def test_every_board_people_self_and_strangers_are_refused_with_a_reason(team):
    c, _, h, _ = team
    r = c.patch("/boards/mos/access", headers=h["mo"], json={"remove": ["max@x.com"]})
    assert r.status_code == 409 and "every board" in r.json()["error"]
    assert c.patch("/boards/mos/access", headers=h["mo"], json={"remove": ["mo@x.com"]}).status_code == 409
    r = c.patch("/boards/mos/access", headers=h["mo"], json={"add": ["new@x.com"]})
    assert r.status_code == 422 and "People page" in r.json()["error"]
    assert c.patch("/boards/nope/access", headers=h["ada"], json={"add": ["vic@x.com"]}).status_code == 404


def test_put_sets_exactly_who_it_is_shared_with_and_never_drops_the_creator(team, ):
    c, path, h, _ = team
    assert c.put("/boards/mos/access", headers=h["mo"], json={"people": ["gus@x.com", "vic@x.com", "max@x.com"]}).status_code == 200
    shared = {p["login"] for p in people.list_people(path) if p["projects"] is not None and "mos" in p["projects"]}
    assert shared == {"mo@x.com", "gus@x.com", "vic@x.com"}
    assert people.by_login(path, "max@x.com")["projects"] is None              # every board stays every board
    assert c.put("/boards/mos/access", headers=h["mo"], json={"people": ["gus@x.com"]}).status_code == 200
    assert {p["login"] for p in people.list_people(path) if p["projects"] and "mos" in p["projects"]} == {"mo@x.com", "gus@x.com"}
    assert c.put("/boards/mos/access", headers=h["mo"], json={}).status_code == 422


def test_an_archived_board_keeps_its_people_and_can_still_be_shared(team):
    c, _, h, ids = team
    assert c.patch("/boards/mos", headers=h["mo"], json={"archived": True}).status_code == 200
    j = c.get("/boards/mos/access", headers=h["mo"]).json()
    assert j["board"]["archived"] is True
    assert c.patch("/boards/mos/access", headers=h["mo"], json={"add": ["gus@x.com"]}).status_code == 200
    assert c.get(f"/tasks/{ids['mos']}/comments", headers=h["gus"]).status_code == 200
    assert c.put("/settings/links/mos", headers=h["mo"], json={"links": LINKS}).status_code == 200


def test_a_demoted_creator_no_longer_manages_their_board(team):
    c, _, h, _ = team
    assert c.patch("/people/mo@x.com", json={"role": "viewer"}).status_code == 200
    assert c.patch("/boards/mos/access", headers=h["mo"], json={"add": ["gus@x.com"]}).status_code == 403
    assert c.get("/boards/mos/access", headers=h["mo"]).json()["can_manage"] is False
    assert c.put("/settings/links/mos", headers=h["mo"], json={"links": LINKS}).status_code == 403


def test_board_lists_say_who_may_manage_and_the_audience(team):
    c, _, h, _ = team
    mine = {b["name"]: b for b in c.get("/boards", headers=h["mo"]).json()["boards"]}
    assert mine["mos"]["can_manage"] is True and mine["alpha"]["can_manage"] is False
    assert mine["mos"]["audience"]["count"] == 3 and mine["mos"]["audience"]["only_you"] is False   # Mo, Ada, Max


# ── the words ──────────────────────────────────────────────────────────────────────────────────────────────────────
def test_roles_and_scopes_are_served_in_plain_words(team):
    c, _, h, _ = team
    j = c.get("/roles", headers=h["vic"]).json()
    assert [r["id"] for r in j["roles"]] == list(people.ROLES)
    assert all(r["name"] and r["can"].startswith("Can ") and r["caps"] for r in j["roles"])
    assert set(j["scopes"]) == {"all", "some"}
    assert c.get("/whoami", headers=h["vic"]).json()["scope"] == "some"
    assert c.get("/whoami", headers=h["max"]).json()["scope"] == "all"
    rows = {p["login"]: p for p in c.get("/people").json()["people"]}
    assert rows["max@x.com"]["scope"] == "all" and rows["vic@x.com"]["scope"] == "some"


# ── the holes the review closed ────────────────────────────────────────────────────────────────────────────────────
def test_h1_an_invite_must_say_which_boards(team):
    c, _, _, _ = team
    r = c.post("/people", json={"name": "Forgot", "role": "viewer"})
    assert r.status_code == 422 and "which boards" in r.json()["error"]
    r = c.post("/people", json={"name": "All", "role": "viewer", "scope": "all"})
    assert r.status_code == 200 and r.json()["person"]["projects"] is None and r.json()["person"]["scope"] == "all"
    assert c.post("/people", json={"name": "Null", "role": "viewer", "projects": None}).json()["person"]["scope"] == "all"
    assert c.patch("/people/vic@x.com", json={"scope": "all"}).json()["person"]["projects"] is None


def test_h2_every_board_and_a_list_do_not_mix(team):
    c, _, _, _ = team
    assert c.post("/people", json={"name": "Mix", "role": "viewer", "projects": ["alpha", "*"]}).status_code == 422
    assert c.patch("/people/vic@x.com", json={"projects": "alpha,*"}).status_code == 422


def test_h3_an_admin_given_some_boards_gets_the_card_check(team):
    c, _, h, ids = team
    assert c.get(f"/tasks/{ids['alpha']}/comments", headers=h["ari"]).status_code == 200
    assert c.get(f"/tasks/{ids['beta']}/comments", headers=h["ari"]).status_code == 404
    assert c.patch(f"/tasks/{ids['beta']}", headers=h["ari"], json={"title": "x"}).status_code == 404
    assert c.get(f"/tasks/{ids['beta']}/comments", headers=h["ada"]).status_code == 200


def test_h4_the_last_admin_stays_in_server_mode(tmp_path, monkeypatch):
    monkeypatch.delenv("TR_BOARD_OWNERS", raising=False)
    db = str(tmp_path / "s.db")
    people.add_person(db, "Ada", people.ADMIN, None, login="ada@x.com")
    people.add_person(db, "Mo", people.MAINTAINER, ["a"], login="mo@x.com")
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    with pytest.raises(people.LastAdmin):
        people.update_person(db, "ada@x.com", role=people.MAINTAINER)
    with pytest.raises(people.LastAdmin):
        people.remove_person(db, "ada@x.com")
    people.update_person(db, "mo@x.com", role=people.ADMIN)          # with a second admin, the first may step down
    assert people.update_person(db, "ada@x.com", role=people.VIEWER)["role"] == people.VIEWER
    monkeypatch.setenv("TR_BOARD_OWNERS", "boss@x.com")              # an owner the server names is always an admin
    assert people.remove_person(db, "mo@x.com") is True
    monkeypatch.delenv("TR_SERVER_MODE")
    monkeypatch.delenv("TR_BOARD_OWNERS")
    people.add_person(db, "Solo", people.ADMIN, None, login="solo@x.com")
    assert people.remove_person(db, "solo@x.com") is True            # on a desk the host is always admin


def test_h5_a_maintainer_cannot_take_a_name_given_to_others(team, monkeypatch):
    c, _, h, _ = team
    assert c.patch("/people/nia@x.com", json={"projects": ["beta", "launch"]}).status_code == 200
    r = c.post("/boards", headers=h["mo"], json={"title": "Launch"})
    assert r.status_code == 409 and "given to other people" in r.json()["error"]
    monkeypatch.setenv("TR_BOARD_GUEST_PROJECTS", "open-day")
    assert c.post("/boards", headers=h["mo"], json={"title": "Open day"}).status_code == 409
    assert c.post("/boards", headers=h["ada"], json={"title": "Launch"}).status_code == 200


def test_no_projects_list_changes_meaning(team):
    c, path, h, _ = team
    before = {p["login"]: p["projects"] for p in people.list_people(path)}
    c.patch("/boards/mos/access", headers=h["mo"], json={"add": ["gus@x.com"]})
    c.patch("/boards/mos/access", headers=h["mo"], json={"remove": ["gus@x.com"]})
    after = {p["login"]: p["projects"] for p in people.list_people(path)}
    assert after == before
    assert all(v is None or isinstance(v, list) for v in after.values())
    conn = sqlite3.connect(path)
    raw = dict(conn.execute("SELECT login, projects FROM board_people").fetchall())
    conn.close()
    assert raw["max@x.com"] == '["*"]' and raw["vic@x.com"] == '["alpha"]'      # the stored form is unchanged


# ── the Hive ───────────────────────────────────────────────────────────────────────────────────────────────────────
OPERATOR = "op-secret-access-tests"


@pytest.fixture()
def hive(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient as FastClient

    from total_recall.hive_server import make_hive_app
    monkeypatch.setenv("HIVE_SECRET", OPERATOR)
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    for k in ("HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN", "TR_BOARD_OWNERS", "TR_BOARD_GUEST_PROJECTS"):
        monkeypatch.delenv(k, raising=False)
    db = str(tmp_path / "h.db")
    with FastClient(make_hive_app(db)) as h:
        op = {"Authorization": f"Bearer {OPERATOR}"}
        h.post("/api/tasks", json={"title": "A card", "project": "web-app"}, headers=op)
        h.post("/api/tasks", json={"title": "Secret", "project": "ops"}, headers=op)
        people.add_person(db, name="Ada", role=people.ADMIN, projects=None, login="ada@x.com")
        _, maya = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=["web-app"], login="maya@x.com")
        _, vic = people.add_person(db, name="Vic", role=people.VIEWER, projects=["web-app"], login="vic@x.com")
        yield h, db, op, {"Authorization": f"Bearer {maya}"}, {"Authorization": f"Bearer {vic}"}


def test_the_hive_shares_a_board_within_the_persons_scope(hive):
    h, db, op, maya, vic = hive
    assert h.get("/api/roles", headers=vic).status_code == 200
    j = h.get("/api/boards/web-app/access", headers=vic).json()
    assert j["can_manage"] is False and all(p["login"] == "" for p in j["people"])
    assert all(p["via"] != "host" for p in j["people"])                          # server mode: no desk
    assert h.get("/api/boards/ops/access", headers=maya).status_code == 404
    assert h.patch("/api/boards/web-app/access", headers=maya, json={"add": ["ada@x.com"]}).status_code == 403
    assert h.post("/api/boards", headers=maya, json={"title": "Maya's"}).status_code == 200
    r = h.patch("/api/boards/mayas/access", headers=maya, json={"add": ["vic@x.com"]})
    assert r.status_code == 200 and r.json()["changed"]["added"] == ["vic@x.com"]
    assert "mayas" in [b["name"] for b in h.get("/api/boards", headers=vic).json()["boards"]]
    assert h.patch("/api/boards/mayas/access", headers=vic, json={"remove": ["vic@x.com"]}).status_code == 403
    assert h.put("/api/boards/mayas/access", headers=maya, json={"people": []}).status_code == 200
    assert "mayas" not in [b["name"] for b in h.get("/api/boards", headers=vic).json()["boards"]]
    assert h.patch("/api/boards/ops/access", headers=op, json={"add": ["vic@x.com"]}).status_code == 200   # the operator is an admin
    assert h.get("/api/tasks?project=ops", headers=vic).status_code == 200
    assert h.patch("/api/boards/ops/access", headers=op, json={"remove": ["vic@x.com"]}).status_code == 200
    assert h.get("/api/tasks?project=ops", headers=vic).status_code == 404


def test_a_board_known_only_by_its_cards_with_any_name_answers_too(team):
    c, _, h, _ = team
    assert c.post("/tasks", json={"title": "Old", "project": "Legacy.App"}).status_code == 200
    assert c.patch("/people/vic@x.com", json={"projects": ["alpha", "Legacy.App"]}).status_code == 200
    j = c.get("/boards/Legacy.App/access", headers=h["vic"])
    assert j.status_code == 200 and j.json()["can_manage"] is False
    assert c.patch("/boards/Legacy.App/access", json={"add": ["gus@x.com"]}).status_code == 200   # the host (an admin) shares it
    assert c.get("/boards/Legacy.App/access", headers=h["gus"]).status_code == 200
