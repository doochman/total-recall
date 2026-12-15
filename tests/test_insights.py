"""Insights from a fixed timeline (total_recall.task_insights): exact numbers, card 5f2e5398."""
from __future__ import annotations

import json
import sqlite3

from total_recall import task_insights

H = 3600
NOW = 1_800_000_000.0


def build(path):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tasks (id TEXT, title TEXT, description TEXT, status TEXT, priority INT, branch TEXT, created_at REAL, updated_at REAL, metadata_json TEXT)")
    conn.execute("CREATE TABLE task_comments (id TEXT, task_id TEXT, at REAL, author TEXT, kind TEXT, body TEXT)")
    t0 = NOW - 5 * 24 * H

    def card(cid, status, created, meta, title="work"):
        conn.execute("INSERT INTO tasks VALUES (?,?,?,?,1,'',?,?,?)", (cid, title, "", status, created, created, json.dumps({"project": "p", **meta})))

    def note(cid, at, author, kind, body):
        conn.execute("INSERT INTO task_comments VALUES (?,?,?,?,?,?)", (cid + str(at), cid, at, author, kind, body))
    card("d1", "done", t0, {"kind": "decide", "decision": {"at": t0 + 2 * H, "label": "A"}})
    card("d2", "done", t0, {"kind": "decide", "decision": {"at": t0 + 6 * H, "label": "B"}})
    card("d3", "done", t0, {"kind": "decide", "decision": {"at": t0 + 10 * H, "label": "C"}})
    card("w1", "done", t0, {"claimed_by": "opus"})
    note("w1", t0 + 1 * H, "opus", "event", "Claimed by **opus**.")
    note("w1", t0 + 4 * H, "hive", "event", "Moved to **done**.")
    card("w2", "done", t0, {"claimed_by": "sonnet"})
    note("w2", t0 + 2 * H, "qwen", "event", "Claimed by **qwen**.")
    note("w2", t0 + 3 * H, "qwen", "question", "**Given back.** too hard")
    note("w2", t0 + 5 * H, "sonnet", "event", "Claimed by **sonnet**.")
    note("w2", t0 + 8 * H, "hive", "event", "Moved to **done**.")
    card("old", "done", NOW - 40 * 24 * H, {"decision": {"at": NOW - 39 * 24 * H, "label": "x"}, "kind": "decide"})
    card("other", "done", t0, {"project": "q", "kind": "decide", "decision": {"at": t0 + 100 * H, "label": "z"}})
    conn.commit()
    conn.close()


def test_exact_numbers_from_a_fixed_timeline(tmp_path):
    path = str(tmp_path / "t.db")
    build(path)
    got = task_insights.insights(path, "p", now=NOW)
    assert got["decisions"] == {"answered": 3, "median_wait_hours": 6.0, "longest_wait_hours": 10.0}   # old one is outside 14 days
    assert got["work"] == {"done": 2, "median_lead_hours": 6.0, "median_cycle_hours": 4.5, "given_back_per_card": 0.5}
    assert got["agents"]["qwen"] == {"claimed": 1, "done": 0, "given_back": 1}
    assert got["agents"]["opus"] == {"claimed": 1, "done": 1, "given_back": 0}
    assert got["agents"]["sonnet"]["done"] == 1
    assert len(got["done_per_day"]) == 14 and sum(d["done"] for d in got["done_per_day"]) == 2


def test_the_route_answers_on_a_real_hive(tmp_path):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app
    with TestClient(make_hive_app(str(tmp_path / "h.db"))) as c:
        assert c.get("/api/insights?project=p").json()["work"]["done"] == 0
        assert c.get("/api/insights?days=0").status_code == 422
