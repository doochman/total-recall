"""Whose AI wrote it, and who holds it (who.py): the person comes from the token, never from what a caller claims."""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import board_settings, people, task_ops, who  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import memory_explorer as me  # noqa: E402

OPERATOR = "operator-token-for-the-test"
OPUS = {"X-TR-Agent": "claude-opus-5-6"}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HIVE_SECRET", OPERATOR)
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    for k in ("HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN", "TR_BOARD_OWNERS", "TR_BOARD_DESK_NAME"):
        monkeypatch.delenv(k, raising=False)
    db = str(tmp_path / "who.db")
    ada_row, ada = people.add_person(db, name="Ada", role=people.MAINTAINER, projects=["web"])
    _, sam = people.add_person(db, name="Sam", role=people.MAINTAINER, projects=["web"], login="sam@example.org")
    _, root = people.add_person(db, name="Root", role=people.ADMIN, projects="*")
    with TestClient(make_hive_app(db)) as h:
        class E:
            pass
        e = E()
        e.h, e.db, e.login = h, db, ada_row["login"]
        e.op, e.ada, e.sam, e.root = ({"Authorization": f"Bearer {t}"} for t in (OPERATOR, ada, sam, root))
        e.new = lambda headers, title="A card", **meta: h.post("/api/tasks", json={"title": title, "project": "web", "metadata": meta}, headers=headers).json()
        e.get = lambda i: h.get(f"/api/tasks/{i}", headers=e.op).json()
        e.notes = lambda i: h.get(f"/api/tasks/{i}/comments", headers=e.op).json()["results"]
        yield e


@pytest.fixture()
def board(env, monkeypatch):
    monkeypatch.setattr(me, "_db_path_global", env.db)
    with TestClient(me.make_app(env.db), follow_redirects=False) as b:
        yield b


# ── nobody signs as somebody else ───────────────────────────────────────────────────────────────────────────────────────
def test_the_person_comes_from_the_token_and_the_ai_from_the_caller(env):
    made = env.new({**env.ada, **OPUS})["who"]["made"]
    assert made["text"] == "Ada's AI (Opus 5.6)" and made["basis"] == "signed-in" and (made["person"], made["ai"]) == ("Ada", "Opus 5.6")


def test_a_personal_token_cannot_name_another_person_anywhere(env):
    lie = {**env.ada, **OPUS, "X-TR-Person": "Sam"}
    t = env.new(lie, created_by="claude (Sam)", who={"made": {"person": "Sam"}}, made_by="Sam")
    i = t["id"]
    assert env.get(i)["who"]["made"]["person"] == "Ada"
    assert t["metadata"]["created_by"] == "claude (Sam) (Ada)"                # the old name on the card is signed too
    env.h.post(f"/api/tasks/{i}/comments", json={"body": "hi", "author": "Sam", "kind": "evidence", "who": {"person": "Sam"}}, headers=lie)
    env.h.patch(f"/api/tasks/{i}", json={"title": "Another title"}, headers=lie)
    env.h.post(f"/api/tasks/{i}/claim?agent=claude%20(Sam)", headers=lie)
    held = env.get(i)["who"]["held"]
    assert held["person"] == "Ada" and held["basis"] == "signed-in"
    env.h.post(f"/api/tasks/{i}/handoff", json={"summary": "done", "by": "Sam"}, headers=lie)
    assert {n["who"]["person"] for n in env.notes(i)} == {"Ada"}
    evidence = next(n for n in env.notes(i) if n["kind"] == "evidence")
    assert evidence["author"] == "Sam (Ada)" and evidence["who"]["text"] == "Ada's AI (Opus 5.6)"
    events = env.h.get(f"/api/events?card={i}", headers=env.op).json()["events"]
    assert {e["who"].get("person") for e in events} == {"Ada"}


