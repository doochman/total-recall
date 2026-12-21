"""The work MCP over HTTP (POST /mcp/work): the same tools for agents that cannot run a local command, with the caller's
token, so a teammate's agent keeps to that teammate's boards; attach takes the file's bytes, never a path (it would read the
server's files)."""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

pytest.importorskip("fastapi")

from total_recall import people  # noqa: E402

OPERATOR = "operator-token-for-the-http-test"
ACCEPT = "**Accept.** true."


@pytest.fixture()
def hive(tmp_path, monkeypatch):
    import uvicorn

    from total_recall.hive_server import make_hive_app

    monkeypatch.setenv("HIVE_SECRET", OPERATOR)
    for k in ("HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN", "TR_HIVE_SELF_URL", "HIVE", "HIVE_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    db = str(tmp_path / "hive.db")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(make_hive_app(db), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/health", timeout=1)
            break
        except Exception:
            time.sleep(0.1)
    yield base, db
    server.should_exit = True
    th.join(timeout=10)


def call(base, token, body, method="POST", path="/mcp/work"):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def tool(base, token, tool_name, **args):
    code, got = call(base, token, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": args}})
    assert code == 200, got
    res = got["result"]
    text = res["content"][0]["text"]
    return res["isError"], (text if res["isError"] else json.loads(text))


def test_initialize_list_and_attach_takes_bytes_not_a_path(hive):
    base, _ = hive
    code, got = call(base, OPERATOR, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    assert code == 200 and got["result"]["serverInfo"]["name"] == "total-recall-work"
    assert call(base, OPERATOR, {"jsonrpc": "2.0", "method": "notifications/initialized"})[0] == 202
    code, got = call(base, OPERATOR, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in got["result"]["tools"]}
    assert {"claim", "find", "propose", "done", "attach"} <= names
    err, text = tool(base, OPERATOR, "attach", card="abcdef12", path="/etc/hostname")
    assert err and "not a path" in text, "a path is never read on the server"
    err, made = tool(base, OPERATOR, "propose", project="web", title="Shot", what="w", accept="a")
    import base64
    png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode()
    err, got = tool(base, OPERATOR, "attach", card=made["short"], name="board.png", data=png, caption="the board")
    assert not err and got["markdown"].startswith("![the board](/attachments/")
    err, text = tool(base, OPERATOR, "attach", card=made["short"], name="x.png", data="not base64!")
    assert err and "base64" in text
    code, got = call(base, OPERATOR, [{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/x"},
                                      {"jsonrpc": "2.0", "id": 2, "method": "ping"}])
    assert code == 200 and [m["id"] for m in got] == [1, 2], "a batch answers every request and no notification"
    code, got = call(base, OPERATOR, [{"jsonrpc": "2.0", "id": i, "method": "ping"} for i in range(51)])
    assert code == 200 and "1 to 50" in got["error"]["message"], "a batch is bounded"
    assert call(base, OPERATOR, None, method="GET")[0] == 405


def test_needs_a_token_and_the_whole_loop_works(hive):
    base, _ = hive
    assert call(base, "", {"jsonrpc": "2.0", "id": 1, "method": "ping"})[0] == 401
    assert call(base, "wrong", {"jsonrpc": "2.0", "id": 1, "method": "ping"})[0] == 401
    err, made = tool(base, OPERATOR, "propose", project="web", title="Fix the export", what="it drops rows", accept="a test passes",
                     agent="remote")
    assert not err
    err, got = tool(base, OPERATOR, "claim", project="web", agent="remote")
    assert not err and got["task"]["id"] == made["id"] and got["context"]
    err, got = tool(base, OPERATOR, "done", card=made["short"], evidence="test passes; not proven on Windows", agent="remote")
    assert not err and got["status"] == "needs-review"


def test_a_persons_token_keeps_to_their_boards_over_http(hive):
    base, db = hive
    for p in ("web", "api"):
        err, _ = tool(base, OPERATOR, "propose", project=p, title=f"A card on {p}", what="w", accept="a")
        assert not err
    _, maya = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=["web"])
    _, vic = people.add_person(db, name="Vic", role=people.VIEWER, projects=["web"])

    err, got = tool(base, maya, "find", project="web")
    assert not err and got["count"] == 1
    err, got = tool(base, maya, "find")
    assert not err and [b["name"] for b in got["boards"]] == ["web"], "a person sees only their boards"
    err, text = tool(base, maya, "find", project="api")
    assert err and "404" in text, "another board is not theirs"
    err, got = tool(base, maya, "claim", project="web", agent="claude")
    assert not err and "claude (Maya)" == got["task"]["held_by"], "the ledger names the person behind the agent"
    err, text = tool(base, maya, "propose", project="api", title="x", what="w", accept="a")
    assert err and "api is not one of your boards" in text

    err, got = tool(base, vic, "find", project="web")
    assert not err and got["count"] == 1, "a viewer may read through the door"
    err, text = tool(base, vic, "propose", project="web", title="x", what="w", accept="a")
    assert err and "does not allow" in text, "and may not write through it"
