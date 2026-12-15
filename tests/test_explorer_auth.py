"""The Explorer's access token: off by default, and when it is on, nothing but /health answers without it."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

_spec = importlib.util.spec_from_file_location("memory_explorer", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

TOKEN = "s3cret-token"


@pytest.fixture()
def db(tmp_path):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    return path


def client(db, token):
    return TestClient(me.make_app(db, token), follow_redirects=False)


def test_with_no_token_it_behaves_as_before(db, monkeypatch):
    monkeypatch.delenv("TOTAL_RECALL_EXPLORER_TOKEN", raising=False)
    c = client(db, None)
    assert c.get("/tasks").status_code == 200 and c.get("/health").status_code == 200


def test_with_a_token_api_calls_without_it_are_refused_and_health_stays_open(db):
    c = client(db, TOKEN)
    assert c.get("/health").status_code == 200
    for method, path in (("GET", "/tasks"), ("POST", "/tasks"), ("DELETE", "/tasks/x"), ("GET", "/attachments/x"), ("PATCH", "/tasks/x"), ("GET", "/clock")):
        r = c.request(method, path)
        assert r.status_code == 401, (method, path, r.status_code)
        assert r.headers["www-authenticate"] == "Bearer"


def test_a_bearer_token_is_accepted_and_a_wrong_one_is_not(db):
    c = client(db, TOKEN)
    assert c.get("/tasks", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 200
    assert c.get("/tasks", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get("/tasks", headers={"Authorization": TOKEN}).status_code == 401


def test_a_browser_is_sent_to_the_login_page_and_signs_in_with_a_cookie_that_is_not_the_token(db):
    c = client(db, TOKEN)
    r = c.get("/board", headers={"Accept": "text/html"})
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert "Access token" in c.get("/login").text
    bad = c.post("/login", data={"token": "nope"})
    assert bad.status_code == 401 and "set-cookie" not in bad.headers
    ok = c.post("/login", data={"token": TOKEN})
    assert ok.status_code == 303 and ok.headers["location"] == "/board"
    cookie = ok.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and TOKEN not in cookie
    value = cookie.split("tr_session=")[1].split(";")[0]
    assert c.get("/tasks", headers={"Cookie": f"tr_session={value}"}).status_code == 200
    assert c.get("/tasks", headers={"Cookie": "tr_session=forged"}).status_code == 401