def test_a_signed_in_person_on_the_board_cannot_name_another(env, board):
    r = board.post("/tasks", json={"title": "By hand", "project": "web", "metadata": {"created_by": "Sam"}},
                   headers={**env.ada, "X-TR-Person": "Sam", "X-Editor": "board"})
    t = env.get(r.json()["task_id"])
    assert t["who"]["made"]["person"] == "Ada" and t["metadata"]["created_by"] == "Ada"
    board.post(f"/tasks/{t['id']}/comments", json={"body": "x", "author": "Sam"}, headers=env.ada)
    assert env.notes(t["id"])[-1]["who"]["person"] == "Ada"


def test_the_shared_token_may_state_a_person_and_it_reads_stated(env):
    m = env.new({**env.op, **OPUS, "X-TR-Person": "sam@example.org"})["who"]["made"]
    assert m["person"] == "Sam" and m["basis"] == "stated" and "not signed in" in m["how"]
    nobody = env.new({**env.op, "X-TR-Person": "someone@example.org"})["who"]["made"]
    assert nobody == {"text": "not recorded", "how": "nobody said which person"}                # an email is never written on a card


def test_the_shared_token_cannot_pass_a_typed_name_off_as_signed(env):
    """Before this record "claude (Ada)" was written by the server for Ada's own token; now anyone may type it, and it proves nothing."""
    t = env.new(env.op, created_by="claude-opus-5-6 (Ada)")
    assert t["who"]["made"].get("person") is None and "Ada" not in t["who"]["made"]["text"]
    env.h.patch(f"/api/tasks/{t['id']}", json={"status": "in-progress", "metadata": {"claimed_by": "claude (Ada)", "claimed_at": time.time(),
                "lease_expires": time.time() + 900}}, headers=env.op)
    assert env.get(t["id"])["who"]["held"].get("person") is None
    c = env.h.post(f"/api/tasks/{t['id']}/comments", json={"body": "x", "author": "claude (Ada)"}, headers=env.op)
    line = env.notes(t["id"])[-1]["who"]
    assert c.status_code == 200 and line.get("person") is None and line["signed"] == "claude (Ada)"


def test_a_name_taken_by_another_person_is_refused(env, board):
    r = board.put("/whoami/name", json={"name": "sam"}, headers=env.ada)
    assert r.status_code == 409 and "somebody else" in r.json()["error"]
    assert board.put("/whoami/name", json={"name": "Ada L"}, headers=env.ada).status_code == 200
    t = env.new({**env.ada, **OPUS})
    assert t["who"]["made"]["person"] == "Ada L"


def test_a_renamed_person_and_a_login_that_moved_keep_their_cards(env):
    t = env.new({**env.ada, **OPUS})
    people.update_person(env.db, env.login, name="Ada Two")
    assert env.get(t["id"])["who"]["made"]["person"] == "Ada Two"
    conn = sqlite3.connect(env.db)
    conn.execute("CREATE TABLE IF NOT EXISTS board_people_moves (old_login TEXT PRIMARY KEY, new_login TEXT, at REAL, via TEXT)")
    conn.execute("UPDATE board_people SET login = 'ada@example.org', name = 'Ada Three' WHERE login = ?", (env.login,))
    conn.execute("INSERT INTO board_people_moves VALUES (?, 'ada@example.org', 0, 'email')", (env.login,))
    conn.commit()
    assert env.get(t["id"])["who"]["made"]["person"] == "Ada Three"
    assert "example.org" not in json.dumps(env.get(t["id"])["who"])


def test_the_work_mcp_over_http_records_the_same(env):
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    assert env.h.post("/mcp/work", json=msg, headers=env.ada).status_code == 200
    from total_recall import work_mcp
    tok = work_mcp._REMOTE.set(True)
    said = work_mcp._SAID.set({"X-TR-Person": "Sam", "X-TR-AI": "claude-sonnet-5-6"})
    try:
        assert work_mcp._identity() == {"X-TR-Person": "Sam", "X-TR-AI": "claude-sonnet-5-6"}
    finally:
        work_mcp._REMOTE.reset(tok)
        work_mcp._SAID.reset(said)


