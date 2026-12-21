"""People on a board: roles, personal links, project scoping, the People routes, and one-step prompts from the board."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from total_recall import people, prompt_sign

_spec = importlib.util.spec_from_file_location("memory_explorer_people", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

AWAY = {"X-Forwarded-For": "100.64.0.9"}     # reached through a proxy, nobody named: not the desk


@pytest.fixture()
def board(tmp_path, monkeypatch):
    for v in ("TR_BOARD_OWNERS", "TR_BOARD_GUEST_PROJECTS", "TR_BOARD_DESK_NAME", "TR_PROMPT_KEY"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("TR_PROMPT_KEY_FILE", str(tmp_path / "prompt.key"))
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    c = TestClient(me.make_app(path, None), follow_redirects=False)
    ids = {}
    for project in ("alpha", "beta"):
        r = c.post("/tasks", json={"title": f"A card in {project}", "project": project,
                                   "metadata": {"project": project, "kind": "decide", "options": [{"key": "a", "label": "First"}, {"key": "b", "label": "Second"}]}})
        assert r.status_code == 200, r.text
        ids[project] = r.json()["task_id"]
    return c, ids, path


def add(c, name, role, projects):
    r = c.post("/people", json={"name": name, "role": role, "projects": projects})
    assert r.status_code == 200, r.text
    link = r.json()["link"]
    assert "/join?t=" in link
    return r.json()["person"], link.split("t=", 1)[1]


def as_(token):
    return {**AWAY, "Authorization": f"Bearer {token}"}


# ── the host and the first person ─────────────────────────────────────────────────────────────────────────────────
def test_until_someone_is_added_everyone_is_the_admin_then_the_desk_still_is(board):
    c, ids, _ = board
    assert c.get("/whoami", headers=AWAY).json()["role"] == "admin"
    add(c, "Vic", "viewer", ["alpha"])
    assert c.get("/whoami").json()["role"] == "admin"                        # the desk: no proxy
    assert c.get("/whoami", headers=AWAY).json()["role"] == "guest"          # someone without a link, through the proxy
    assert c.get("/tasks", headers=AWAY).json()["tasks"] == []               # and no guest projects are set: sees nothing


def test_a_people_row_is_kept_with_only_a_hash_of_the_link(board):
    c, _, path = board
    _, token = add(c, "Vic", "viewer", ["alpha"])
    raw = sqlite3.connect(path).execute("SELECT token_hash FROM board_people").fetchone()[0]
    assert raw and token not in raw
    listed = c.get("/people").json()["people"]
    assert [p["name"] for p in listed] == ["Vic"] and "token_hash" not in listed[0] and listed[0]["has_link"]


# ── what each role may do ─────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("role,comment,decide_is,edit,delete,prompt,people_", [
    ("viewer", 403, 403, 403, 403, 403, 403),
    ("guest", 200, "suggestion", 403, 403, 403, 403),
    ("maintainer", 200, "decision", 200, 403, 403, 403),
    ("admin", 200, "decision", 200, 200, 503, 200),          # 503: a prompt needs the loop service's key, which is not made here
])
def test_the_role_matrix(board, role, comment, decide_is, edit, delete, prompt, people_):
    c, ids, _ = board
    _, tok = add(c, "Pat", role, ["alpha"])
    card = ids["alpha"]
    assert c.get("/tasks", headers=as_(tok)).status_code == 200
    assert c.post(f"/tasks/{card}/comments", headers=as_(tok), json={"body": "hi"}).status_code == comment
    r = c.post(f"/tasks/{card}/decide", headers=as_(tok), json={"choice": "a"})
    if decide_is == 403:
        assert r.status_code == 403 and "People page" in r.json()["error"]
    else:
        assert r.status_code == 200 and (("decision" in r.json()) if decide_is == "decision" else r.json().get("suggested") is True), r.text
    assert c.patch(f"/tasks/{card}", headers=as_(tok), json={"priority": 3}).status_code == edit
    assert c.post("/prompts", headers=as_(tok), json={"text": "hello", "project": "alpha"}).status_code == prompt
    assert c.get("/people", headers=as_(tok)).status_code == people_
    assert c.delete(f"/tasks/{card}", headers=as_(tok)).status_code == delete


def test_only_the_admin_reaches_the_memory_store(board):
    c, _, _ = board
    _, tok = add(c, "Mo", "maintainer", None)
    assert c.get("/api/stats", headers=as_(tok)).status_code == 403
    r = c.get("/", headers=as_(tok))
    assert r.status_code == 303 and r.headers["location"] == "/board"


def test_whoami_lists_what_the_role_may_do(board):
    c, _, _ = board
    _, tok = add(c, "Gil", "guest", ["alpha"])
    me_ = c.get("/whoami", headers=as_(tok)).json()
    assert (me_["name"], me_["role"], me_["projects"], me_["can"]) == ("Gil", "guest", ["alpha"], ["comment", "read", "suggest"])


# ── which projects a person sees ──────────────────────────────────────────────────────────────────────────────────
def test_a_person_sees_only_their_projects(board):
    c, ids, _ = board
    _, tok = add(c, "Mia", "maintainer", ["alpha"])
    assert [t["metadata"]["project"] for t in c.get("/tasks", headers=as_(tok)).json()["tasks"]] == ["alpha"]
    assert [p["name"] for p in c.get("/tasks/projects", headers=as_(tok)).json()["projects"]] == ["alpha"]
    assert c.get(f"/tasks/{ids['beta']}/comments", headers=as_(tok)).status_code == 404
    assert c.patch(f"/tasks/{ids['beta']}", headers=as_(tok), json={"priority": 1}).status_code == 404
    assert c.patch(f"/tasks/{ids['alpha']}", headers=as_(tok), json={"metadata": {"project": "beta"}}).status_code == 403
    assert c.post("/tasks", headers=as_(tok), json={"title": "sneak", "project": "beta"}).status_code == 403
    assert {i["project"] for i in c.get("/inbox", headers=as_(tok)).json()["items"]} == {"alpha"}
    assert c.get("/inbox?project=beta", headers=as_(tok)).status_code == 404
    assert c.get("/nightshift", headers=as_(tok)).status_code == 404
    assert c.get("/insights", headers=as_(tok)).status_code == 422
    assert c.get("/insights?project=alpha", headers=as_(tok)).status_code == 200


def test_a_person_with_two_projects_gets_one_inbox_with_both(board):
    c, _, _ = board
    _, tok = add(c, "Two", "viewer", ["alpha", "beta"])
    ib = c.get("/inbox", headers=as_(tok)).json()
    assert {i["project"] for i in ib["items"]} == {"alpha", "beta"} and ib["counts"]["decide"] == 2


# ── personal links ────────────────────────────────────────────────────────────────────────────────────────────────
def test_a_link_signs_in_with_a_cookie_and_a_new_link_stops_the_old_one(board):
    c, ids, _ = board
    person, tok = add(c, "Lee", "guest", ["alpha"])
    r = c.get(f"/join?t={tok}", headers=AWAY)
    assert r.status_code == 303 and r.headers["location"] == "/board"
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(f"tr_person={tok}") and "HttpOnly" in cookie and "SameSite=Lax" in cookie
    c.cookies.clear()                                            # the test client keeps cookies; the host has none
    assert c.get("/whoami", headers={**AWAY, "Cookie": f"tr_person={tok}"}).json()["name"] == "Lee"
    new = c.post(f"/people/{person['login']}/link").json()["link"].split("t=", 1)[1]
    assert c.get(f"/join?t={tok}", headers=AWAY).status_code == 403
    assert c.get("/whoami", headers=as_(tok)).json()["role"] == "guest" and c.get("/whoami", headers=as_(tok)).json()["name"] != "Lee"
    assert c.get("/whoami", headers=as_(new)).json()["name"] == "Lee"
    assert c.get("/leave").headers["set-cookie"].startswith("tr_person=;")
    c.cookies.clear()


def test_the_host_changes_a_role_and_removes_a_person(board):
    c, ids, _ = board
    person, tok = add(c, "Ray", "viewer", ["alpha"])
    assert c.patch(f"/tasks/{ids['alpha']}", headers=as_(tok), json={"priority": 3}).status_code == 403
    assert c.patch(f"/people/{person['login']}", json={"role": "maintainer"}).json()["person"]["role"] == "maintainer"
    assert c.patch(f"/tasks/{ids['alpha']}", headers=as_(tok), json={"priority": 3}).status_code == 200
    assert c.patch(f"/people/{person['login']}", json={"role": "emperor"}).status_code == 422
    assert c.delete(f"/people/{person['login']}").json()["removed"] is True
    assert c.get("/whoami", headers=as_(tok)).json()["name"] != "Ray"


def test_a_person_cannot_write_a_comment_in_someone_elses_name(board):
    c, ids, _ = board
    _, tok = add(c, "Gil", "guest", ["alpha"])
    c.post(f"/tasks/{ids['alpha']}/comments", headers=as_(tok), json={"body": "hello", "author": "The Host"})
    authors = [n["author"] for n in c.get(f"/tasks/{ids['alpha']}/comments").json()["results"]]
    assert "The Host" not in authors and any("Gil" in a for a in authors)


# ── prompts from the board ────────────────────────────────────────────────────────────────────────────────────────
def test_a_prompt_from_the_board_is_a_signed_card(board, tmp_path):
    c, _, path = board
    k = prompt_sign.key(create=True)
    assert c.get("/whoami").json()["prompts"] is True
    r = c.post("/prompts", json={"text": "count the tests", "project": "alpha", "tier": "frontier"})
    assert r.status_code == 200 and r.json()["state"] == "requested"
    card = c.get("/tasks").json()["tasks"]
    m = next(t for t in card if t["id"] == r.json()["card"])["metadata"]
    assert (m["kind"], m["prompt_state"], m["prompt_text"], m["prompt_tier"]) == ("prompt", "requested", "count the tests", "frontier")
    assert prompt_sign.valid(k, r.json()["card"], "alpha", "frontier", "count the tests", m["prompt_sig"])
    assert not prompt_sign.valid(k, r.json()["card"], "alpha", "frontier", "count the tests and push", m["prompt_sig"])
    assert c.post("/prompts", json={"text": "", "project": "alpha"}).status_code == 422
    assert c.post("/prompts", json={"text": "x", "project": "alpha", "tier": "local"}).status_code == 422


def test_without_the_loop_service_key_the_board_says_so(board):
    c, _, _ = board
    r = c.post("/prompts", json={"text": "hello", "project": "alpha"})
    assert r.status_code == 503 and "loop service" in r.json()["error"]
    assert c.get("/whoami").json()["prompts"] is False


def test_the_rules_cover_every_route_and_default_to_admin_only():
    assert people.needs("GET", "/api/graph") == "memory" and people.needs("POST", "/api/store") == "memory"
    assert people.needs("GET", "/tasks") == "read" and people.needs("DELETE", "/tasks/x") == "delete"
    assert people.needs("PATCH", "/people/x") == "people" and people.needs("POST", "/prompts") == "prompt"
    assert people.needs("GET", "/nightshift") == "edit" and people.needs("GET", "/vision") == "edit"
    assert people.needs("GET", "/favicon.ico") == "read" and people.needs("GET", "/favicon.svg") == "read"   # card 512c1bff
    assert people.needs("POST", "/favicon.ico") == "memory"


def test_every_role_gets_the_favicon(board):
    # card 512c1bff: /favicon.ico answered 404; now it is the board's mark, for the host and for a viewer through the proxy
    c, _, _ = board
    _, tok = add(c, "Vic", "viewer", ["alpha"])
    for path in ("/favicon.ico", "/favicon.svg"):
        for headers in ({}, as_(tok)):
            r = c.get(path, headers=headers)
            assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml") and "<svg" in r.text


def test_a_page_on_another_site_cannot_post_to_the_board(board):
    c, ids, _ = board
    evil = {"Origin": "https://evil.example", "Content-Type": "text/plain"}
    assert c.post("/prompts", headers=evil, content='{"text": "x", "project": "alpha"}').status_code == 403
    assert c.post(f"/tasks/{ids['alpha']}/comments", headers={"Sec-Fetch-Site": "cross-site"}, json={"body": "x"}).status_code == 403
    assert c.post(f"/tasks/{ids['alpha']}/comments", headers={"Origin": "http://testserver"}, json={"body": "x"}).status_code == 200


def test_the_hive_lets_only_local_pages_call_it_unless_told(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient as FastClient

    from total_recall.hive_server import make_hive_app
    monkeypatch.delenv("HIVE_CORS_ORIGINS", raising=False)
    with FastClient(make_hive_app(str(tmp_path / "h.db"))) as c:
        ok = c.get("/health", headers={"Origin": "http://localhost:5210"})
        bad = c.get("/health", headers={"Origin": "https://evil.example"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5210"
    assert "access-control-allow-origin" not in bad.headers
    monkeypatch.setenv("HIVE_CORS_ORIGINS", "https://board.example")
    with FastClient(make_hive_app(str(tmp_path / "h2.db"))) as c:
        assert c.get("/health", headers={"Origin": "https://board.example"}).headers.get("access-control-allow-origin") == "https://board.example"


# ── the loop and backups, through the board, for admins ──────────────────────────────────────────────────────────
@pytest.fixture()
def stub_loopd(monkeypatch):
    import json as _json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _reply(self, obj, code=200):
            d = _json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(d)))
            self.end_headers()
            self.wfile.write(d)

        def do_GET(self):
            seen.append(("GET", self.path, self.headers.get("Authorization")))
            if self.headers.get("Authorization") != "Bearer loop-token":
                return self._reply({"error": "token needed"}, 401)
            if self.path == "/api/status":
                return self._reply({"running": False, "paused": False, "projects": ["alpha"], "secret_field": "x", "away": {"active": False}})
            if self.path == "/api/backups":
                return self._reply({"keep": 5, "weeks": 2, "backups": [{"name": "hive-1", "weekly": True}]})
            self._reply({}, 404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            seen.append(("POST", self.path, _json.loads(self.rfile.read(n) or b"{}")))
            self._reply({"ok": True})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("TR_LOOPD_URL", f"http://127.0.0.1:{srv.server_address[1]}")
    monkeypatch.setenv("TR_LOOPD_TOKEN", "loop-token")
    yield seen
    srv.shutdown()


def test_the_admin_sees_and_drives_the_loop_from_the_board(board, stub_loopd):
    c, _, _ = board
    st = c.get("/loop").json()
    assert st["configured"] is True and st["projects"] == ["alpha"] and "secret_field" not in st
    assert c.post("/loop/away", json={"on": True, "hours": 0, "projects": ["alpha"]}).status_code == 200
    assert ("POST", "/api/away", {"on": True, "hours": 0, "projects": ["alpha"]}) in stub_loopd
    assert c.post("/loop/rm-rf", json={}).status_code == 404
    assert c.get("/backups").json()["backups"][0]["name"] == "hive-1"
    assert c.post("/backups").status_code == 200 and ("POST", "/api/backup", {}) in stub_loopd


def test_only_admins_reach_the_loop_and_backups(board, stub_loopd):
    c, _, _ = board
    _, tok = add(c, "Mo", "maintainer", None)
    for method, path in (("GET", "/loop"), ("POST", "/loop/start"), ("GET", "/backups"), ("POST", "/backups")):
        assert c.request(method, path, headers=as_(tok)).status_code == 403, path


def test_without_the_loop_service_the_board_says_how_to_connect_it(board, monkeypatch):
    c, _, _ = board
    monkeypatch.delenv("TR_LOOPD_URL", raising=False)
    r = c.get("/loop")
    assert r.status_code == 503 and r.json()["configured"] is False and "TR_LOOPD_URL" in r.json()["error"]


def test_an_invite_link_uses_the_public_address_when_one_is_set(board, monkeypatch):
    c, _, _ = board
    assert c.post("/people", json={"name": "A", "role": "viewer", "projects": ["alpha"]}).json()["link"].startswith("http://testserver/join?t=")
    monkeypatch.setenv("TR_BOARD_PUBLIC_URL", "https://board.example.ts.net:8443/")
    assert c.post("/people", json={"name": "B", "role": "viewer", "projects": ["alpha"]}).json()["link"].startswith("https://board.example.ts.net:8443/join?t=")


def test_the_people_page_warns_when_anyone_who_reaches_the_board_is_an_admin(board, monkeypatch):
    """Card c1ae3ca6: off server mode, a board that listens on a network address makes every direct caller the host."""
    c, _, _ = board
    monkeypatch.delenv("TR_SERVER_MODE", raising=False)
    monkeypatch.setenv("TR_BOARD_BIND", "127.0.0.1")
    assert c.get("/people").json()["open_door"] is None, "on this computer only: no warning"
    monkeypatch.setenv("TR_BOARD_BIND", "0.0.0.0")
    warn = c.get("/people").json()["open_door"]
    assert warn and "0.0.0.0" in warn and "TR_SERVER_MODE=1" in warn
    assert people.open_door({"TR_SERVER_MODE": "1"}, "0.0.0.0") is None, "server mode: a caller with no name is nobody"
    assert people.open_door({}, "::1") is None and people.open_door({}, "192.168.1.20")


def test_you_name_yourself_once_and_the_board_uses_it(board):
    """Card 3595e1de: Settings > You has a Name field. The host's name is a board setting; a person renames their own row."""
    c, _, path = board
    assert c.get("/whoami").json()["name"] == "Owner"
    r = c.put("/whoami/name", json={"name": "Sam Rivera"})
    assert r.status_code == 200 and c.get("/whoami").json()["name"] == "Sam Rivera", "the host's name is saved for the board"
    assert c.put("/whoami/name", json={"name": "   "}).status_code == 422
    _, maya = add(c, "Maya", "viewer", ["alpha"])
    r = c.put("/whoami/name", json={"name": "Maya K"}, headers=as_(maya))
    assert r.status_code == 200 and c.get("/whoami", headers=as_(maya)).json()["name"] == "Maya K", "even a viewer names themself"
    assert [p["name"] for p in people.list_people(path) if p["name"].startswith("Maya")] == ["Maya K"]
    stranger = c.put("/whoami/name", json={"name": "Eve"}, headers=AWAY)
    assert stranger.status_code in (403, 409), "someone with no row and not the host names nobody"


