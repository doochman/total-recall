"""Personal links that expire, can be renewed, and say when they were last used (people.py)."""
from __future__ import annotations

import sqlite3
import time

from total_recall import people


def test_a_link_expires_in_server_mode_and_a_new_one_works(tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    monkeypatch.delenv("TR_LINK_DAYS", raising=False)
    person, token = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=["web-app"])
    assert 89 * 86400 < person["link_expires"] - time.time() <= 90 * 86400          # 90 days by default on a server
    conn = sqlite3.connect(db)
    conn.execute("UPDATE board_people SET token_expires = ? WHERE login = ?", (time.time() - 1, person["login"]))
    conn.commit()
    conn.close()
    assert people.by_token(db, token) is None                                         # expired: refused
    fresh = people.new_link(db, person["login"])
    assert people.by_token(db, fresh)["name"] == "Maya" and people.by_token(db, token) is None


def test_on_a_desk_links_do_not_expire_unless_asked(tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    for k in ("TR_SERVER_MODE", "TR_LINK_DAYS"):
        monkeypatch.delenv(k, raising=False)
    person, _ = people.add_person(db, name="Sam", role=people.VIEWER)
    assert person["link_expires"] is None
    monkeypatch.setenv("TR_LINK_DAYS", "7")
    person, _ = people.add_person(db, name="Kim", role=people.VIEWER)
    assert 6 * 86400 < person["link_expires"] - time.time() <= 7 * 86400
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    monkeypatch.setenv("TR_LINK_DAYS", "never")
    assert people.link_days() is None


def test_last_used_is_noted_but_not_on_every_request(tmp_path, monkeypatch):
    db = str(tmp_path / "t.db")
    person, token = people.add_person(db, name="Maya", role=people.MAINTAINER)
    assert person["link_used_at"] is None
    people.by_token(db, token)
    first = people.by_login(db, person["login"])["link_used_at"]
    assert first and abs(first - time.time()) < 5
    people.by_token(db, token)
    assert people.by_login(db, person["login"])["link_used_at"] == first           # within USED_EVERY: not written again


def test_a_board_from_before_expiry_gets_the_columns(tmp_path):
    db = str(tmp_path / "old.db")
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE board_people (login TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, projects TEXT NOT NULL, "
                 "token_hash TEXT, created_at REAL NOT NULL, added_by TEXT)")
    conn.execute("INSERT INTO board_people VALUES ('link:1', 'Old', 'viewer', '[]', ?, ?, 'host')", (people._hash("tok"), time.time()))
    conn.commit()
    conn.close()
    p = people.by_token(db, "tok")
    assert p["name"] == "Old" and p["link_expires"] is None and p["link_made_at"]
