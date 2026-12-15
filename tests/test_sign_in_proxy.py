"""A sign-in proxy names the person (people.proxy_login), trusted only from the proxy's own address; a link's cookie lives as long as
the link; the Hive binds to this computer unless told otherwise."""
from __future__ import annotations

import importlib.util
import inspect
import re
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from total_recall import hive_server, people

_spec = importlib.util.spec_from_file_location("memory_explorer_proxy", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

ENV = {"TR_SERVER_MODE": "1", "TR_TRUST_PROXY_HEADER": "X-Forwarded-Email", "TR_TRUST_PROXY_NAME_HEADER": "X-Forwarded-User",
       "TR_TRUSTED_PROXIES": "172.18.0.0/16"}


@pytest.fixture()
def db(tmp_path):
    path = str(tmp_path / "p.db")
    people.add_person(path, name="Maya", role=people.MAINTAINER, projects=["web"], login="maya@acme.com")
    return path


def test_the_proxy_names_a_person_on_the_people_page(db):
    p = people.who({"x-forwarded-email": "Maya@acme.com", "x-forwarded-for": "10.0.0.1"}, env=ENV, db_path=db, client="172.18.0.5")
    assert (p["name"], p["role"], p["projects"]) == ("Maya", "maintainer", ["web"])


def test_the_header_from_anywhere_else_is_nobody(db):
    p = people.who({"x-forwarded-email": "maya@acme.com"}, env=ENV, db_path=db, client="203.0.113.7")
    assert p["role"] == "" and p["projects"] == []
    assert people.who({"x-forwarded-email": "maya@acme.com"}, env=ENV, db_path=db, client=None)["role"] == ""


def test_someone_signed_in_but_not_on_the_board_sees_only_the_guest_boards(db):
    env = {**ENV, "TR_BOARD_GUEST_PROJECTS": "lobby"}
    p = people.who({"x-forwarded-email": "new@acme.com", "x-forwarded-user": "New Person"}, env=env, db_path=db, client="172.18.3.3")
    assert (p["role"], p["projects"], p["name"]) == ("guest", ["lobby"], "New Person")
    env = {**ENV, "TR_BOARD_OWNERS": "boss@acme.com"}
    assert people.who({"x-forwarded-email": "boss@acme.com"}, env=env, db_path=db, client="172.18.3.3")["role"] == "admin"


def test_google_iap_and_cloudflare_access_headers(db):
    iap = {**ENV, "TR_TRUST_PROXY_HEADER": "X-Goog-Authenticated-User-Email"}
    assert people.who({"x-goog-authenticated-user-email": "accounts.google.com:maya@acme.com"}, env=iap, db_path=db,
                      client="172.18.0.9")["name"] == "Maya"
    cf = {**ENV, "TR_TRUST_PROXY_HEADER": "Cf-Access-Authenticated-User-Email", "TR_TRUSTED_PROXIES": "::1/128"}
    assert people.who({"cf-access-authenticated-user-email": "maya@acme.com"}, env=cf, db_path=db, client="::1")["name"] == "Maya"


def test_off_unless_a_header_is_named(db):
    env = {k: v for k, v in ENV.items() if k != "TR_TRUST_PROXY_HEADER"}
    assert people.who({"x-forwarded-email": "maya@acme.com"}, env=env, db_path=db, client="172.18.0.5")["role"] == ""


def test_through_the_board(tmp_path, monkeypatch):
    path = str(tmp_path / "b.db")
    sqlite3.connect(path).close()
    people.add_person(path, name="Maya", role=people.MAINTAINER, projects=["web"], login="maya@acme.com")
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    inside = TestClient(me.make_app(path, None), client=("172.18.0.5", 5000))
    outside = TestClient(me.make_app(path, None), client=("203.0.113.7", 5000))
    h = {"X-Forwarded-Email": "maya@acme.com", "X-Forwarded-For": "10.1.1.1"}
    assert inside.get("/whoami", headers=h).json()["name"] == "Maya"
    r = outside.get("/whoami", headers=h)
    assert r.status_code == 403 or r.json().get("role") in ("", None), r.text


def test_a_link_cookie_lives_as_long_as_the_link(tmp_path, monkeypatch):
    path = str(tmp_path / "c.db")
    sqlite3.connect(path).close()
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    monkeypatch.setenv("TR_LINK_DAYS", "10")
    _, tok = people.add_person(path, name="Lee", role=people.GUEST, projects=["web"])
    c = TestClient(me.make_app(path, None), follow_redirects=False)
    age = int(re.search(r"Max-Age=(\d+)", c.get(f"/join?t={tok}").headers["set-cookie"]).group(1))
    assert 9 * 86400 < age <= 10 * 86400
    monkeypatch.setenv("TR_LINK_DAYS", "never")
    _, tok2 = people.add_person(path, name="Sam", role=people.GUEST, projects=["web"])
    age = int(re.search(r"Max-Age=(\d+)", c.get(f"/join?t={tok2}").headers["set-cookie"]).group(1))
    assert age == 30 * 86400


def test_the_hive_binds_to_this_computer_by_default():
    assert inspect.signature(hive_server.serve).parameters["host"].default == "127.0.0.1"
