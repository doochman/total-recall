"""The work MCP over real JSON-RPC on stdio, against a throwaway Hive (card 050cbe28)."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request

import pytest

ACCEPT = "**Accept.** true."
TOOLS = ["inbox", "claim", "context", "evidence", "release", "done", "find", "propose", "ask_team", "attach"]


@pytest.fixture()
def hive(tmp_path):
    import uvicorn

    from total_recall.hive_server import make_hive_app

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(make_hive_app(str(tmp_path / "hive.db")), host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/health", timeout=1)
            break
        except Exception:
            time.sleep(0.1)
    else:
        raise RuntimeError("the throwaway Hive did not start")
    yield base
    server.should_exit = True
    t.join(timeout=10)


def _api(base, method, path, body=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


class Client:
    def __init__(self, base):
        env = {**os.environ, "HIVE": base, "TR_AGENT": "mcp-test"}
        self.p = subprocess.Popen([sys.executable, "-m", "total_recall", "mcp", "--work"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        self.n = 0

    def send(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            self.n += 1
            msg["id"] = self.n
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()
        if notify:
            return None
        while True:
            line = self.p.stdout.readline()
            assert line, "the server closed stdout"
            got = json.loads(line)
            if got.get("id") == self.n:
                return got

    def tool(self, name, **args):
        got = self.send("tools/call", {"name": name, "arguments": args})
        res = got["result"]
        text = res["content"][0]["text"]
        return res.get("isError", False), (json.loads(text) if not res.get("isError") else text)

    def close(self):
        self.p.stdin.close()
        try:
            self.p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.p.kill()


@pytest.fixture()
def client(hive):
    c = Client(hive)
    init = c.send("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
    assert init["result"]["serverInfo"]["name"] == "total-recall-work"
    c.send("notifications/initialized", notify=True)
    yield c
    c.close()


def test_lists_the_tools(client):
    tools = client.send("tools/list")["result"]["tools"]
    assert sorted(t["name"] for t in tools) == sorted(TOOLS)
    assert not any("decide" in t["name"] for t in tools)
    for t in tools:
        assert "never take a decision" in t["description"] and t["inputSchema"]["type"] == "object"


def test_list_flag_prints_the_names():
    out = subprocess.run([sys.executable, "-m", "total_recall", "mcp", "--work", "--list"], capture_output=True, text=True, check=True)
    assert out.stdout.split() == TOOLS


def test_claim_evidence_release_and_done(client, hive):
    a = _api(hive, "POST", "/api/tasks", {"title": "first", "project": "p", "description": ACCEPT, "priority": 1})["id"]
    b = _api(hive, "POST", "/api/tasks", {"title": "second", "project": "p", "description": ACCEPT, "priority": 2})["id"]

    err, got = client.tool("claim", project="p")
    assert not err and got["task"]["id"] == a and got["task"]["status"] == "in-progress"
    assert got["context"], "the context pack comes with the claim"
    short = a[:8]

    err, c = client.tool("evidence", card=short, text="ran it; not proven on Windows")
    assert not err and c["kind"] == "evidence" and c["author"] == "mcp-test"
    assert c["lease_renewed_until"] > time.time() + 3600, "progress on a held card renews its lease"
    err, _ = client.tool("evidence", card=short, text="x", kind="bogus")
    assert err

    err, ctx = client.tool("context", card=short)
    assert not err and ctx

    err, rel = client.tool("release", card=short, reason="stuck on a decision")
    assert not err and rel["status"] == "todo"
    comments = _api(hive, "GET", f"/api/tasks/{a}/comments")["results"]
    bodies = [(x["kind"], x["body"]) for x in comments]
    assert ("evidence", "ran it; not proven on Windows") in bodies
    assert any(k == "question" and "stuck on a decision" in b for k, b in bodies)

    err, again = client.tool("release", card=short, reason="not held now")
    assert err and "held by no one: claim it first" in again and "?agent=" not in again, "why, in words, not the URL"

    err, got = client.tool("claim", project="p")                      # the card it gave back comes last: it moves on
    assert not err and got["task"]["id"] == b
    err, d = client.tool("done", card=b[:8], evidence="check passed; merge not done")
    # an agent's done hands the card in for review: a person accepts it, or its pull request's merge closes it
    assert not err and d["status"] == "needs-review" and d["closed_with_open_blockers"] == [] and "review" in d["message"]
    held = _api(hive, "GET", f"/api/tasks/{b}")
    assert held["status"] == "needs-review" and not held["metadata"].get("lease_expires")
    assert any("check passed" in x["body"] for x in _api(hive, "GET", f"/api/tasks/{b}/comments")["results"])
    err, got = client.tool("claim", project="p")                      # nothing else left: the given-back card again
    assert not err and got["task"]["id"] == a


def test_claim_with_nothing_workable_and_inbox(client):
    err, got = client.tool("claim", project="empty")
    assert not err and got["task"] is None
    err, inbox = client.tool("inbox")
    assert not err and isinstance(inbox, dict)
    err, _ = client.tool("claim")
    assert err


def test_done_refuses_a_decision_by_name_and_leaves_it_open(client, hive):
    d = _api(hive, "POST", "/api/tasks", {"title": "Pick a test runner", "project": "p", "description": ACCEPT,
                                         "metadata": {"kind": "decide", "options": [{"key": "a", "label": "pytest"}, {"key": "b", "label": "unittest"}],
                                                      "recommended": "a"}})["id"]
    err, text = client.tool("done", card=d[:8], evidence="I pick pytest")
    assert err and "A decision is a person's: it waits in their inbox" in text
    card = _api(hive, "GET", f"/api/tasks/{d}")
    assert card["status"] == "todo"
    assert not any("I pick pytest" in x["body"] for x in _api(hive, "GET", f"/api/tasks/{d}/comments")["results"])


def test_claim_a_named_card_and_409_on_someone_elses_lease(client, hive):
    a = _api(hive, "POST", "/api/tasks", {"title": "first", "project": "p", "description": ACCEPT, "priority": 1})["id"]
    b = _api(hive, "POST", "/api/tasks", {"title": "second", "project": "p", "description": ACCEPT, "priority": 2})["id"]
    err, got = client.tool("claim", card=b[:8])
    assert not err and got["task"]["id"] == b and got["task"]["held_by"] == "mcp-test" and got["context"]
    assert "description" not in got["task"] and "(in " in got["task"]["lease_until"], "the text comes once, in the pack"
    assert _api(hive, "GET", f"/api/tasks/{a}")["status"] == "todo", "only the named card is claimed"
    err, text = client.tool("claim", card=b[:8], agent="someone-else")
    assert err and "held by mcp-test" in text
    err, text = client.tool("claim", card="abc")
    assert err and "6 or more characters" in text


def test_attach_puts_a_file_on_the_card(client, hive, tmp_path):
    a = _api(hive, "POST", "/api/tasks", {"title": "shot", "project": "p", "description": ACCEPT})["id"]
    f = tmp_path / "shot.png"
    f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    err, got = client.tool("attach", card=a[:8], path=str(f), caption="the board at 390 px")
    assert not err and got["name"] == "shot.png" and got["markdown"].endswith(f"(/attachments/{got['id']})")
    listed = _api(hive, "GET", f"/api/tasks/{a}/attachments")["results"]
    assert [x["caption"] for x in listed] == ["the board at 390 px"]
    err, text = client.tool("attach", card=a[:8], path=str(tmp_path / "missing.png"))
    assert err and "Nothing was attached" in text


def test_find_lists_open_cards_most_urgent_first_and_filters(client, hive):
    a = _api(hive, "POST", "/api/tasks", {"title": "Export the board as CSV", "project": "p", "description": ACCEPT, "priority": 5,
                                         "metadata": {"epic": "X", "badge": "bug"}})["id"]
    b = _api(hive, "POST", "/api/tasks", {"title": "Sign-in by email", "project": "p", "description": "csv nowhere. " + ACCEPT,
                                         "priority": 1})["id"]
    c = _api(hive, "POST", "/api/tasks", {"title": "Old CSV work", "project": "p", "description": ACCEPT, "priority": 3})["id"]
    _api(hive, "PATCH", f"/api/tasks/{c}", {"status": "done"})
    _api(hive, "POST", "/api/tasks", {"title": "Another board", "project": "q", "description": ACCEPT})

    err, got = client.tool("find", project="p")
    assert not err and [x["id"] for x in got["cards"]] == [b[:8], a[:8]], "open only (the done card is left out), most urgent first"
    assert "held_by" not in got["cards"][0], "empty fields are left out"
    err, got = client.tool("find", project="p", text="csv")
    assert not err and [x["id"] for x in got["cards"]] == [b[:8], a[:8]], "words match the title or the text"
    err, got = client.tool("find", project="p", text="csv", status="all")
    assert not err and got["count"] == 3
    err, got = client.tool("find", project="p", badge="BUG")
    assert not err and [x["id"] for x in got["cards"]] == [a[:8]] and got["cards"][0]["epic"] == "X"
    err, got = client.tool("find", project="p", limit=1)
    assert not err and len(got["cards"]) == 1 and got["more"].startswith("1 more")
    err, got = client.tool("find", project="p", text="nothing-like-this")
    assert not err and got["count"] == 0 and "matches" in got["message"]
    err, got = client.tool("find")
    assert not err and {"p", "q"} <= {b["name"] for b in got["boards"]}, "no project: the boards you can see"


def test_propose_files_a_card_and_raises_a_decision_without_taking_it(client, hive):
    err, got = client.tool("propose", project="p", title="The export drops emoji", what="tr export wrote ? for every emoji",
                           do="encode as UTF-8", accept="a test with an emoji round-trips", badge="bug")
    assert not err and got["kind"] == "card (todo)" and got["priority"] == 200
    card = _api(hive, "GET", f"/api/tasks/{got['id']}")
    assert card["status"] == "todo" and card["metadata"]["project"] == "p" and card["metadata"]["badge"] == "bug"
    assert card["metadata"]["created_by"] == "mcp-test" and card["metadata"]["source"] == "work-mcp"
    assert card["description"].startswith("**What.** tr export") and "**Do.** encode" in card["description"]
    assert card["description"].endswith("**Accept.** a test with an emoji round-trips")

    err, text = client.tool("propose", project="p", title="no accept", what="x", accept="")
    assert err and "accept" in text
    opts = [{"key": "a", "label": "CSV"}, {"key": "b", "label": "JSON"}]
    err, text = client.tool("propose", project="p", title="Which export", what="w", accept="one chosen", options=opts)
    assert err and "recommended" in text
    err, got = client.tool("propose", project="p", title="Which export", what="CSV opens in a spreadsheet", accept="one chosen",
                           options=opts, recommended="a")
    assert not err and got["kind"].startswith("decision") and got["priority"] == 2
    d = _api(hive, "GET", f"/api/tasks/{got['id']}")
    assert d["metadata"]["kind"] == "decide" and d["metadata"]["recommended"] == "a" and d["status"] == "todo"
    err, inbox = client.tool("inbox", project="p")
    item = next(i for i in inbox["items"] if i["id"] == got["id"])
    assert item["kind"] == "decide" and "choices" not in item, "the agent sees what waits, not the person's buttons"
    err, text = client.tool("done", card=got["id"][:8])
    assert err and "A decision is a person's" in text, "raising a decision never lets the agent take it"


def test_ask_team_files_a_request_the_card_waits_on(client, hive):
    mine = _api(hive, "POST", "/api/tasks", {"title": "checkout shows refunds", "project": "web", "description": ACCEPT})["id"]
    _api(hive, "POST", "/api/tasks", {"title": "an existing card", "project": "payments", "description": ACCEPT})
    assert client.tool("ask_team", card=mine[:8]) == (False, {"boards": []})          # no teams yet: nothing listed, a name still works
    err, got = client.tool("ask_team", card=mine[:8], board="payments", title="Expose refund status", what="Checkout needs it",
                      accept="GET /refunds/{id} returns its status")
    assert not err, got
    rid = got["request"]["id"]
    assert got["waiting"] == mine and "waits on it" in got["next"]
    card = _api(hive, "GET", f"/api/tasks/{mine}")
    assert rid in card["metadata"]["blocked_by"] and card["blockers"][0]["request"] == "waiting"
    req = _api(hive, "GET", f"/api/tasks/{rid}")
    assert req["metadata"]["project"] == "payments" and "**Accept.** GET /refunds/{id}" in req["description"]
    _, nothing = client.tool("claim", project="payments")        # a waiting request is no agent's work yet
    assert nothing["task"] is None or nothing["task"]["id"] != rid
    for bad in ({"board": "web", "title": "x", "accept": "y"}, {"board": "nowhere", "title": "x", "accept": "y"},
                {"board": "payments", "title": "x"}):
        assert client.tool("ask_team", card=mine, **bad)[0], bad
