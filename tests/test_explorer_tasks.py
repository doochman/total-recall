"""The Explorer's task routes, which now call the same task_ops the Hive's store does: one implementation, tested through both doors."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

_spec = importlib.util.spec_from_file_location("memory_explorer", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]


@pytest.fixture()
def client(tmp_path):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    return TestClient(me.make_app(path, None))


def add(c, title="T", **extra):
    return c.post("/tasks", json={"title": title, "priority": 10, "project": "p", **extra}).json()["task_id"]


def test_add_list_scope_and_projects(client):
    a = add(client, "A", metadata={"sprint": "S1"})
    client.post("/tasks", json={"title": "B", "project": "q"})
    mine = client.get("/tasks?project=p").json()["tasks"]
    assert [t["id"] for t in mine] == [a] and mine[0]["metadata"] == {"sprint": "S1", "project": "p"} and mine[0]["attachments"] == 0 and mine[0]["comments"] == 0
    assert client.get("/tasks").json()["count"] == 2
    assert client.get("/tasks/projects").json()["projects"] == [{"name": "p", "count": 1}, {"name": "q", "count": 1}]
    assert client.post("/tasks", json={"title": "  "}).status_code == 400


def test_update_merges_metadata_keeps_history_and_records_the_move(client):
    tid = add(client, "Old", metadata={"size": "S"})
    r = client.patch(f"/tasks/{tid}", json={"title": "New", "status": "in-progress", "metadata": {"size": None, "badge": "bug"}, "reason": "starting"})
    assert r.status_code == 200 and r.json()["updated"] is True
    t = client.get("/tasks").json()["tasks"][0]
    assert t["title"] == "New" and t["status"] == "in-progress" and t["metadata"] == {"project": "p", "badge": "bug"}
    assert [x["title"] for x in client.get(f"/tasks/{tid}/history").json()["revisions"]] == ["Old"]
    timeline = client.get(f"/tasks/{tid}/comments").json()["results"]
    assert timeline and timeline[0]["kind"] == "event" and "in-progress" in timeline[0]["body"] and "starting" in timeline[0]["body"]


def test_a_stale_edit_is_refused_with_what_the_card_holds_now(client):
    tid = add(client, "A")
    first = client.get("/tasks").json()["tasks"][0]["updated_at"]
    client.patch(f"/tasks/{tid}", json={"description": "newer"})
    r = client.patch(f"/tasks/{tid}", json={"description": "mine", "expected_updated_at": first})
    assert r.status_code == 409 and r.json()["current"]["description"] == "newer"


def test_bad_input_and_unknown_cards(client):
    tid = add(client)
    assert client.patch(f"/tasks/{tid}", json={}).status_code == 400
    assert client.patch(f"/tasks/{tid}", json={"status": "bogus"}).status_code == 400
    assert client.patch(f"/tasks/{tid}", json={"title": "  "}).status_code == 400
    assert client.patch(f"/tasks/{tid}", json={"priority": "P2", "description": "x"}).status_code == 200  # a label is ignored, not a crash
    assert client.patch("/tasks/none", json={"title": "x"}).json() == {"updated": False, "task_id": "none"}


def test_delete_takes_the_card_its_files_and_its_comments(client, tmp_path):
    tid = add(client)
    client.post(f"/tasks/{tid}/comments", json={"body": "hello"})
    client.post(f"/tasks/{tid}/attachments?name=a.png", content=b"\x89PNG" + b"0" * 20)
    assert client.delete(f"/tasks/{tid}").json() == {"deleted": True}
    assert client.get("/tasks").json()["count"] == 0
    assert client.get(f"/tasks/{tid}/comments").json()["results"] == []
    assert list((tmp_path / "attachments").iterdir()) == []


def test_the_timer_report_is_served_to_the_board(client):
    import time

    from total_recall import task_clock
    task_clock.start(me._db_path_global, "loop", 30, "fable")
    tid = add(client, "Closed in the loop")
    client.patch(f"/tasks/{tid}", json={"status": "done"})
    r = client.get("/timers/loop/report").json()
    assert [x["title"] for x in r["done"]] == ["Closed in the loop"] and "Loop report: loop" in r["markdown"]
    assert client.get("/timers/nope/report").status_code == 404


def test_list_fields_are_stored_as_lists_whoever_writes_them(client):
    """A card that held blocked_by as a string stopped the whole board once: the table now keeps these fields as lists."""
    first = add(client, "First")
    tid = add(client, "Second", metadata={"blocked_by": first[:8], "vision": "http://localhost:5210/target-state.html"})
    m = client.get("/tasks?project=p").json()["tasks"]
    got = next(t for t in m if t["id"] == tid)["metadata"]
    assert got["blocked_by"] == [first] and got["vision"] == [{"label": "target-state.html", "url": "http://localhost:5210/target-state.html"}]
    client.patch(f"/tasks/{tid}", json={"metadata": {"blocked_by": f"{first[:8]}, nosuchcard"}})
    got = next(t for t in client.get("/tasks?project=p").json()["tasks"] if t["id"] == tid)["metadata"]
    assert got["blocked_by"] == [first, "nosuchcard"]


def test_the_linter_refuses_a_list_field_that_is_not_a_list_and_knows_a_prompt_card():
    from total_recall import task_schema
    base = {"title": "T", "status": "todo", "priority": 5, "description": "**Accept.** It is true when checked."}
    bad = task_schema.lint({**base, "metadata": {"project": "p", "blocked_by": "abc", "vision": "http://x"}})
    assert {p["field"] for p in bad if p["level"] == "error"} >= {"metadata.blocked_by", "metadata.vision"}
    prompt = task_schema.lint({"title": "PROMPT: x", "status": "todo", "priority": 900, "description": "x", "metadata": {"project": "p", "kind": "prompt", "sprint": "later"}})
    assert prompt == [] and "prompt" in task_schema.schema()["kinds"]