# ── old cards say what their record proves ──────────────────────────────────────────────────────────────────────────────
def old_card(db, created_by=None, **meta):
    conn = sqlite3.connect(db)                       # no request: as a card written before this record
    try:
        return task_ops.add(conn, "Old", "", 10, {"project": "web", **({"created_by": created_by} if created_by else {}), **meta})
    finally:
        conn.close()


@pytest.mark.parametrize("by, text, basis", [
    ("claude-opus-5-5 (Ada)", "Ada's AI (Opus 5.5)", "old-record"), ("agent (Ada)", "Ada, AI not named", "old-record"), ("Ada", "Ada", "old-record"),
    ("claude (Zoe)", "AI (Claude), person not recorded", None), ("claude-sonnet-5-5", "AI (Sonnet 5.5), person not recorded", None),
    ("agent", "not recorded", None), (None, "not recorded", None), ("trello-sync", "Import: Trello", None),
    ("board", "On the board, person not recorded", None), ("loopd", "The loop service", None)])
def test_an_old_card_never_gets_a_guess(env, by, text, basis):
    m = env.get(old_card(env.db, by))["who"]["made"]
    assert m["text"] == text and m.get("basis") == basis


# ── who holds it ────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_the_four_states_of_a_card_in_progress(env):
    now = time.time()
    def state(**meta):
        i = old_card(env.db)
        env.h.patch(f"/api/tasks/{i}", json={"status": "in-progress", "metadata": meta}, headers=env.op)
        return env.get(i)["who"]["held"]
    assert state() == {"state": "nobody", "text": "In progress, nobody holds it"}
    assert state(claimed_by="bot", claimed_at=now, lease_expires=now + 60)["state"] == "held"
    over = state(claimed_by="bot", claimed_at=now - 90, lease_expires=now - 60)
    assert over["state"] == "ran-out" and "Free to take" in over["text"]
    assert state(claimed_by="bot", claimed_at=now)["state"] == "no-end"
    assert "held" not in env.get(old_card(env.db))["who"]
    got = env.h.get("/api/who?project=web", headers=env.op).json()
    assert got["holds"] == {"held": 1, "ran-out": 1, "no-end": 1, "nobody": 1} and got["cards"] == 5


def test_a_lease_that_ran_out_is_not_the_next_claimer_s_doing(env):
    a, b = env.new(env.op, "One"), env.new(env.op, "Two")
    env.h.post(f"/api/tasks/{a['id']}/claim?agent=x&lease_seconds=0.01", headers={**env.ada, **OPUS})
    time.sleep(0.05)
    env.h.post(f"/api/tasks/{b['id']}/claim?agent=y", headers={**env.sam, **OPUS})
    ledger = env.h.get(f"/api/events?card={a['id']}", headers=env.op).json()["events"]
    ran_out = [e for e in ledger if e["kind"] == "lease_expired"]
    assert ran_out and ran_out[0]["who"].get("person") != "Sam"
    assert "held" not in env.get(a["id"])["who"]


def test_an_agent_is_refused_a_card_somebody_else_holds(env):
    i = env.new({**env.ada, **OPUS})["id"]
    env.h.post(f"/api/tasks/{i}/claim?agent=claude-opus-5-6", headers={**env.ada, **OPUS})
    patch = lambda headers, body={"priority": 3}: env.h.patch(f"/api/tasks/{i}", json=body, headers=headers)  # noqa: E731
    theirs = patch({**env.sam, "X-TR-Agent": "claude-sonnet-5-6"})
    assert theirs.status_code == 409 and "held by claude-opus-5-6 (Ada)" in theirs.json()["detail"]
    assert patch({**env.op, "X-TR-Agent": "claude-sonnet-5-6"}).status_code == 409
    assert env.h.post(f"/api/tasks/{i}/handoff", json={"summary": "x"}, headers=env.sam).status_code == 409
    assert env.h.post(f"/api/tasks/{i}/comments", json={"body": "evidence is welcome"}, headers=env.sam).status_code == 200
    assert "warning" not in patch({**env.ada, **OPUS}).json()                                  # the holder
    assert "another of your own agents" in patch({**env.ada, "X-TR-Agent": "claude-sonnet-5-6"}).json()["warning"]
    assert "say so" in patch(env.op).json()["warning"]                                          # said nothing: may be the holder
    assert patch({**env.op, "X-TR-Agent": "pr-sync"}).status_code == 200                        # a merge already happened
    r = patch({**env.sam, "X-TR-Agent": "claude-sonnet-5-6", "X-TR-Anyway": "it blocks the release"})
    assert r.status_code == 200 and any("it blocks the release" in n["body"] and n["who"]["person"] == "Sam" for n in env.notes(i))


