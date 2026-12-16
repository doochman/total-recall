"""The board's server (tools/memory_explorer.py) route by route, and the paths of the loop service (tools/loopd.py) its own tests leave out.

Each route: what it answers when used well, what it says to bad input (a sentence and a 4xx, never a 500), and who may call it. A person
on a shared board is made the way the host makes one: POST /people, then the personal link's token as a Bearer, through the proxy."""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import sqlite3
import sys
import threading
import time
import types
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from starlette.testclient import TestClient

TOOLS = Path(__file__).resolve().parent.parent / "tools"
_spec = importlib.util.spec_from_file_location("memory_explorer_routes", TOOLS / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

PROXY = {"X-Forwarded-For": "100.64.0.9"}
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


@pytest.fixture()
def board(tmp_path, monkeypatch):
    for k in ("TR_BOARD_OWNERS", "TR_BOARD_GUEST_PROJECTS", "TR_BOARD_DESK_NAME", "TR_BOARD_PUBLIC_URL", "TOTAL_RECALL_EXPLORER_TOKEN",
              "TOTAL_RECALL_LLM_MODEL", "TOTAL_RECALL_LLM_URL", "TOTAL_RECALL_LLM_PROVIDER", "TR_LOOPD_URL", "TR_LOOPD_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TOTAL_RECALL_OFFLINE", "1")
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    c = TestClient(me.make_app(path, None), follow_redirects=False)
    c.db = path  # type: ignore[attr-defined]
    return c


def card(c, title="A card", project="p", **extra):
    r = c.post("/tasks", json={"title": title, "priority": extra.pop("priority", 10), "project": project, **extra})
    assert r.status_code == 200, r.text
    return r.json()["task_id"]


def person(c, role, projects=("p",)):
    """Someone on the People page, as their personal link makes them: headers to send."""
    r = c.post("/people", json={"name": f"A {role}", "role": role, "projects": list(projects)})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["link"].split("t=")[1], **PROXY}


def memory(db, text, tier="semantic", meta=None, created_at=None, mid=None):
    """A memory row written straight to the table (no embedder needed)."""
    mid = mid or uuid.uuid4().hex
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO memories(id, tier, text, rep_json, metadata_json, created_at) VALUES(?,?,?,?,?,?)",
                 (mid, tier, text, "{}", json.dumps(meta or {}), time.time() if created_at is None else created_at))
    conn.commit()
    conn.close()
    return mid