def test_connect_your_agent_knows_the_hive_without_a_variable(board, monkeypatch):
    """Card 0a6d8dfb: the board served by the Hive gives its own address; a board on its own uses --hive / TR_HIVE_PUBLIC_URL."""
    c, _, _ = board
    _, maya = add(c, "Maya", "maintainer", ["alpha"])
    monkeypatch.delenv("TR_HIVE_PUBLIC_URL", raising=False)
    monkeypatch.setattr(me, "HIVE_IS_HERE", False)
    got = c.get("/whoami/agent", headers=as_(maya)).json()
    assert got["hive"] is None and "mcp" not in got, "a board on its own cannot guess how others reach the Hive"
    monkeypatch.setattr(me, "HIVE_IS_HERE", True)
    got = c.get("/whoami/agent", headers=as_(maya)).json()
    assert got["hive"] == "http://testserver" and "HIVE=http://testserver" in got["mcp"], "inside the Hive: this address"
    monkeypatch.setenv("TR_HIVE_PUBLIC_URL", "https://box.example.ts.net:8000/")
    assert c.get("/whoami/agent", headers=as_(maya)).json()["hive"] == "https://box.example.ts.net:8000", "the host's word wins"


def test_a_move_on_the_board_is_credited_to_the_person_and_a_wrong_url_is_a_404(board):
    """b3187e62: a move and an upload carry the person's name, not '(board)'. A path no route serves is 'not found', never
    'your role does not allow that' (which sent agents to the People page over a typo)."""
    c, ids, _ = board
    r = c.post("/tasks", json={"title": "Work card", "project": "alpha"})
    work = r.json()["task_id"]
    _, tok = add(c, "Maya", "maintainer", ["alpha"])
    h = {**as_(tok), "X-Editor": "board"}
    assert c.patch(f"/tasks/{work}", headers=h, json={"status": "in-progress"}).status_code == 200
    events = c.get(f"/tasks/{work}/comments", headers=h).json()["results"]
    moved = [e for e in events if "Moved to **in-progress**" in e["body"]]
    assert moved and moved[-1]["author"] == "Maya"
    att = c.post(f"/tasks/{work}/attachments?name=shot.png", headers=h, content=b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    assert att.status_code == 200 and att.json()["added_by"] == "Maya"
    for path in ("/tasks/nope/really", "/api/nope", "/nothing"):
        r = c.get(path, headers=as_(tok))
        assert r.status_code == 404 and "/api/tasks" in r.json()["error"], path
    assert c.get("/api/stats", headers=as_(tok)).status_code == 403, "a real route of the host's stays a refusal"