def test_a_person_at_the_board_edits_a_held_card(env, board):
    i = env.new({**env.ada, **OPUS})["id"]
    env.h.post(f"/api/tasks/{i}/claim?agent=claude-opus-5-6", headers={**env.ada, **OPUS})
    assert board.patch(f"/tasks/{i}", json={"priority": 4}, headers=env.sam).status_code == 200


def test_the_holder_or_an_admin_lets_go_and_nobody_else(env, board):
    def take():
        i = env.new({**env.ada, **OPUS})["id"]
        env.h.post(f"/api/tasks/{i}/claim?agent=claude-opus-5-6", headers={**env.ada, **OPUS})
        return i
    i = take()
    assert env.h.post(f"/api/tasks/{i}/let-go", headers=env.sam).status_code == 403
    assert board.post(f"/tasks/{i}/let-go", json={}, headers=env.sam).status_code == 403
    assert board.post(f"/tasks/{i}/let-go", json={}, headers=env.ada).status_code == 200
    t = env.get(i)
    assert t["status"] == "todo" and "held" not in t["who"] and "claimed_by" not in t["metadata"] and "released" not in t["metadata"]
    assert env.h.post(f"/api/tasks/{take()}/let-go?reason=away", headers={**env.ada, "X-TR-Agent": "other"}).status_code == 200
    assert env.h.post(f"/api/tasks/{take()}/let-go", headers=env.root).status_code == 200
    assert env.h.post(f"/api/tasks/{i}/let-go", headers=env.op).status_code == 409             # nobody holds it now


def test_the_board_says_which_are_mine(env, board):
    env.new({**env.ada, **OPUS}, "Hers")
    env.new({**env.sam, **OPUS}, "His")
    cards = {t["title"]: t["who"]["made"] for t in board.get("/tasks", headers=env.ada).json()["tasks"]}
    assert cards["Hers"].get("mine") is True and "mine" not in cards["His"]


def test_the_desk_and_a_script_at_the_desk_are_told_apart(tmp_path, monkeypatch):
    monkeypatch.delenv("TR_SERVER_MODE", raising=False)
    db = str(tmp_path / "desk.db")
    board_settings.put(db, "desk_name", "Ada", "t")
    monkeypatch.setattr(me, "_db_path_global", db)
    from total_recall.store import MemoryStore
    MemoryStore(db).close()
    with TestClient(me.make_app(db)) as b:
        for title, h in (("hand", {"X-Editor": "board"}), ("tool", {"X-Editor": "claude-opus-5-6"})):
            b.post("/tasks", json={"title": title, "project": "web"}, headers=h)
        w = {t["title"]: t["who"]["made"] for t in b.get("/tasks").json()["tasks"]}
    assert w["hand"]["text"] == "Ada" and w["hand"]["basis"] == "desk"
    assert w["tool"]["text"] == "AI (Opus 5.6), person not recorded"


def test_ai_names():
    for raw, name in (("claude-opus-5-6", "Opus 5.6"), ("claude-opus-5-6[1m]", "Opus 5.6"), ("claude-sonnet-5", "Sonnet 5"), ("claude-haiku-5-5-20260101", "Haiku 5.5"),
                      ("claude-opus", "Opus"), ("claude-code", "Claude Code"), ("gpt-x", "gpt-x"), ("agent", ""), ("api", ""), ("trello-sync", "")):
        assert who.ai_name(raw) == name, raw
