"""Boards a person creates (boards.py): a board that exists before its first card, with a title, a line about it and who made it.
Who may create and change one, who sees it, archiving instead of deleting, on the board's own server and on the Hive."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from total_recall import boards, people

_spec = importlib.util.spec_from_file_location("memory_explorer_boards", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

AWAY = {"X-Forwarded-For": "100.64.0.9"}


@pytest.fixture()
def board(tmp_path, monkeypatch):
    for v in ("TR_BOARD_OWNERS", "TR_BOARD_GUEST_PROJECTS", "TR_BOARD_DESK_NAME", "TR_SERVER_MODE"):
        monkeypatch.delenv(v, raising=False)
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    c = TestClient(me.make_app(path, None), follow_redirects=False)
    assert c.post("/tasks", json={"title": "A card in alpha", "project": "alpha"}).status_code == 200
    return c, path


def person(c, name, role, projects):
    r = c.post("/people", json={"name": name, "role": role, "projects": projects})
    assert r.status_code == 200, r.text
    return r.json()["person"], {**AWAY, "Authorization": f"Bearer {r.json()['link'].split('t=', 1)[1]}"}


# ── the registry ──────────────────────────────────────────────────────────────────────────────────────────────────
def test_names_titles_and_descriptions_are_checked(tmp_path):
    db = str(tmp_path / "b.db")
    assert boards.slug("  Mobile App: Q1 launch!! ") == "mobile-app-q1-launch"
    b = boards.create(db, None, "Mobile app", description="  The   phone app ")
    assert (b["name"], b["title"], b["description"], b["created_by"], b["archived"]) == ("mobile-app", "Mobile app", "The phone app", "host", False)
    for bad in ("A", "-x", "x-", "Upper", "has space", "x" * 41, "dots.no"):
        with pytest.raises(ValueError):
            boards.create(db, None, "Title", name=bad)
    with pytest.raises(ValueError):
        boards.create(db, None, "   ")
    with pytest.raises(ValueError):
        boards.create(db, None, "Long", description="x" * 281)
    with pytest.raises(boards.Conflict):
        boards.create(db, None, "Another", name="mobile-app")


def test_a_board_with_cards_is_listed_unchanged_and_cannot_be_created_again(board):
    c, path = board
    rows = c.get("/boards").json()["boards"]
    assert [(b["name"], b["title"], b["count"], b["registered"]) for b in rows] == [("alpha", "alpha", 1, False)]
    assert c.post("/boards", json={"title": "Alpha", "name": "alpha"}).status_code == 409
    assert c.get("/tasks/projects").json()["projects"] == [{"name": "alpha", "count": 1}]      # the old list is untouched


def test_an_empty_board_is_listed_and_takes_its_first_card(board):
    c, _ = board
    r = c.post("/boards", json={"title": "Mobile app", "description": "The phone app"})
    assert r.status_code == 200 and r.json()["board"]["name"] == "mobile-app"
    rows = {b["name"]: b for b in c.get("/boards").json()["boards"]}
    assert rows["mobile-app"]["count"] == 0 and rows["mobile-app"]["description"] == "The phone app"
    assert c.post("/tasks", json={"title": "First", "project": "mobile-app"}).status_code == 200
    assert {b["name"]: b["count"] for b in c.get("/boards").json()["boards"]}["mobile-app"] == 1
    assert c.post("/boards", json={"title": ""}).status_code == 422
    assert c.post("/boards", json=["not", "an", "object"]).status_code == 422


def test_archiving_hides_a_board_and_keeps_its_cards(board):
    c, _ = board
    c.post("/boards", json={"title": "Old work"})
    c.post("/tasks", json={"title": "Kept", "project": "old-work"})
    r = c.patch("/boards/old-work", json={"archived": True, "title": "Old work (2025)"})
    assert r.status_code == 200 and r.json()["board"]["archived"] is True
    assert "old-work" not in [b["name"] for b in c.get("/boards").json()["boards"]]
    shown = {b["name"]: b for b in c.get("/boards?archived=1").json()["boards"]}
    assert shown["old-work"]["archived"] and shown["old-work"]["count"] == 1 and shown["old-work"]["title"] == "Old work (2025)"
    assert c.patch("/boards/old-work", json={"archived": False}).json()["board"]["archived"] is False
    assert c.patch("/boards/nothing-here", json={"archived": True}).status_code == 404
    assert c.delete("/boards/old-work").status_code in (403, 404, 405)          # there is no delete
    # An admin may archive a board that only exists through its cards.
    assert c.patch("/boards/alpha", json={"archived": True}).json()["board"]["count"] == 1


# ── who may create, change and see ────────────────────────────────────────────────────────────────────────────────
def test_viewers_and_guests_are_refused(board):
    c, _ = board
    for role in ("viewer", "guest"):
        _, h = person(c, role.title(), role, ["alpha"])
        r = c.post("/boards", headers=h, json={"title": f"From a {role}"})
        assert r.status_code == 403 and r.json()["error"] == people.REFUSAL
        assert c.get("/boards", headers=h).json()["can_create"] is False


def test_a_maintainer_creates_a_board_sees_it_and_changes_only_their_own(board):
    c, path = board
    mo, h = person(c, "Mo", "maintainer", ["alpha"])
    r = c.post("/boards", headers=h, json={"title": "Mo's board", "share_with": ["someone"]})
    assert r.status_code == 403 and "admin" in r.json()["error"]                # sharing at creation is an admin's
    r = c.post("/boards", headers=h, json={"title": "Mo's board"})
    assert r.status_code == 200 and r.json()["board"]["created_by"] == mo["login"]
    assert people.by_login(path, mo["login"])["projects"] == ["alpha", "mos-board"]
    mine = {b["name"]: b for b in c.get("/boards", headers=h).json()["boards"]}
    assert set(mine) == {"alpha", "mos-board"} and mine["mos-board"]["can_change"] and not mine["alpha"]["can_change"]
    assert c.post("/tasks", headers=h, json={"title": "Mine", "project": "mos-board"}).status_code == 200
    assert c.patch("/boards/mos-board", headers=h, json={"description": "Mo's things"}).status_code == 200
    c.post("/boards", json={"title": "Host board"})
    assert c.patch("/boards/alpha", headers=h, json={"archived": True}).status_code == 403
    assert c.patch("/boards/host-board", headers=h, json={"archived": True}).status_code == 404   # not one of Mo's boards


def test_an_admin_shares_a_new_board_with_named_people_or_everyone(board):
    c, path = board
    a, _ = person(c, "Ann", "viewer", ["alpha"])
    b, hb = person(c, "Bo", "maintainer", ["alpha"])
    r = c.post("/boards", json={"title": "Launch", "share_with": [a["login"]]})
    assert r.status_code == 200 and r.json()["board"]["shared_with"] == [a["login"]]
    assert "launch" in people.by_login(path, a["login"])["projects"]
    assert "launch" not in people.by_login(path, b["login"])["projects"]
    assert "launch" not in [x["name"] for x in c.get("/boards", headers=hb).json()["boards"]]
    assert c.post("/boards", json={"title": "Nope", "share_with": ["nobody@example.org"]}).status_code == 422
    c.post("/boards", json={"title": "All hands", "share_with": "*"})
    assert all("all-hands" in people.by_login(path, p["login"])["projects"] for p in (a, b))
    assert c.get("/boards").json()["can_share"] is True and c.get("/boards", headers=hb).json()["can_share"] is False


def test_the_rules_name_the_board_routes():
    assert people.needs("GET", "/boards") == "read"
    assert people.needs("POST", "/boards") == "edit" and people.needs("PATCH", "/boards/x-y") == "edit"
    assert people.needs("DELETE", "/boards/x-y") == "memory"


def test_the_board_page_has_the_new_board_dialog(board):
    c, _ = board
    html = c.get("/board").text
    assert 'id="bnew"' in html and "GET', '/boards" in html


# ── the Hive ──────────────────────────────────────────────────────────────────────────────────────────────────────
OPERATOR = "operator-token-for-the-test"


@pytest.fixture()
def hive(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient as FastClient

    from total_recall.hive_server import make_hive_app
    monkeypatch.setenv("HIVE_SECRET", OPERATOR)
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    for k in ("HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    db = str(tmp_path / "h.db")
    with FastClient(make_hive_app(db)) as h:
        op = {"Authorization": f"Bearer {OPERATOR}"}
        h.post("/api/tasks", json={"title": "A card", "project": "web-app"}, headers=op)
        _, maya = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=["web-app"])
        _, vic = people.add_person(db, name="Vic", role=people.VIEWER, projects=["web-app"])
        yield h, db, op, {"Authorization": f"Bearer {maya}"}, {"Authorization": f"Bearer {vic}"}


def test_the_hive_creates_lists_and_archives_boards_in_scope(hive):
    h, db, op, maya, vic = hive
    r = h.post("/api/boards", headers=op, json={"title": "Ops only"})
    assert r.status_code == 200 and r.json()["board"]["created_by"] == "host"
    assert {b["name"] for b in h.get("/api/boards", headers=op).json()["boards"]} == {"ops-only", "web-app"}
    assert [b["name"] for b in h.get("/api/boards", headers=maya).json()["boards"]] == ["web-app"]
    assert h.patch("/api/boards/ops-only", headers=maya, json={"archived": True}).status_code == 404
    assert h.post("/api/boards", headers=vic, json={"title": "Vic's"}).status_code == 403
    r = h.post("/api/boards", headers=maya, json={"title": "Maya's", "description": "hers"})
    assert r.status_code == 200
    assert "mayas" in people.by_token(db, maya["Authorization"][7:])["projects"]
    assert h.post("/api/tasks", headers=maya, json={"title": "First", "project": "mayas"}).status_code == 200
    assert h.patch("/api/boards/mayas", headers=maya, json={"archived": True}).json()["board"]["archived"] is True
    assert "mayas" not in [b["name"] for b in h.get("/api/boards", headers=maya).json()["boards"]]
    assert h.post("/api/boards", headers=op, json={"title": "Maya's"}).status_code == 409
    assert h.post("/api/boards", headers=op, json={"title": "Bad", "name": "Bad Name"}).status_code == 422