# ── pages and probes ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_explorer_page_info_health_favicon_and_static_files(board):
    r = board.get("/", follow_redirects=False)                       # / is the board, for everyone (fresh-eyes S3)
    assert r.status_code == 303 and r.headers["location"] == "/board"
    r = board.get("/memory")                                         # the memory library's explorer moved here
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store" and "<html" in r.text.lower()
    info = board.get("/info").json()
    assert info["total"] == 0 and info["tiers"] == {} and info["db_path"] == board.db and info["version"]
    h = board.get("/health").json()
    assert h["status"] == "ok" and h["explorer"] is True
    fav = board.get("/favicon.svg")
    assert fav.headers["content-type"] == "image/svg+xml" and fav.text.startswith("<svg")
    js = board.get("/static/force-graph.min.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("application/javascript")
    assert board.get("/static/nope.js").status_code == 404
    assert board.get("/static/..%2Fmemory_explorer.py").status_code == 404


def test_a_viewer_is_sent_from_the_explorer_to_the_board_and_reads_health(board):
    viewer = person(board, "viewer")
    r = board.get("/", headers=viewer)
    assert r.status_code == 303 and r.headers["location"] == "/board"
    r = board.get("/memory", headers=viewer, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/board"
    assert board.get("/health", headers=viewer).json()["status"] == "ok"
    assert board.get("/info", headers=viewer).status_code == 403


# ── the memory store ──────────────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_store_stats_graph_edit_annotate_and_forget_a_memory(board):
    r = board.post("/api/store", json={"text": "The parser keeps a cache of compiled regular expressions per module.",
                                       "metadata": {"source_path": "src/parser.py"}})
    assert r.status_code == 200 and r.json()["ok"] is True
    mid = r.json()["id"]
    stats = board.get("/api/stats").json()
    assert stats["total"] == 1 and stats["total_memories"] == 1 and sum(stats["tiers"].values()) == 1
    graph = board.get("/api/graph").json()
    assert graph["total"] == 1
    node = next(n for n in graph["nodes"] if n["id"] == mid)
    assert node["filename"] == "parser.py" and node["periods"] and all(f"period:{q}" in {n["id"] for n in graph["nodes"]} for q in node["periods"])
    assert board.get(f"/api/graph?since={time.time() + 60}").json()["memories"] == 0

    assert board.patch(f"/api/memories/{mid}", json={"text": "The parser caches compiled patterns."}).json() == {"ok": True, "id": mid}
    assert board.patch("/api/memories/nosuch", json={"text": "x"}).json() == {"ok": False, "id": "nosuch"}
    assert board.post("/api/annotate", json={"id": mid, "annotation": "checked by hand"}).json() == {"ok": True}
    node = next(n for n in board.get("/api/graph").json()["nodes"] if n["id"] == mid)
    assert node["annotation"] == "checked by hand" and node["full_text"] == "The parser caches compiled patterns."
    assert board.post("/api/annotate", json={"id": mid, "annotation": ""}).json() == {"ok": True}
    assert next(n for n in board.get("/api/graph").json()["nodes"] if n["id"] == mid)["annotation"] == ""

    assert board.delete(f"/api/forget/{mid}").json() == {"ok": True, "id": mid}
    assert board.delete(f"/api/forget/{mid}").json() == {"ok": False, "id": mid}
    assert board.get("/api/stats").json()["total"] == 0


def test_the_memory_store_refuses_bad_input_with_a_sentence(board):
    r = board.post("/api/store", json={"text": "   "})
    assert r.status_code == 400 and r.json()["error"] == "text required"
    r = board.patch("/api/memories/x", json={"text": ""})
    assert r.status_code == 400 and r.json()["error"] == "text required"
    r = board.post("/api/annotate", json={"annotation": "no id"})
    assert r.status_code == 400 and r.json()["error"] == "id required"
    r = board.post("/api/annotate", json={"id": "nosuch", "annotation": "x"})
    assert r.status_code == 404 and r.json()["error"] == "not found"
    r = board.get("/api/graph?since=yesterday")
    assert r.status_code == 422 and "since" in r.json()["error"]


def test_query_and_recall_find_what_was_stored(board):
    mid = board.post("/api/store", json={"text": "Deploys go through the staging cluster before production every Tuesday."}).json()["id"]
    board.post("/api/store", json={"text": "The cat sleeps on the warm windowsill."})
    q = board.get("/api/query?q=staging deploy").json()
    assert q["ok"] is True and len(q["periods"]) == 20 and q["periods"][0]["norm"] == 1.0, q
    assert board.get("/api/query?q=").json() == {"error": "empty query", "periods": [], "ok": False}
    hits = board.get("/api/recall?q=staging cluster deploys&k=1").json()
    assert hits["ok"] is True and [h["id"] for h in hits["results"]] == [mid]
    assert board.get("/api/recall?q=").json()["error"] == "empty query"
    r = board.get("/api/recall?q=x&k=many")
    assert r.status_code == 422 and "k is" in r.json()["error"]


def test_the_memory_store_is_for_admins_only(board):
    mid = memory(board.db, "a private memory")
    for role in ("viewer", "guest", "maintainer"):
        h = person(board, role)
        for method, path, body in (("GET", "/info", None), ("GET", "/api/stats", None), ("POST", "/api/store", {"text": "x"}),
                                   ("DELETE", f"/api/forget/{mid}", None), ("PATCH", f"/api/memories/{mid}", {"text": "x"}),
                                   ("GET", "/api/graph", None), ("GET", "/api/query?q=x", None), ("GET", "/api/recall?q=x", None),
                                   ("GET", "/api/events", None), ("POST", "/api/annotate", {"id": mid}), ("GET", "/backlog", None),
                                   ("POST", f"/backlog/{mid}/done", None), ("GET", "/dream-log", None), ("GET", "/dream-stats", None),
                                   ("GET", "/dream-status", None), ("GET", "/dream-analyses", None), ("POST", "/log-prompt", {"text": "x"}),
                                   ("GET", "/logged-prompts", None)):
            r = board.request(method, path, headers=h, json=body)
            assert r.status_code == 403, (role, method, path, r.status_code)
            assert "role" in r.json()["error"]
    assert board.get("/api/stats").json()["total"] == 1   # nothing was changed by the refused calls


def test_the_event_stream_says_connected_then_update_and_stops_when_the_page_goes(board):
    async def go():
        gone = {"now": False}

        class Req:
            async def is_disconnected(self):
                return gone["now"]
        resp = await me.route_events(Req())
        it = resp.body_iterator
        first = await it.__anext__()
        nxt = asyncio.ensure_future(it.__anext__())
        await asyncio.sleep(0.05)
        assert len(me._change_listeners) == 1
        for cb in list(me._change_listeners):
            cb()
        second = await asyncio.wait_for(nxt, 5)
        gone["now"] = True
        with pytest.raises(StopAsyncIteration):
            await it.__anext__()
        return first, second
    memory(board.db, "one")
    first, second = asyncio.run(go())
    assert first["event"] == "connected" and json.loads(first["data"]) == {"ok": True}
    assert second["event"] == "update" and json.loads(second["data"])["total"] == 1
    assert me._change_listeners == set()


def test_the_event_stream_sends_a_heartbeat_when_nothing_changes(board, monkeypatch):
    async def timeout(aw, timeout):
        aw.close()
        raise asyncio.TimeoutError

    async def go():
        calls = {"n": 0}

        class Req:
            async def is_disconnected(self):
                calls["n"] += 1
                return calls["n"] > 1
        it = (await me.route_events(Req())).body_iterator
        return [ev async for ev in it]
    monkeypatch.setattr(me.asyncio, "wait_for", timeout)
    events = asyncio.run(go())
    assert [e["event"] for e in events] == ["connected", "heartbeat"]


def test_the_poller_tells_every_open_page_when_the_store_changes(board, monkeypatch):
    class Stop(Exception):
        pass
    told, sleeps = [], []

    async def fake_sleep(_):
        sleeps.append(1)
        if len(sleeps) > 1:
            raise Stop

    def broken():
        raise RuntimeError("a page that went away")
    me._change_listeners.update({lambda: told.append(1), broken})
    monkeypatch.setattr(me, "_last_db_count", 5)
    monkeypatch.setattr(me.asyncio, "sleep", fake_sleep)
    try:
        with pytest.raises(Stop):
            asyncio.run(me._poll_db())
    finally:
        me._change_listeners.clear()
    assert told == [1] and me._last_db_count == 0


def test_the_app_starts_its_poller_with_the_server(board):
    with TestClient(me.make_app(board.db, None)) as c:
        assert c.get("/health").json()["status"] == "ok"


# ── the old memory backlog and the dream pages (admins) ───────────────────────────────────────────────────────────────────────────────

def test_backlog_lists_items_by_priority_and_done_marks_one(board):
    low = memory(board.db, "later", meta={"tag": "backlog", "priority": "P3", "title": "Later thing"})
    high = memory(board.db, "urgent", meta={"tag": "backlog", "priority": "P0", "slug": "urgent-thing"})
    memory(board.db, "DECISION: keep sqlite")
    out = board.get("/backlog").json()
    assert [b["id"] for b in out["backlog"]] == [high, low] and out["backlog"][0]["title"] == "urgent-thing"
    assert [d["text"] for d in out["decisions"]] == ["DECISION: keep sqlite"]
    assert board.post(f"/backlog/{high}/done").json() == {"ok": True}
    assert [b["id"] for b in board.get("/backlog").json()["backlog"]] == [low]
    r = board.post("/backlog/nosuch/done")
    assert r.status_code == 404 and r.json()["error"] == "not found"


def test_the_dream_log_reads_events_and_falls_back_to_tagged_memories(board):
    memory(board.db, "an old dream", meta={"__tag__": "__dream__"})
    legacy = board.get("/dream-log").json()
    assert legacy["count"] == 1 and legacy["entries"][0]["text"] == "an old dream"
    conn = sqlite3.connect(board.db)
    now = time.time()
    for kind, extra in (("sleep_cycle", {"promoted": 2, "compacted": 1, "analyzed": 3}), ("rem_report", {"tasks_done": 2, "tasks_failed": 1, "branch": "tr/x"}),
                        ("rem_progress", {"detail_json": json.dumps({"task_title": "Fix it", "status": "ok"})}), ("backlog_run", {"analyzed": 4}),
                        ("other", {"detail_json": json.dumps({"k": 1})})):
        cols = {"event_type": kind, "ts": now, "ts_iso": "2026-12-14T00:00:00", **extra}
        conn.execute(f"INSERT INTO dream_events({', '.join(cols)}) VALUES({', '.join('?' for _ in cols)})", list(cols.values()))
    conn.commit()
    conn.close()
    texts = [e["text"] for e in board.get("/dream-log").json()["entries"]]
    assert any("promoted=2 compacted=1 clusters=3" in t for t in texts) and any("tasks=2/3 branch=tr/x" in t for t in texts)
    assert any("task='Fix it' status=ok" in t for t in texts) and any("backlog_run — items=4" in t for t in texts)
    assert any("other — {'k': 1}" in t for t in texts)
    assert board.get("/dream-log?hours=0.0000001").json()["count"] == 0
    r = board.get("/dream-log?hours=lots")
    assert r.status_code == 422 and "hours" in r.json()["error"]


def test_dream_stats_counts_cards_memories_and_the_weeks_dreams(board):
    card(board, "one")
    tid = card(board, "two")
    board.patch(f"/tasks/{tid}", json={"status": "done"})
    memory(board.db, "dream report text", meta={"__dream_report__": 1})
    memory(board.db, "a prompt", tier="episodic", meta={"__tag__": "__user_prompt__"})
    memory(board.db, "analysis", meta={"__dream_analysis__": 1, "__task_id__": "t1"})
    conn = sqlite3.connect(board.db)
    conn.execute("INSERT INTO dream_events(event_type, ts, ts_iso, promoted, tasks_done) VALUES('sleep_cycle', ?, 'x', 3, 1)", (time.time(),))
    conn.commit()
    conn.close()
    s = board.get("/dream-stats").json()
    assert s["counts"] == {"todo": 1, "done": 1} and s["total_tasks"] == 2 and s["total_memories"] == 3
    assert s["last_dream_text"] == "dream report text" and s["pending_prompts"] == 1 and s["total_analyses"] == 1
    assert s["promoted_7d"] == 3 and s["tasks_done_7d"] == 1 and s["sessions_7d"] == 1 and s["last_rem_at"] is None


def test_dream_status_reads_the_status_file_and_says_offline_when_it_is_stale_or_missing(board):
    f = Path(board.db.replace(".db", "_dream_status.json"))
    assert board.get("/dream-status").json()["state"] == "offline"
    f.write_text(json.dumps({"running": True, "state": "dreaming", "ts": time.time()}))
    assert board.get("/dream-status").json()["state"] == "dreaming"
    f.write_text(json.dumps({"running": True, "state": "dreaming", "ts": time.time() - 600}))
    st = board.get("/dream-status").json()
    assert st["state"] == "offline" and st["running"] is False
    f.write_text("{not json")
    r = board.get("/dream-status")
    assert r.status_code == 200 and r.json()["state"] == "error"


def test_dream_analyses_keep_the_newest_per_card(board):
    memory(board.db, "old analysis", meta={"__dream_analysis__": 1, "__task_id__": "t1", "__score__": 1}, created_at=time.time() - 100)
    memory(board.db, "new analysis", meta={"__dream_analysis__": 1, "__task_id__": "t1", "__task_title__": "Card", "__score__": 7})
    memory(board.db, "no card", meta={"__dream_analysis__": 1})
    out = board.get("/dream-analyses").json()["analyses"]
    assert len(out) == 1 and out[0]["snippet"] == "new analysis" and out[0]["score"] == 7 and out[0]["task_title"] == "Card"


def test_log_prompt_stores_an_opt_in_prompt_and_logged_prompts_lists_it(board):
    r = board.post("/log-prompt", json={"text": "Make the board faster on phones", "source": "cli"})
    assert r.status_code == 200 and r.json()["status"] == "logged"
    out = board.get("/logged-prompts").json()
    assert out["total"] == 1 and out["prompts"][0]["text"] == "Make the board faster on phones" and out["prompts"][0]["source"] == "cli"
    assert out["syntheses"] == 0
    r = board.post("/log-prompt", json={"text": "  "})
    assert r.status_code == 400 and r.json()["error"] == "text is required"
    r = board.get("/logged-prompts?limit=all")
    assert r.status_code == 422 and "limit" in r.json()["error"]


# ── cards: order, history, files, the shelf, grooming ─────────────────────────────────────────────────────────────────────────────────

def test_reorder_puts_cards_in_the_given_order_with_the_priorities_they_held(board):
    a, b, c = card(board, "A", priority=10), card(board, "B", priority=20), card(board, "C", priority=30)
    changed = board.post("/tasks/reorder", json={"ids": [c, a, b, "nosuch"]}).json()["changed"]
    assert {x["id"]: x["priority"] for x in changed} == {c: 10, a: 20, b: 30}
    assert [t["title"] for t in sorted(board.get("/tasks").json()["tasks"], key=lambda t: t["priority"])] == ["C", "A", "B"]
    r = board.post("/tasks/reorder", json={"ids": 5})
    assert r.status_code == 422 and "list" in r.json()["error"]


def test_a_viewer_cannot_reorder_and_a_maintainer_reorders_only_cards_of_their_projects(board):
    mine1, mine2 = card(board, "Mine 1", priority=10), card(board, "Mine 2", priority=20)
    theirs = card(board, "Theirs", project="q", priority=5)
    assert board.post("/tasks/reorder", headers=person(board, "viewer"), json={"ids": [mine2, mine1]}).status_code == 403
    out = board.post("/tasks/reorder", headers=person(board, "maintainer"), json={"ids": [mine2, theirs, mine1]})
    assert out.status_code == 200
    prios = {t["id"]: t["priority"] for t in board.get("/tasks").json()["tasks"]}
    assert prios[theirs] == 5, "a card of a project the maintainer cannot see was moved"
    assert prios[mine2] < prios[mine1]


def test_history_lists_earlier_titles_and_is_scoped_to_the_projects_a_person_sees(board):
    tid = card(board, "First title")
    other = card(board, "Elsewhere", project="q")
    board.patch(f"/tasks/{tid}", json={"title": "Second title"})
    board.patch(f"/tasks/{tid}", json={"title": "Third title"})
    revs = board.get(f"/tasks/{tid}/history").json()["revisions"]
    assert [r["title"] for r in revs] == ["Second title", "First title"]
    assert board.get("/tasks/nosuchcard/history").json() == {"revisions": []}
    viewer = person(board, "viewer")
    assert [r["title"] for r in board.get(f"/tasks/{tid}/history", headers=viewer).json()["revisions"]] == ["Second title", "First title"]
    r = board.get(f"/tasks/{other}/history", headers=viewer)
    assert r.status_code == 404 and r.json()["error"] == "Not found"


def test_attachments_upload_list_serve_and_delete(board):
    tid = card(board)
    r = board.post(f"/tasks/{tid}/attachments?name=shot.png&caption=The%20board", content=PNG, headers={"X-Editor": "tester"})
    assert r.status_code == 200
    att = r.json()
    assert att["is_image"] and att["content_type"] == "image/png" and att["size"] == len(PNG) and att["caption"] == "The board" and att["added_by"] == "tester"
    assert [a["id"] for a in board.get(f"/tasks/{tid}/attachments").json()["results"]] == [att["id"]]
    got = board.get(f"/attachments/{att['id']}")
    assert got.content == PNG and got.headers["content-type"] == "image/png"
    assert got.headers["x-content-type-options"] == "nosniff" and got.headers["content-security-policy"] == "sandbox"
    assert board.delete(f"/attachments/{att['id']}").json() == {"deleted": True}
    assert board.delete(f"/attachments/{att['id']}").json() == {"deleted": False}
    assert board.get(f"/attachments/{att['id']}").status_code == 404
    assert board.get(f"/tasks/{tid}/attachments").json()["results"] == []


def test_attachments_refuse_a_wrong_type_an_empty_or_too_big_file_and_an_unknown_card(board):
    from total_recall import task_files
    tid = card(board)
    r = board.post(f"/tasks/{tid}/attachments?name=run.exe", content=b"MZ")
    assert r.status_code == 422 and "cannot carry .exe" in r.json()["error"]
    r = board.post(f"/tasks/{tid}/attachments?name=empty.txt", content=b"")
    assert r.status_code == 422 and r.json()["error"] == "the file is empty"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(task_files, "MAX_BYTES", 16)
        r = board.post(f"/tasks/{tid}/attachments?name=big.png", content=PNG)
        assert r.status_code == 422 and "the limit is 16" in r.json()["error"]
    r = board.post("/tasks/nosuchcard/attachments?name=a.png", content=PNG)
    assert r.status_code == 422 and r.json()["error"] == "no such task"


def test_who_may_attach_read_and_remove_files(board):
    tid = card(board)
    other = card(board, "Hidden", project="q")
    hidden = board.post(f"/tasks/{other}/attachments?name=h.txt", content=b"secret").json()["id"]
    viewer, guest, maintainer = person(board, "viewer"), person(board, "guest"), person(board, "maintainer")
    assert board.post(f"/tasks/{tid}/attachments?name=v.txt", content=b"x", headers=viewer).status_code == 403
    att = board.post(f"/tasks/{tid}/attachments?name=g.txt", content=b"from a guest", headers=guest)
    assert att.status_code == 200
    assert board.get(f"/attachments/{att.json()['id']}", headers=viewer).content == b"from a guest"
    assert board.get(f"/tasks/{tid}/attachments", headers=viewer).json()["results"][0]["name"] == "g.txt"
    assert board.get(f"/attachments/{hidden}", headers=viewer).status_code == 404
    assert board.post(f"/tasks/{other}/attachments?name=g.txt", content=b"x", headers=guest).status_code == 404
    assert board.delete(f"/attachments/{att.json()['id']}", headers=guest).status_code == 403
    assert board.delete(f"/attachments/{hidden}", headers=maintainer).status_code == 404
    assert board.delete(f"/attachments/{att.json()['id']}", headers=maintainer).json() == {"deleted": True}


def _age(db, task_id, days):
    conn = sqlite3.connect(db)
    conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (time.time() - days * 86400, task_id))
    conn.commit()
    conn.close()


def test_the_shelf_lists_then_moves_idle_cards_and_unshelve_brings_one_back(board):
    idle, fresh = card(board, "Idle"), card(board, "Fresh")
    _age(board.db, idle, 40)
    dry = board.post("/shelf", json={"days": 30}).json()
    assert dry["applied"] is False and [c["id"] for c in dry["cards"]] == [idle] and dry["cards"][0]["idle_days"] >= 39
    assert board.post("/shelf", json={"days": 30, "apply": True}).json()["count"] == 1
    meta = {t["id"]: t["metadata"] for t in board.get("/tasks").json()["tasks"]}
    assert meta[idle]["shelf"] == "later" and "shelf" not in meta[fresh]
    assert board.post(f"/tasks/{idle}/unshelve").json() == {"ok": True}
    assert "shelf" not in {t["id"]: t["metadata"] for t in board.get("/tasks").json()["tasks"]}[idle]
    r = board.post("/tasks/nosuchcard/unshelve")
    assert r.status_code == 404 and r.json() == {"ok": False}
    for bad in ({"days": -1}, {"days": "a month"}, {"days": 0}):   # 0 used to be read as 30 (card 737e4237)
        r = board.post("/shelf", json=bad)
        assert r.status_code == 422 and r.json()["error"]


def test_only_people_who_edit_shelve_and_only_in_their_own_projects(board):
    mine, theirs = card(board, "Mine"), card(board, "Theirs", project="q")
    _age(board.db, mine, 40)
    _age(board.db, theirs, 40)
    viewer, maintainer = person(board, "viewer"), person(board, "maintainer")
    assert board.post("/shelf", headers=viewer, json={"days": 30, "apply": True}).status_code == 403
    assert board.post(f"/tasks/{mine}/unshelve", headers=viewer).status_code == 403
    assert board.post("/shelf", headers=maintainer, json={"days": 30, "apply": True, "project": "q"}).status_code == 403
    assert board.post("/shelf", headers=maintainer, json={"days": 30, "apply": True}).status_code == 403   # "every project" is not theirs
    out = board.post("/shelf", headers=maintainer, json={"days": 30, "apply": True, "project": "p"}).json()
    assert [c["id"] for c in out["cards"]] == [mine]
    meta = {t["id"]: t["metadata"] for t in board.get("/tasks").json()["tasks"]}
    assert meta[mine].get("shelf") == "later" and not meta[theirs].get("shelf")
    assert board.post(f"/tasks/{theirs}/unshelve", headers=maintainer).status_code == 404


def test_groom_actions_without_a_model(board):
    tid = card(board, "Speed up the board on phones", description="The board is slow on phones")
    dup = card(board, "Board is slow on phones")
    card(board, "Board slow on phones too", project="q")
    out = board.post(f"/tasks/{tid}/groom", json={"action": "duplicates"}).json()["duplicates"]
    assert dup in [d["id"] for d in out] and all(d["score"] >= 0.2 for d in out)
    assert board.post(f"/tasks/{tid}/groom", json={"action": "accept"}).json() == {"accept": None, "model": False}
    assert board.post(f"/tasks/{tid}/groom", json={"action": "split"}).json() == {"cards": None, "model": False}
    r = board.post(f"/tasks/{tid}/groom", json={"action": "shrink"})
    assert r.status_code == 400 and "duplicates, accept or split" in r.json()["error"]
    r = board.post("/tasks/nosuchcard/groom", json={"action": "duplicates"})
    assert r.status_code == 404 and r.json()["error"] == "no such card"
    r = board.post(f"/tasks/{tid}/groom", json={"action": "accept"}, headers={"X-TR-AI-Provider": "nosuchprovider"})
    assert r.status_code == 422 and r.json()["error"]


def test_grooming_is_for_editors_and_duplicates_stay_inside_the_projects_they_see(board):
    tid = card(board, "Speed up the board on phones")
    hidden = card(board, "Speed up the board on phones", project="q")
    assert board.post(f"/tasks/{tid}/groom", headers=person(board, "guest"), json={"action": "duplicates"}).status_code == 403
    out = board.post(f"/tasks/{tid}/groom", headers=person(board, "maintainer"), json={"action": "duplicates"}).json()["duplicates"]
    assert hidden not in [d["id"] for d in out], "a duplicate from a project the maintainer cannot see was shown"


# ── the clock, timer reports and the pages around the board ───────────────────────────────────────────────────────────────────────────

def test_the_clock_and_running_timers(board):
    from total_recall import task_clock
    task_clock.start(board.db, "night", 30, "fable")
    clock = board.get("/clock", headers=person(board, "viewer")).json()
    assert abs(clock["now"] - time.time()) < 5 and clock["iso"].endswith("+00:00")
    assert [t["name"] for t in clock["timers"]] == ["night"] and clock["timers"][0]["owner"] == "fable"


def test_a_timer_report_names_only_cards_a_person_may_see(board):
    from total_recall import task_clock
    task_clock.start(board.db, "loop", 30, "fable")
    mine, theirs = card(board, "Closed in p"), card(board, "Closed in q", project="q")
    for t in (mine, theirs):
        board.patch(f"/tasks/{t}", json={"status": "done"})
    assert {x["title"] for x in board.get("/timers/loop/report").json()["done"]} == {"Closed in p", "Closed in q"}
    viewer = person(board, "viewer")
    r = board.get("/timers/loop/report?project=p", headers=viewer)
    assert r.status_code == 200 and [x["title"] for x in r.json()["done"]] == ["Closed in p"]
    r = board.get("/timers/loop/report", headers=viewer)
    assert r.status_code == 422 and "project" in r.json()["error"]
    assert board.get("/timers/loop/report?project=q", headers=viewer).status_code == 404


def test_the_vision_and_proposal_pages_need_an_editor_and_names_are_checked(board):
    v = board.get("/vision")
    assert v.status_code == 200 and "<title>Total Recall vision</title>" in v.text
    maintainer, viewer = person(board, "maintainer"), person(board, "viewer")
    assert board.get("/vision", headers=maintainer).status_code == 200
    assert board.get("/vision", headers=viewer).status_code == 403
    assert "<title>Night shift proposal</title>" in board.get("/proposals/night-shift", headers=maintainer).text
    assert board.get("/proposals/night-shift", headers=viewer).status_code == 403
    for name in ("..%2Fvision", "..%2F..%2Fpyproject", "Night-Shift", "nope", "a" * 61):
        assert board.get(f"/proposals/{name}").status_code == 404, name


def test_ladder_insights_and_prs_for_the_host_and_a_scoped_person(board):
    a = card(board, "Docs page", metadata={"prs": [{"repo": "o/r", "number": 2, "state": "green", "head": "tr/b", "base": "tr/a"},
                                                   {"repo": "o/r", "number": 1, "state": "review", "head": "tr/a", "base": "main"}]})
    card(board, "Hidden PR", project="q", metadata={"prs": "https://github.com/o/secret/pull/9"})
    lad = board.get("/ladder").json()
    assert set(lad) >= {"rows", "levels", "rules"} and a in lad["levels"]
    ins = board.get("/insights?days=7").json()
    assert isinstance(ins, dict) and ins
    assert board.get("/insights?days=many").status_code == 200   # an unreadable window is the default fortnight, not an error
    q = board.get("/prs").json()["queue"]
    assert [(p["number"], p["needs"]) for p in q if p["repo"] == "o/r"] == [(1, "a review"), (2, "#1 first, then merge it")]

    viewer = person(board, "viewer")
    assert board.get("/ladder?project=q", headers=viewer).status_code == 404
    assert set(board.get("/ladder", headers=viewer).json()["levels"]) == {a}
    r = board.get("/insights", headers=viewer)
    assert r.status_code == 422 and r.json()["error"] == "Choose a project"
    assert board.get("/insights?project=p", headers=viewer).status_code == 200
    assert board.get("/prs?project=q", headers=viewer).status_code == 404
    assert all(p["project"] == "p" for p in board.get("/prs", headers=viewer).json()["queue"])


def test_the_groom_queue_is_read_by_anyone_on_the_board_within_their_projects(board):
    card(board, "No accept line here")
    out = board.get("/groom").json()
    assert "lenses" in out and set(out["lenses"]) >= {"fork", "ux", "security"} and isinstance(out["queue"], list)
    viewer = person(board, "viewer")
    assert board.get("/groom", headers=viewer).status_code == 200
    assert board.get("/groom?project=q", headers=viewer).status_code == 404


# ── access: the token and writes from another site ─────────────────────────────────────────────────────────────────────────────────────

def test_a_write_from_another_site_is_refused_and_a_read_is_not(board):
    r = board.post("/tasks", json={"title": "from evil"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and "this board's own page" in r.json()["error"]
    r = board.post("/api/store", json={"text": "x"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = board.post("/people", json={"name": "Mallory", "role": "admin"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert board.get("/tasks").json()["count"] == 0
    assert board.post("/tasks", json={"title": "same site"}, headers={"Origin": "http://testserver"}).status_code == 200
    assert board.get("/tasks", headers={"Origin": "https://evil.example"}).status_code == 200


def test_the_explorer_token_guards_memory_routes_and_a_long_login_body_is_cut(board):
    c = TestClient(me.make_app(board.db, "tok-123"), follow_redirects=False)
    assert c.get("/api/stats").status_code == 401
    assert c.get("/api/stats", headers={"Authorization": "Bearer tok-123"}).json()["total"] == 0
    r = c.post("/login", content=b"token=" + b"x" * 10000, headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 401 and "That is not the token." in r.text


def test_the_explorer_token_comes_from_the_environment_when_not_given(board, monkeypatch):
    monkeypatch.setenv("TOTAL_RECALL_EXPLORER_TOKEN", "from-env")
    c = TestClient(me.make_app(board.db), follow_redirects=False)
    assert c.get("/tasks").status_code == 401
    assert c.get("/tasks", headers={"Authorization": "Bearer from-env"}).status_code == 200


# ═══════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════
# tools/loopd.py: the paths tests/test_loopd.py does not reach
# ═══════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════════

class Hive(BaseHTTPRequestHandler):
    """Just enough Hive for these tests: timers, an empty report, no cards, a health probe."""
    seen: list = []

    def log_message(self, *a):
        pass

    def reply(self, obj, code=200):
        d = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(d)))
        self.end_headers()
        self.wfile.write(d)

    def do_GET(self):
        Hive.seen.append(("GET", self.path))
        if self.path == "/api/v1/health":
            return self.reply({"ok": True})
        if self.path.startswith("/api/timers/") and self.path.endswith("/report"):
            return self.reply({"done": [], "released": [], "held": [], "decisions_raised": [], "discovered": []})
        if self.path.startswith("/api/timers/"):
            return self.reply({"remaining_minutes": 3.0})
        if self.path.startswith("/api/tasks"):
            return self.reply({"results": [{"id": "c-held", "title": "Held", "status": "in-progress", "metadata": {"claimed_by": "loopd-20260101T000000"}},
                                           {"id": "c-other", "title": "Other", "status": "in-progress", "metadata": {"claimed_by": "someone"}}]})
        self.reply({}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        Hive.seen.append(("POST", self.path, self.rfile.read(n)))
        self.reply({"ok": True})

    def do_PATCH(self):
        n = int(self.headers.get("Content-Length") or 0)
        Hive.seen.append(("PATCH", self.path, self.rfile.read(n)))
        self.reply({"updated": True})

    def do_DELETE(self):
        self.reply({"stopped": True})


@pytest.fixture()
def ld(tmp_path, monkeypatch):
    hive = ThreadingHTTPServer(("127.0.0.1", 0), Hive)
    threading.Thread(target=hive.serve_forever, daemon=True).start()
    Hive.seen = []
    monkeypatch.setenv("HIVE", f"http://127.0.0.1:{hive.server_address[1]}")
    monkeypatch.setenv("LOOPD_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("LOOPD_AGENT_CMD", "sleep 30")
    monkeypatch.setenv("LOOPD_GRACE_SECONDS", "0")
    monkeypatch.setenv("LOOPD_MIN_MINUTES", "0.02")
    monkeypatch.setenv("LOOPD_WORKDIR", str(tmp_path))
    monkeypatch.setenv("TR_REPOS_FILE", str(tmp_path / "no-repos.json"))
    monkeypatch.setenv("LOOPD_REPOS", json.dumps({"alpha": str(tmp_path), "beta": str(tmp_path)}))
    monkeypatch.delenv("LOOPD_PROJECTS", raising=False)
    monkeypatch.delenv("LOOPD_INSTANCES", raising=False)
    monkeypatch.setenv("TR_PROMPT_KEY_FILE", str(tmp_path / "prompt.key"))
    monkeypatch.setenv("LOOPD_DOCTOR_CMD", "echo " + json.dumps(json.dumps({"checks": [{"name": "x", "level": "green", "detail": "ok", "fix": ""}]})))
    sys.path.insert(0, str(TOOLS))
    sys.modules.pop("loopd", None)
    mod = importlib.import_module("loopd")
    mod.STATE.mkdir(parents=True, exist_ok=True)
    mod.RUN["cur"] = None
    srv = ThreadingHTTPServer(("127.0.0.1", 0), mod.H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    mod.base = f"http://127.0.0.1:{srv.server_address[1]}"
    mod.tok = mod.token()
    mod.hive_base = f"http://127.0.0.1:{hive.server_address[1]}"
    yield mod
    mod.stop_run("test")
    time.sleep(0.3)
    srv.shutdown()
    hive.shutdown()


def raw(ld, method, path, data=None, headers=None, token=True):
    """(status, headers, body bytes) of one call to the loop service."""
    h = dict(headers or {})
    if token:
        h["Authorization"] = "Bearer " + ld.tok
    req = urllib.request.Request(ld.base + path, method=method, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def jcall(ld, method, path, body=None, **kw):
    code, _, data = raw(ld, method, path, json.dumps(body).encode() if body is not None else None, {"Content-Type": "application/json"}, **kw)
    return code, json.loads(data or b"{}")


def until(fn, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.1)
    return None


def audit_lines(ld):
    f = ld.STATE / "audit.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def test_loopd_health_and_the_page_need_no_token_and_unknown_routes_are_404(ld):
    assert jcall(ld, "GET", "/healthz", token=False) == (200, {"ok": True})
    code, headers, page = raw(ld, "GET", "/")
    assert code == 200 and headers["Content-Type"].startswith("text/html") and b"viewport" in page
    assert headers["Cache-Control"] == "no-store" and headers["Referrer-Policy"] == "no-referrer"
    assert jcall(ld, "GET", "/api/nothing") == (404, {"error": "not found"})
    assert jcall(ld, "POST", "/api/nothing", {}) == (404, {"error": "not found"})


def test_signin_sets_a_strict_cookie_that_then_works_and_five_wrong_tokens_lock_the_address_out(ld):
    code, headers, _ = raw(ld, "POST", "/api/signin", json.dumps({"token": ld.tok}).encode(), {"X-Forwarded-Proto": "https"}, token=False)
    cookie = headers["Set-Cookie"]
    assert code == 200 and "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Secure" in cookie
    value = cookie.split("loopd=")[1].split(";")[0]
    assert jcall(ld, "GET", "/api/runs", token=False) == (401, {"error": "token needed"})
    code, _, body = raw(ld, "GET", "/api/runs", headers={"Cookie": f"other=1; loopd={value}"}, token=False)
    assert code == 200 and json.loads(body) == {"runs": []}
    for _ in range(5):
        assert jcall(ld, "POST", "/api/signin", {"token": "wrong"}, token=False) == (401, {"error": "wrong token"})
    assert jcall(ld, "POST", "/api/signin", {"token": ld.tok}, token=False)[0] == 429   # even the right token waits a minute
    assert jcall(ld, "POST", "/api/pause", {})[0] == 429
    assert "too many" in jcall(ld, "GET", "/api/status")[1]["error"]


def test_a_signin_with_a_body_that_is_not_an_object_is_a_plain_refusal(ld):
    code, _, body = raw(ld, "POST", "/api/signin", b"[1, 2]", {"Content-Type": "application/json"}, token=False)
    assert code == 401 and json.loads(body) == {"error": "wrong token"}
    code, _, body = raw(ld, "POST", "/api/start", b'["alpha"]', {"Content-Type": "application/json"})
    assert code == 409 and "project must be one of" in json.loads(body)["error"]
    code, _, body = raw(ld, "POST", "/api/start", b"not json", {"Content-Type": "application/json"})
    assert code == 409


def test_away_mode_with_fields_of_the_wrong_kind_is_refused_or_defaulted_never_dropped(ld):
    code, a = jcall(ld, "POST", "/api/away", {"on": True, "projects": 5, "hours": "a while", "window_minutes": "x"})
    assert code == 200 and a["projects"] == ["alpha", "beta"] and a["window"] == 45 and a["until"] - time.time() == pytest.approx(8 * 3600, abs=60)
    code, body = jcall(ld, "POST", "/api/away", {"on": True, "budget": None})
    assert code == 409 and body["error"]
    code, body = jcall(ld, "POST", "/api/away", {"on": True, "tier": "local"})
    assert code == 409 and "tier" in body["error"]


def test_the_run_log_endpoint_serves_the_last_200_lines_and_refuses_odd_names(ld):
    d = ld.runs_dir() / "20260101T000000"
    d.mkdir(parents=True)
    (d / "log.jsonl").write_text("\n".join(f"line {i}" for i in range(250)))
    code, headers, body = raw(ld, "GET", "/api/runs/20260101T000000/log")
    lines = body.decode().splitlines()
    assert code == 200 and headers["Content-Type"].startswith("text/plain") and len(lines) == 200 and lines[0] == "line 50" and lines[-1] == "line 249"
    assert jcall(ld, "GET", "/api/runs/2026-01-01/log") == (404, {"error": "no such run"})
    assert jcall(ld, "GET", "/api/runs/nosuchrun/log") == (404, {"error": "no such run"})
    assert raw(ld, "GET", "/api/runs/20260101T000000/log", token=False)[0] == 401


def test_the_audit_endpoint_shows_the_last_lines_without_the_token(ld):
    code, _, body = raw(ld, "GET", "/api/audit")
    assert code == 200 and body == b""
    jcall(ld, "POST", "/api/pause", {})
    jcall(ld, "POST", "/api/resume", {})
    code, _, body = raw(ld, "GET", "/api/audit")
    actions = [json.loads(x)["action"] for x in body.decode().splitlines()]
    assert actions == ["pause", "resume"] and ld.tok.encode() not in body
    events = [json.loads(s[2]) for s in Hive.seen if s[0] == "POST" and s[1] == "/api/events"]
    assert [e["kind"] for e in events] == ["loopd.pause", "loopd.resume"] and events[0]["actor"] == "127.0.0.1"


def test_resume_clears_the_breaker_streak_of_away_mode(ld):
    jcall(ld, "POST", "/api/away", {"on": True, "hours": 1})
    a = ld.away_state()
    a["streak"] = 2
    ld.away_save(a)
    assert jcall(ld, "POST", "/api/resume", {}) == (200, {"paused": False})
    assert ld.away_state()["streak"] == 0


def test_the_doctor_is_cached_and_says_red_when_it_cannot_run(ld, monkeypatch):
    assert jcall(ld, "GET", "/api/doctor")[1]["checks"][0]["level"] == "green"
    monkeypatch.setattr(ld, "DOCTOR_CMD", "/nonexistent/doctor --json")
    assert ld.doctor()["checks"][0]["level"] == "green"             # inside thirty seconds: the last answer
    ld._doctor["at"] = 0
    check = jcall(ld, "GET", "/api/doctor")[1]["checks"][0]
    assert check["level"] == "red" and check["name"] == "doctor" and "could not run" in check["detail"]


def test_without_the_hive_waiting_is_unknown_autonomy_is_strictest_and_a_start_is_refused(ld, monkeypatch):
    monkeypatch.setattr(ld, "HIVE", "http://127.0.0.1:1")
    assert ld.waiting() is None and ld.autonomy() == "a"
    code, body = jcall(ld, "POST", "/api/start", {"project": "alpha", "tier": "capable"})
    assert code == 409 and "did not start the timer" in body["error"]
    assert ld.RUN["cur"] is None


def test_workable_is_zero_when_the_board_command_is_missing(ld, monkeypatch):
    monkeypatch.setattr(ld, "TR", "/nonexistent/tr")
    assert ld.workable("alpha", "capable") == 0


def test_a_start_with_unreadable_minutes_runs_45(ld):
    run = ld.start_run("alpha", "capable", "a while", None, "test")
    assert run["minutes"] == 45.0 and run["budget"] == 5.0


def test_a_run_that_fails_or_finishes_sends_its_message(ld, monkeypatch):
    sent = []
    monkeypatch.setattr(ld, "notify", lambda kind, text: sent.append((kind, text)))
    monkeypatch.setattr(ld, "AGENT_CMD", "false")
    ld.start_run("alpha", "capable", 5, 1, "test")
    assert until(lambda: sent)
    assert sent[0] == ("failed", "The loop failed. Open the loop page.") and ld.list_runs(1)[0]["state"] == "failed"
    sent.clear()
    monkeypatch.setattr(ld, "AGENT_CMD", "true")
    ld.start_run("beta", "capable", 5, 1, "test")
    assert until(lambda: sent)
    assert sent[0] == ("finished", "Loop finished: 0 closed, 0 given back, 0 decisions raised.")


def test_status_of_a_prompt_run_counts_its_own_minutes_and_a_loop_run_survives_a_silent_hive(ld, monkeypatch, tmp_path):
    proc = types.SimpleNamespace(poll=lambda: None, pid=1)
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "log.jsonl").write_text(json.dumps({"message": {"content": [{"type": "text", "text": "Reading the card"}]}}) + "\n")
    base = {"id": "r1", "project": "alpha", "tier": "capable", "minutes": 20, "started": time.time() - 300, "agent": "loopd-r1", "timer": "loopd-r1",
            "proc": proc, "dir": tmp_path / "r"}
    ld.RUN["cur"] = {**base, "prompt": "p1"}
    try:
        run = ld.status()["run"]
        assert run["prompt"] == "p1" and run["remaining_minutes"] == pytest.approx(15, abs=0.2) and run["last"] == "Reading the card"
        monkeypatch.setattr(ld, "HIVE", "http://127.0.0.1:1")
        ld.RUN["cur"] = base
        run = ld.status()["run"]
        assert "remaining_minutes" not in run and run["prompt"] is None
    finally:
        ld.RUN["cur"] = None


def test_the_last_line_is_the_last_thing_said_or_the_tool_in_use(ld, tmp_path):
    f = tmp_path / "log.jsonl"
    f.write_text("\n".join([json.dumps({"message": {"content": [{"type": "text", "text": "First"}]}}), "not json", json.dumps([1]),
                            json.dumps({"message": {"content": [{"type": "tool_use", "name": "Bash"}]}})]))
    assert ld.last_line(f) == "working: Bash"
    f.write_text(json.dumps({"message": {"content": [{"type": "text", "text": "  " + "x" * 300}]}}))
    assert ld.last_line(f) == "x" * 200
    assert ld.last_line(tmp_path / "missing") == ""


def test_the_apps_on_the_phone_page_say_whether_they_answer(ld, monkeypatch):
    monkeypatch.setattr(ld, "CC_INSTANCES", [{"id": "up", "url": "http://x", "api": ld.hive_base}, {"id": "down", "url": "http://y", "api": "http://127.0.0.1:1"}])
    assert [(i["id"], i["up"]) for i in ld.cc_instances()] == [("up", True), ("down", False)]
    assert [i["id"] for i in jcall(ld, "GET", "/api/status")[1]["instances"]] == ["up", "down"]


def test_a_bad_instances_setting_is_ignored(ld, monkeypatch):
    monkeypatch.setenv("LOOPD_INSTANCES", "{not json")
    sys.modules.pop("loopd", None)
    mod = importlib.import_module("loopd")
    assert mod.CC_INSTANCES == []
    monkeypatch.setenv("LOOPD_INSTANCES", json.dumps([{"id": "a", "url": "u"}, {"id": "no-url"}, "junk"]))
    sys.modules.pop("loopd", None)
    assert [i["id"] for i in importlib.import_module("loopd").CC_INSTANCES] == ["a"]


def test_backups_say_what_went_wrong_and_one_runs_at_a_time(ld, monkeypatch, tmp_path):
    bad = tmp_path / "bad-backup"
    bad.write_text("print('this is not json')\n")
    monkeypatch.setattr(ld, "BACKUP_CMD", str(bad))
    st = ld.backups_state()
    assert st["backups"] == [] and st["error"] and st["now_running"] is False
    ld.BACKUP["running"] = True
    try:
        assert jcall(ld, "POST", "/api/backup", {}) == (409, {"error": "a backup is already running"})
    finally:
        ld.BACKUP["running"] = False


# ── messages and the heartbeat, with urllib replaced ─────────────────────────────────────────────────────────────────────────────────

class _Resp:
    status = 200

    def read(self):
        return b"{}"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_notify_formats_ntfy_and_discord_and_records_a_channel_that_fails(ld, monkeypatch):
    got = []

    def fake_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req
        if "/api/events" in url:
            return _Resp()
        got.append(req)
        if "discord" in url:
            raise urllib.error.URLError("no route")
        return _Resp()
    monkeypatch.setattr(ld.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(ld, "NOTIFY_URL", "https://ntfy.example/topic")
    monkeypatch.setattr(ld, "DISCORD_URL", "https://discord.example/hook")
    ld._last_msg.clear()
    ld.notify("limit", "The loop hit its time limit and was stopped.")
    ntfy, disc = got
    assert ntfy.full_url == "https://ntfy.example/topic" and ntfy.data == b"The loop hit its time limit and was stopped."
    assert ntfy.get_header("Priority") == "high" and ntfy.get_header("Tags") == "warning" and ntfy.get_header("User-agent") == "total-recall-loopd/1"
    body = json.loads(disc.data)
    assert body["content"].startswith("**Total Recall, needs you**: ") and body["allowed_mentions"] == {"parse": []}
    failed = [a for a in audit_lines(ld) if a["action"] == "notify-failed"]
    assert failed and failed[0]["channel"] == "discord" and failed[0]["kind"] == "limit" and "no route" in failed[0]["error"]
    assert [a["channels"] for a in audit_lines(ld) if a["action"] == "notify"] == [["ntfy", "discord"]]


def test_with_no_channel_a_message_is_only_audited(ld, monkeypatch):
    monkeypatch.setattr(ld, "NOTIFY_URL", "")
    monkeypatch.setattr(ld, "DISCORD_URL", "")
    monkeypatch.setattr(ld, "send", lambda *a: pytest.fail("nothing is configured: nothing is sent"))
    ld.notify("finished", "done")
    assert audit_lines(ld)[-1]["channels"] == []


def test_the_heartbeat_pings_every_minute_and_shrugs_off_a_failure(ld, monkeypatch):
    class Done(Exception):
        pass
    pings, sleeps = [], []

    def fake_urlopen(url, timeout=None):
        pings.append(url)
        if len(pings) == 2:
            raise urllib.error.URLError("down")
        return _Resp()

    def fake_sleep(s):
        sleeps.append(s)
        if len(sleeps) == 3:
            raise Done
    monkeypatch.setattr(ld.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(ld, "HEARTBEAT_URL", "https://hc.example/ping/abc")
    monkeypatch.setattr(ld, "time", types.SimpleNamespace(sleep=fake_sleep, time=time.time, strftime=time.strftime))
    with pytest.raises(Done):
        ld.heartbeat_loop()
    assert pings == ["https://hc.example/ping/abc"] * 3 and sleeps == [60, 60, 60]


def test_the_background_loops_record_their_errors_and_keep_going(ld):
    class Done(Exception):
        pass
    for loop, tick, action in ((ld.away_loop, "away_tick", "away-error"), (ld.prompt_loop, "prompt_tick", "prompt-error")):
        n = []

        def fake_sleep(_):
            n.append(1)
            if len(n) == 2:
                raise Done

        def boom():
            raise RuntimeError("tick broke")
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(ld, tick, boom)
            mp.setattr(ld, "pickup_tick", boom)
            mp.setattr(ld, "time", types.SimpleNamespace(sleep=fake_sleep, time=time.time, strftime=time.strftime))
            with pytest.raises(Done):
                loop()
        errors = [a for a in audit_lines(ld) if a["action"] == action]
        assert len(errors) == 2 and errors[0]["error"] == "tick broke"
    assert len([a for a in audit_lines(ld) if a["action"] == "prompt-pickup-error"]) == 1


def test_pickup_does_nothing_when_prompts_are_off_or_none_are_requested(ld, monkeypatch):
    monkeypatch.setattr(ld, "PROMPTS", False)
    assert ld.pickup_tick() is None and not [s for s in Hive.seen if s[0] == "GET"]
    monkeypatch.setattr(ld, "PROMPTS", True)
    monkeypatch.setattr(ld, "hive", lambda *a, **k: {"results": [{"id": "x", "metadata": {"kind": "prompt", "prompt_state": "answered"}}]})
    ld.pickup_tick()
    assert not (ld.STATE / "prompt-cards.json").exists()


# ── away mode: when a window starts, and the breaker ─────────────────────────────────────────────────────────────────────────────────

def _away(ld, **kw):
    a = {"active": True, "until": time.time() + 3600, "window": 1, "projects": ["alpha", "beta"], "tier": "capable", "budget": 1,
         "windows": 0, "streak": 0, "closed": 0, "started": time.time(), "next_at": 0, **kw}
    ld.away_save(a)
    return a


def test_away_tick_starts_a_window_on_the_first_workable_project_and_rotates(ld, monkeypatch):
    monkeypatch.setattr(ld, "workable", lambda p, t: 1)
    _away(ld)
    ld.away_tick()
    a = ld.away_state()
    assert ld.RUN["cur"]["project"] == "alpha" and ld.RUN["cur"]["away"] is True
    assert a["note"] == "window 1 on alpha" and a["rot"] == 1 and a["next_at"] > time.time()
    a["next_at"] = 0
    ld.away_save(a)
    ld.away_tick()                                                   # a run is going: nothing new starts
    assert ld.away_state()["rot"] == 1


def test_away_tick_waits_for_a_pause_an_end_a_queued_prompt_the_next_slot_and_the_daily_limit(ld, monkeypatch):
    monkeypatch.setattr(ld, "workable", lambda p, t: 1)
    sent = []
    monkeypatch.setattr(ld, "notify", lambda k, t: sent.append(k))
    _away(ld)
    (ld.STATE / "paused").write_text("phone\n")
    ld.away_tick()
    assert ld.RUN["cur"] is None and "note" not in ld.away_state()
    (ld.STATE / "paused").unlink()

    _away(ld, until=time.time() - 1)
    ld.away_tick()
    assert ld.away_state()["active"] is False and ld.away_state()["ended"] == "the time you gave it ran out" and sent == ["away-end"]

    _away(ld)
    ld.save_prompt({"id": "q1", "state": "queued", "created": time.time()})
    ld.away_tick()
    assert ld.RUN["cur"] is None and "note" not in ld.away_state()
    ld.save_prompt({"id": "q1", "state": "cancelled", "created": time.time()})

    _away(ld, next_at=time.time() + 600)
    ld.away_tick()
    assert ld.RUN["cur"] is None and "note" not in ld.away_state()

    _away(ld)
    ld.add_minutes(ld.DAILY_MINUTES)
    ld.away_tick()
    a = ld.away_state()
    assert ld.RUN["cur"] is None and a["note"] == "daily limit reached; waiting for tomorrow" and a["next_at"] > time.time() + 800


def test_away_tick_says_when_nothing_is_workable_or_a_window_cannot_start(ld, monkeypatch):
    monkeypatch.setattr(ld, "workable", lambda p, t: 0)
    _away(ld)
    ld.away_tick()
    a = ld.away_state()
    assert a["note"] == "nothing workable in any project" and a["next_at"] > time.time() + 500
    monkeypatch.setattr(ld, "workable", lambda p, t: 1)
    monkeypatch.setattr(ld, "HIVE", "http://127.0.0.1:1")
    _away(ld)
    ld.away_tick()
    assert ld.away_state()["note"].startswith("could not start: the Hive did not start the timer")


def test_the_breaker_pauses_after_three_windows_that_closed_nothing_and_a_decision_resets_it(ld, monkeypatch):
    sent = []
    monkeypatch.setattr(ld, "notify", lambda k, t: sent.append((k, t)))
    ld.away_after({"closed": 0})                         # away mode is off: nothing is counted
    assert ld.away_state() == {"active": False}
    _away(ld)
    for meta in ({"closed": 0}, {"closed": 0}, {"closed": 0, "decisions_raised": 1}, {"closed": 2}, {"closed": 0}, {"closed": 0}):
        ld.away_after(meta)
    a = ld.away_state()
    assert a["active"] and a["streak"] == 2 and a["windows"] == 6 and a["closed"] == 2 and not sent
    ld.away_after({"closed": 0})
    a = ld.away_state()
    assert a["active"] is False and a["ended"] == "breaker: three runs closed nothing" and (ld.STATE / "paused").read_text() == "breaker\n"
    assert sent == [("breaker", "The loop paused itself: three runs in a row closed nothing.")]


# ── a restart: what was running when the service died is given back ──────────────────────────────────────────────────────────────────

def test_a_restart_marks_the_interrupted_run_gives_back_its_card_and_fails_a_running_prompt(ld, monkeypatch):
    d = ld.runs_dir() / "20260101T000000"
    d.mkdir(parents=True)
    ld.jwrite(d / "meta.json", {"id": "20260101T000000", "state": "running", "agent": "loopd-20260101T000000"})
    ld.save_prompt({"id": "p1", "state": "running", "card": "c-prompt", "created": time.time()})
    served = []

    class FakeServer:
        def __init__(self, addr, handler):
            if addr[0] == "10.255.255.1":
                raise OSError("cannot bind")
            self.server_address = addr
            served.append(addr)

        def serve_forever(self):
            return None
    monkeypatch.setattr(ld, "ThreadingHTTPServer", FakeServer)
    monkeypatch.setattr(ld, "away_loop", lambda: None)
    monkeypatch.setattr(ld, "prompt_loop", lambda: None)
    monkeypatch.setattr(ld, "watch_waiting", lambda: None)
    monkeypatch.setattr(ld, "heartbeat_loop", lambda: None)
    monkeypatch.setattr(ld, "NOTIFY_URL", "https://ntfy.example/t")
    monkeypatch.setattr(ld, "HEARTBEAT_URL", "https://hc.example/p")
    monkeypatch.setenv("LOOPD_BIND_EXTRA", "127.0.0.2, 10.255.255.1")
    ld.main()
    assert ld.jread(d / "meta.json", {})["state"] == "interrupted"
    releases = [s[1] for s in Hive.seen if s[0] == "POST" and "/release" in s[1]]
    assert releases == ["/api/tasks/c-held/release?agent=loopd-20260101T000000&reason=loopd+restarted"]
    p = ld.jread(ld.prompts_dir() / "p1.json", {})
    assert p["state"] == "failed" and p["why"] == "the loop service restarted while it ran"
    assert any(s[0] == "PATCH" and s[1] == "/api/tasks/c-prompt" and b"not finished" in s[2] for s in Hive.seen)
    assert ("127.0.0.2", ld.PORT) in served and ("127.0.0.1", ld.PORT) in served
    assert (ld.STATE / "token").exists()
