"""A board's own webhooks (board_hooks.py): a team connects its own tools without asking whoever runs the server.

Card 5cc44a36's Accept: a hook added through the board's API, a card change on that board reaches a local receiver signed with
that hook's secret, and a change on another board does not.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import board_hooks, people, webhooks  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402

OPERATOR = "operator-token-for-the-test"


class _Receiver:
    """A real HTTP receiver on 127.0.0.1: what it got, and what it answers."""

    def __init__(self):
        self.got: list[tuple[dict, bytes]] = []
        self.answer = 200
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.got.append(({k.lower(): v for k, v in self.headers.items()}, body))
                self.send_response(outer.answer)
                if outer.answer in (301, 302, 307):
                    self.send_header("Location", "http://127.0.0.1:1/elsewhere")
                self.end_headers()

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/hook"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture()
def org(tmp_path, monkeypatch):
    monkeypatch.setenv("HIVE_SECRET", OPERATOR)
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    monkeypatch.setenv("TR_BOARD_HOOKS", "0")          # the tests run the delivery pass themselves
    for k in ("HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN", "TR_WEBHOOK_ALLOW_PRIVATE"):
        monkeypatch.delenv(k, raising=False)
    db = str(tmp_path / "org.db")
    rx = _Receiver()
    with TestClient(make_hive_app(db)) as h:
        op = {"Authorization": f"Bearer {OPERATOR}"}
        for b in ("web-app", "payments-api"):
            assert h.post("/api/boards", json={"title": b, "name": b}, headers=op).status_code == 200
        _, maya = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=[], login="maya")
        _, raj = people.add_person(db, name="Raj", role=people.MAINTAINER, projects=[], login="raj")
        _, lee = people.add_person(db, name="Lee", role=people.MAINTAINER, projects=[], login="lee")
        assert h.post("/api/teams", json={"title": "Web", "boards": ["web-app"], "members": ["maya", "lee"], "leads": ["maya"]},
                      headers=op).status_code == 200
        assert h.post("/api/teams", json={"title": "Payments", "boards": ["payments-api"], "members": ["raj"]}, headers=op).status_code == 200
        yield {"h": h, "db": db, "op": op, "rx": rx, "monkeypatch": monkeypatch,
               "maya": {"Authorization": f"Bearer {maya}"}, "raj": {"Authorization": f"Bearer {raj}"},
               "lee": {"Authorization": f"Bearer {lee}"}}
    rx.close()


def _card(h, op, board, title="A card"):
    return h.post("/api/tasks", json={"title": title, "project": board, "description": "**Accept.** x"}, headers=op).json()["id"]


def test_a_teams_hook_gets_its_boards_changes_signed_with_its_own_secret_and_nothing_else(org):
    h, op, db, rx = org["h"], org["op"], org["db"], org["rx"]
    org["monkeypatch"].setenv("TR_WEBHOOK_ALLOW_PRIVATE", "1")        # the receiver is on this computer
    # Maya leads the web team: she adds a hook to her team's board herself, with her own token
    r = h.post("/api/boards/web-app/webhooks", json={"url": rx.url, "kinds": ["created", "status", "comment"]}, headers=org["maya"])
    assert r.status_code == 200, r.text
    hook = r.json()["webhook"]
    secret = hook["secret"]
    assert secret.startswith("whsec_") and hook["secret_hint"] == "…" + secret[-4:]
    # the secret is shown once: listing it again never shows it
    listed = h.get("/api/boards/web-app/webhooks", headers=org["maya"]).json()["webhooks"]
    assert [x["id"] for x in listed] == [hook["id"]] and "secret" not in listed[0]
    assert secret not in json.dumps(listed)

    mine = _card(h, op, "web-app", "Export button")
    theirs = _card(h, op, "payments-api", "Ledger rewrite (confidential)")
    h.patch(f"/api/tasks/{mine}", json={"status": "in-progress"}, headers=op)
    h.patch(f"/api/tasks/{theirs}", json={"status": "in-progress"}, headers=op)
    h.post(f"/api/tasks/{mine}/comments", json={"body": "on it", "author": "Maya"}, headers=op)

    sent = board_hooks.look(db)
    assert sent[hook["id"]] == 3
    kinds = [json.loads(body)["kind"] for _, body in rx.got]
    assert kinds == ["created", "status", "comment"]
    for head, body in rx.got:
        assert webhooks.verify(secret, body, head["x-tr-signature"])
        ev = json.loads(body)
        assert ev["project"] == "web-app" and ev["card"] == mine and ev["title"] == "Export button"
        assert head["x-tr-event"] == ev["kind"] and head["x-tr-delivery"] == str(ev["id"])
    assert "confidential" not in b"".join(body for _, body in rx.got).decode()
    # the next pass sends nothing again, and the deliveries are on the hook, newest first
    assert board_hooks.look(db)[hook["id"]] == 0 and len(rx.got) == 3
    rows = h.get("/api/boards/web-app/webhooks", headers=org["maya"]).json()["webhooks"][0]["deliveries"]
    assert [d["kind"] for d in rows] == ["comment", "status", "created"] and all(d["status"] == 200 for d in rows)


def test_who_may_set_up_a_boards_hooks(org):
    h = org["h"]
    org["monkeypatch"].setenv("TR_WEBHOOK_ALLOW_PRIVATE", "1")
    url = org["rx"].url
    # Lee is on the web team but does not lead it, and did not make the board
    assert h.post("/api/boards/web-app/webhooks", json={"url": url}, headers=org["lee"]).status_code == 403
    assert h.get("/api/boards/web-app/webhooks", headers=org["lee"]).status_code == 403
    # Raj does not see the web board at all: it is not there for him
    assert h.post("/api/boards/web-app/webhooks", json={"url": url}, headers=org["raj"]).status_code == 404
    # the operator (and an admin) may
    assert h.post("/api/boards/payments-api/webhooks", json={"url": url}, headers=org["op"]).status_code == 200


def test_a_hook_may_not_point_inside_the_servers_network(org):
    h = org["h"]
    for url in ("http://127.0.0.1:8000/api/tasks", "http://localhost/x", "http://10.0.0.5/x", "http://169.254.169.254/latest/meta-data",
                "http://[::1]/x", "ftp://example.com/x", "https://user:pw@example.com/x", "not a url"):
        r = h.post("/api/boards/web-app/webhooks", json={"url": url}, headers=org["maya"])
        assert r.status_code == 422, (url, r.text)
    # and a URL that was allowed when added is checked again before every delivery
    org["monkeypatch"].setenv("TR_WEBHOOK_ALLOW_PRIVATE", "1")
    hook = h.post("/api/boards/web-app/webhooks", json={"url": org["rx"].url}, headers=org["maya"]).json()["webhook"]
    org["monkeypatch"].delenv("TR_WEBHOOK_ALLOW_PRIVATE")
    _card(h, org["op"], "web-app")
    assert board_hooks.look(org["db"])[hook["id"]] == 0 and org["rx"].got == []
    row = h.get("/api/boards/web-app/webhooks", headers=org["maya"]).json()["webhooks"][0]
    assert row["failing"] == 1 and "private network" in row["deliveries"][0]["error"]


def test_a_redirect_is_an_answer_not_a_second_request(org):
    org["monkeypatch"].setenv("TR_WEBHOOK_ALLOW_PRIVATE", "1")
    org["rx"].answer = 302
    assert board_hooks.http_post(org["rx"].url, b"{}", {"Content-Type": "application/json"}) == 302
    assert len(org["rx"].got) == 1


def test_a_failing_hook_waits_then_catches_up_in_order_and_pause_and_remove_work(org):
    h, op, db, rx = org["h"], org["op"], org["db"], org["rx"]
    org["monkeypatch"].setenv("TR_WEBHOOK_ALLOW_PRIVATE", "1")
    hook = h.post("/api/boards/web-app/webhooks", json={"url": rx.url}, headers=org["maya"]).json()["webhook"]
    rx.answer = 500
    a = _card(h, op, "web-app", "first")
    _card(h, op, "web-app", "second")
    clock = [1000.0]
    assert board_hooks.look(db, now=lambda: clock[0])[hook["id"]] == 0
    assert len(rx.got) == 1                                            # it stopped at the first failure
    assert board_hooks.look(db, now=lambda: clock[0]) == {}            # and waits before trying again
    rx.answer, clock[0] = 200, clock[0] + 31
    assert board_hooks.look(db, now=lambda: clock[0])[hook["id"]] == 2
    assert [json.loads(b)["title"] for _, b in rx.got[1:]] == ["first", "second"]
    # paused: nothing goes out; resumed: what happened meanwhile does
    assert h.patch(f"/api/boards/web-app/webhooks/{hook['id']}", json={"paused": True}, headers=org["maya"]).json()["webhook"]["paused"]
    h.patch(f"/api/tasks/{a}", json={"status": "in-progress"}, headers=op)
    assert hook["id"] not in board_hooks.look(db, now=lambda: clock[0])
    h.patch(f"/api/boards/web-app/webhooks/{hook['id']}", json={"paused": False}, headers=org["maya"])
    assert board_hooks.look(db, now=lambda: clock[0])[hook["id"]] == 1
    # a test event, on request, shows in its deliveries
    t = h.post(f"/api/boards/web-app/webhooks/{hook['id']}/test", headers=org["maya"]).json()
    assert t["ok"] and json.loads(rx.got[-1][1])["kind"] == "test"
    # removed: gone, with its deliveries
    assert h.delete(f"/api/boards/web-app/webhooks/{hook['id']}", headers=org["maya"]).json()["ok"]
    assert h.get("/api/boards/web-app/webhooks", headers=org["maya"]).json()["webhooks"] == []
    assert h.delete(f"/api/boards/web-app/webhooks/{hook['id']}", headers=org["maya"]).status_code == 404


def test_a_new_hook_starts_now_and_never_floods_the_past(org):
    h, op, db, rx = org["h"], org["op"], org["db"], org["rx"]
    org["monkeypatch"].setenv("TR_WEBHOOK_ALLOW_PRIVATE", "1")
    for i in range(5):
        _card(h, op, "web-app", f"old {i}")
    hook = h.post("/api/boards/web-app/webhooks", json={"url": rx.url}, headers=org["maya"]).json()["webhook"]
    assert board_hooks.look(db)[hook["id"]] == 0 and rx.got == []
