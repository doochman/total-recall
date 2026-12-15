"""Card ids as people read them: a prefix of six or more characters works wherever a card id does (card f037d351)."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest

ACCEPT = "**Accept.** true."


@pytest.fixture()
def hive(tmp_path):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    path = str(tmp_path / "hive.db")
    with TestClient(make_hive_app(path)) as client:
        client.db = path
        yield client


def test_a_six_character_prefix_reads_edits_comments_and_heartbeats(hive):
    t = hive.post("/api/tasks", json={"title": "short", "project": "p", "description": ACCEPT}).json()["id"]
    short = t[:6]
    assert hive.get(f"/api/tasks/{short}").json()["id"] == t
    assert hive.patch(f"/api/tasks/{short}", json={"priority": 3}).json()["priority"] == 3
    assert hive.post(f"/api/tasks/{t[:8]}/comments", json={"author": "a", "kind": "note", "body": "hi"}).status_code == 200
    assert hive.get(f"/api/tasks/{t}/comments").json()["count"] == 1
    hive.post("/api/tasks/next?project=p&agent=bot")
    assert hive.post(f"/api/tasks/{short}/heartbeat?agent=bot").status_code == 200


def test_an_ambiguous_prefix_answers_409_naming_both_and_a_short_one_404(hive):
    conn = sqlite3.connect(hive.db)
    for cid in ("abcdef01-0000-0000-0000-000000000000", "abcdef02-0000-0000-0000-000000000000"):
        conn.execute("INSERT INTO tasks (id, title, description, status, priority, created_at, updated_at, metadata_json) VALUES (?, 'x', '', 'todo', 1, 0, 0, '{}')", (cid,))
    conn.commit()
    conn.close()
    r = hive.get("/api/tasks/abcdef0")
    assert r.status_code == 409 and len(r.json()["candidates"]) == 2
    assert hive.get("/api/tasks/abcdef01").status_code == 200
    assert hive.get("/api/tasks/abcde").status_code == 404


def test_the_explorer_takes_a_prefix_too(tmp_path):
    from starlette.testclient import TestClient
    spec = importlib.util.spec_from_file_location("me_short", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
    me = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(me)  # type: ignore[union-attr]
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    c = TestClient(me.make_app(path, None))
    t = c.post("/tasks", json={"title": "board card", "project": "p"}).json()["task_id"]
    assert c.post(f"/tasks/{t[:8]}/comments", json={"body": "from the board", "kind": "note"}).status_code == 200
    assert c.get(f"/tasks/{t[:8]}/comments").json()["results"][0]["body"] == "from the board"
