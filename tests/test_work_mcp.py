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
SIX = ["inbox", "claim", "context", "evidence", "release", "done"]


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


def test_lists_exactly_six_tools(client):
    tools = client.send("tools/list")["result"]["tools"]
    assert sorted(t["name"] for t in tools) == sorted(SIX)
    assert not any("decide" in t["name"] for t in tools)
    for t in tools:
        assert "never take a decision" in t["description"] and t["inputSchema"]["type"] == "object"


def test_list_flag_prints_the_names():
    out = subprocess.run([sys.executable, "-m", "total_recall", "mcp", "--work", "--list"], capture_output=True, text=True, check=True)
    assert out.stdout.split() == SIX


def test_claim_evidence_release_and_done(client, hive):
    a = _api(hive, "POST", "/api/tasks", {"title": "first", "project": "p", "description": ACCEPT, "priority": 1})["id"]
    b = _api(hive, "POST", "/api/tasks", {"title": "second", "project": "p", "description": ACCEPT, "priority": 2})["id"]

    err, got = client.tool("claim", project="p")
    assert not err and got["task"]["id"] == a and got["task"]["status"] == "in-progress"
    assert got["context"], "the context pack comes with the claim"
    short = a[:8]

    err, c = client.tool("evidence", card=short, text="ran it; not proven on Windows")
    assert not err and c["kind"] == "evidence" and c["author"] == "mcp-test"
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
    assert err and "409" in again

    err, got = client.tool("claim", project="p")                      # the card it gave back comes last: it moves on
    assert not err and got["task"]["id"] == b
    err, d = client.tool("done", card=b[:8], evidence="check passed; merge not done")
    assert not err and d["status"] == "done" and d["closed_with_open_blockers"] == []
    assert _api(hive, "GET", f"/api/tasks/{b}")["status"] == "done"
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
