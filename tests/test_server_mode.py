"""Server mode (TR_SERVER_MODE=1): the board and the Hive when they do not run on your own desk (docs/HOSTING.md).

On the desk, a caller with no identity is the host and the host is admin, and with no one added every caller is an admin. On a
server both would hand the board to anyone who reaches it, so in server mode a caller is someone only through a personal link or a
login the private network names, and the Hive will not start without a token."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from total_recall import people

SERVER = {"TR_SERVER_MODE": "1", "TR_TRUST_TAILSCALE": "1", "TR_BOARD_OWNERS": "owner@example.com"}


def test_on_the_desk_nothing_changes():
    # no one added, no proxy: the host, an admin, as before
    assert people.who({}, env={})["role"] == people.ADMIN
    assert people.who({"tailscale-user-login": "a@b.c", "x-forwarded-for": "1"}, env={})["role"] == people.ADMIN


def test_in_server_mode_a_caller_with_no_identity_is_nobody(tmp_path):
    db = str(tmp_path / "t.db")
    sqlite3.connect(db).close()
    for headers in ({}, {"x-forwarded-for": "203.0.113.9"}):
        p = people.who(headers, env=SERVER, db_path=db)
        assert p["role"] == "" and p["projects"] == []
        assert not people.may(p, "GET", "/tasks") and not people.may(p, "PUT", "/settings/links/x")


def test_sharing_off_no_longer_means_everyone_is_admin_in_server_mode(tmp_path):
    db = str(tmp_path / "t.db")
    sqlite3.connect(db).close()
    env = {"TR_SERVER_MODE": "1"}                     # no owners, no people: on the desk this was "every caller is an admin"
    assert people.who({"x-forwarded-for": "1"}, env=env, db_path=db)["role"] == ""


def test_the_owner_named_by_the_private_network_is_admin_and_a_stranger_is_not(tmp_path):
    db = str(tmp_path / "t.db")
    sqlite3.connect(db).close()
    owner = people.who({"tailscale-user-login": "Owner@Example.com", "x-forwarded-for": "100.64.0.1"}, env=SERVER, db_path=db)
    assert owner["role"] == people.ADMIN
    stranger = people.who({"tailscale-user-login": "stranger@example.com", "x-forwarded-for": "100.64.0.2"}, env=SERVER, db_path=db)
    assert stranger["role"] == people.GUEST and stranger["projects"] == []


def test_tailscale_headers_count_only_when_trusted(tmp_path):
    db = str(tmp_path / "t.db")
    sqlite3.connect(db).close()
    env = {"TR_SERVER_MODE": "1", "TR_BOARD_OWNERS": "owner@example.com"}   # TR_TRUST_TAILSCALE not set: a server default of off
    spoof = people.who({"tailscale-user-login": "owner@example.com", "x-forwarded-for": "1"}, env=env, db_path=db)
    assert spoof["role"] == ""


def test_a_personal_link_works_in_server_mode(tmp_path):
    db = str(tmp_path / "t.db")
    sqlite3.connect(db).close()
    _, token = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=["web-app"])
    p = people.who({}, env=SERVER, db_path=db, token=token)
    assert p["role"] == people.MAINTAINER and p["projects"] == ["web-app"]


def test_the_board_answers_health_but_nothing_else_to_nobody(tmp_path, monkeypatch):
    for k, v in SERVER.items():
        monkeypatch.setenv(k, v)
    spec = importlib.util.spec_from_file_location("memory_explorer_server", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
    me = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(me)  # type: ignore[union-attr]
    db = str(tmp_path / "t.db")
    sqlite3.connect(db).close()
    c = TestClient(me.make_app(db, None), follow_redirects=False)
    assert c.get("/health").status_code == 200
    assert c.get("/tasks").status_code == 403
    assert c.get("/tasks", headers={"Tailscale-User-Login": "owner@example.com", "X-Forwarded-For": "100.64.0.1"}).status_code == 200


def test_the_hive_will_not_start_without_a_token_in_server_mode(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from total_recall import hive_server
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    for k in ("HIVE_SECRET", "HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError, match="refuses to start"):
        hive_server.make_hive_app(str(tmp_path / "h.db"))   # refused before any store or thread is started


def test_connect_your_agent_shows_a_person_their_own_command_and_no_one_else(tmp_path, monkeypatch):
    for k, v in {**SERVER, "TR_HIVE_PUBLIC_URL": "https://board.example.ts.net:8443"}.items():
        monkeypatch.setenv(k, v)
    spec = importlib.util.spec_from_file_location("memory_explorer_agent", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
    me = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(me)  # type: ignore[union-attr]
    db = str(tmp_path / "t.db")
    sqlite3.connect(db).close()
    _, token = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=["web-app"])
    c = TestClient(me.make_app(db, None), follow_redirects=False)
    mine = c.get("/whoami/agent", cookies={"tr_person": token}).json()
    assert mine["token"] == token and "HIVE_TOKEN=" + token in mine["mcp"] and mine["can_claim"] is True
    assert c.get("/whoami/agent").status_code == 403                       # nobody, in server mode
    owner = c.get("/whoami/agent", headers={"Tailscale-User-Login": "owner@example.com", "X-Forwarded-For": "100.64.0.1"}).json()
    assert owner["has_token"] is False and "token" not in owner               # signed in by the tailnet: no personal token to show
