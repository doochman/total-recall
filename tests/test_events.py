"""The ledger (total_recall.task_events): every state change is one row, in order, written with the change (card 153084ec)."""
from __future__ import annotations

import pytest

ACCEPT = "**Accept.** true."


@pytest.fixture()
def hive(tmp_path):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    with TestClient(make_hive_app(str(tmp_path / "hive.db"))) as client:
        yield client


def kinds(hive, card):
    return [(e["kind"], e["actor"]) for e in hive.get(f"/api/events?card={card}").json()["events"]]


def test_a_claim_evidence_done_run_is_exactly_these_events(hive):
    t = hive.post("/api/tasks", json={"title": "work", "project": "p", "description": ACCEPT, "metadata": {"created_by": "chris"}}).json()["id"]
    hive.post("/api/tasks/next?project=p&agent=bot&lease_seconds=600")
    hive.post(f"/api/tasks/{t}/comments", json={"author": "bot", "kind": "evidence", "body": "it works"})
    hive.patch(f"/api/tasks/{t}", json={"status": "done"})
    assert kinds(hive, t) == [("created", "chris"), ("claimed", "bot"), ("status", "api"), ("comment", "bot"), ("status", "api")]
    ev = hive.get(f"/api/events?card={t[:8]}").json()["events"]
    assert ev[2]["data"] == {"from": "todo", "to": "in-progress"} and ev[4]["data"] == {"from": "in-progress", "to": "done"}
    assert ev[3]["data"]["kind"] == "evidence"


def test_release_decide_priority_and_meta_each_leave_one_row(hive):
    t = hive.post("/api/tasks", json={"title": "w", "project": "p", "description": ACCEPT}).json()["id"]
    hive.post("/api/tasks/next?project=p&agent=bot")
    hive.post(f"/api/tasks/{t}/release?agent=bot&reason=stuck")
    hive.patch(f"/api/tasks/{t}", json={"priority": 3, "metadata": {"badge": "bug"}})
    k = [x for x, _ in kinds(hive, t)]
    assert k[-2:] == ["priority", "meta"] and "released" in k
    d = hive.post("/api/tasks", json={"title": "Decide", "project": "p", "metadata": {"kind": "decide", "options": [{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], "recommended": "a"}}).json()["id"]
    hive.post(f"/api/tasks/{d}/decide", json={"choice": "a", "by": "chris"})
    dec = [e for e in hive.get(f"/api/events?card={d}").json()["events"] if e["kind"] == "decided"]
    assert len(dec) == 1 and dec[0]["actor"] == "chris" and dec[0]["data"]["followed_recommendation"] is True


def test_a_tool_posts_its_own_lines_and_bad_ones_are_refused(hive):
    t = hive.post("/api/tasks", json={"title": "w", "project": "p"}).json()["id"]
    assert hive.post("/api/events", json={"kind": "loopd.start", "card": t, "actor": "loopd", "data": {"run": "r1"}}).status_code == 200
    assert hive.post("/api/events", json={"kind": "start", "actor": "x"}).status_code == 422          # no source
    assert hive.post("/api/events", json={"kind": "loopd.start", "card": "nope", "actor": "x"}).status_code == 422
    assert hive.get("/api/events?kind=loopd").json()["events"][0]["data"] == {"run": "r1"}
    assert hive.get("/api/events?card=zzzzzz").status_code == 404


def test_since_pages_through_the_ledger(hive):
    for n in range(3):
        hive.post("/api/tasks", json={"title": f"c{n}", "project": "p"})
    first = hive.get("/api/events?limit=2").json()["events"]
    rest = hive.get(f"/api/events?since={first[-1]['id']}").json()["events"]
    assert len(first) == 2 and len(rest) == 1 and rest[0]["id"] > first[-1]["id"]


def test_an_empty_ledger_is_rebuilt_once_from_the_timeline(tmp_path):
    import sqlite3
    import time

    from total_recall import task_events
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tasks (id TEXT, title TEXT, description TEXT, status TEXT, priority INT, branch TEXT, created_at REAL, updated_at REAL, metadata_json TEXT)")
    conn.execute("CREATE TABLE task_comments (id TEXT, task_id TEXT, at REAL, author TEXT, kind TEXT, body TEXT)")
    t0 = time.time() - 3600
    conn.execute("INSERT INTO tasks VALUES ('c1','w','', 'done', 1, '', ?, ?, '{\"project\": \"p\"}')", (t0, t0))
    for i, (author, kind, body) in enumerate([("hive", "event", "Claimed by **bot**."), ("bot", "evidence", "done it"), ("hive", "event", "Moved to **done**.")]):
        conn.execute("INSERT INTO task_comments VALUES (?, 'c1', ?, ?, ?, ?)", (str(i), t0 + i + 1, author, kind, body))
    conn.commit()
    conn.close()
    assert task_events.backfill(path) == 5
    assert [e["kind"] for e in task_events.list_(path, card="c1")] == ["created", "claimed", "status", "comment", "status"]
    assert task_events.backfill(path) == 0
