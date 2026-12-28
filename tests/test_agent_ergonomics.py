"""What an agent meets when it works a board through the work MCP and the API: found while dogfooding, 21 Dec 2026.

Each test is one thing that made an agent waste a turn: a header it sent and the ledger ignored, a misspelt board that looked
empty, a second "done" that wrote a second hand-in, an error that quoted a URL instead of saying why, a wrong path that blamed
the caller's role.
"""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

pytest.importorskip("fastapi")

OPERATOR = "operator-token-for-the-ergonomics-test"
ACCEPT = "**Accept.** true."


@pytest.fixture()
def hive(tmp_path, monkeypatch):
    import uvicorn

    from total_recall.hive_server import make_hive_app

    monkeypatch.setenv("HIVE_SECRET", OPERATOR)
    for k in ("HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN", "TR_HIVE_SELF_URL", "HIVE", "HIVE_TOKEN", "TR_AGENT"):
        monkeypatch.delenv(k, raising=False)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(make_hive_app(str(tmp_path / "hive.db")), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/health", timeout=1)
            break
        except Exception:
            time.sleep(0.1)
    yield base
    server.should_exit = True
    th.join(timeout=10)


def api(base, method, path, body=None, agent=None):
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {OPERATOR}"}
    if agent:
        headers["X-TR-Agent"] = agent
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def tool(base, name, header=None, **args):
    code, got = api(base, "POST", "/mcp/work", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                 "params": {"name": name, "arguments": args}}, agent=header)
    assert code == 200, got
    res = got["result"]
    text = res["content"][0]["text"]
    return res["isError"], (text if res["isError"] else json.loads(text))


def card(base, title, project="web", priority=5):
    code, got = api(base, "POST", "/api/tasks", {"title": title, "project": project, "description": ACCEPT, "priority": priority})
    assert code == 200, got
    return got["id"]


def test_the_x_tr_agent_header_signs_every_tool_call(hive):
    a = card(hive, "header signs")
    err, got = tool(hive, "claim", header="ci-bot", card=a[:8])
    assert not err and got["task"]["held_by"] == "ci-bot", "the header names the agent when the call does not"
    err, ev = tool(hive, "evidence", header="ci-bot", card=a[:8], text="ran it")
    assert not err and ev["author"] == "ci-bot" and "(in " in ev["lease"]
    err, got = tool(hive, "evidence", header="ci-bot", card=a[:8], text="named", agent="other")
    assert not err and got["author"] == "other", "an agent argument still wins"


def test_a_misspelt_board_says_so_and_names_the_boards(hive):
    card(hive, "on web")
    card(hive, "on api", project="api")
    err, got = tool(hive, "claim", project="wbe")
    assert not err and got["task"] is None and "no board called wbe" in got["message"] and "Did you mean web" in got["message"]
    err, got = tool(hive, "find", project="wbe")
    assert not err and got["count"] == 0 and "Your boards: api, web" in got["message"]
    err, text = tool(hive, "propose", project="wbe", title="x", what="w", accept="a")
    assert err and "Did you mean web" in text and "Nothing was filed" in text, "a typo must not start a phantom board"
    err, got = tool(hive, "propose", project="wbe", title="x", what="w", accept="a", new_board=True)
    assert not err and "new board" in got["note"]
    err, got = tool(hive, "propose", project="mobile", title="x", what="w", accept="a")
    assert not err and "new board" in got["note"], "a name like no other board is a new board, said so"


def test_done_needs_evidence_and_never_hands_in_twice(hive):
    a = card(hive, "prove it")
    assert not tool(hive, "claim", card=a[:8])[0]
    err, text = tool(hive, "done", card=a[:8], summary="made it")
    assert err and "Done means proven" in text
    code, got = api(hive, "GET", f"/api/tasks/{a}")
    assert got["status"] == "in-progress", "nothing was handed in"
    err, got = tool(hive, "done", card=a[:8], evidence="the test passes", summary="made it")
    assert not err and got["status"] == "needs-review"
    err, got = tool(hive, "done", card=a[:8], evidence="and on 3.13", summary="made it")
    assert not err and got["message"].startswith("Already needs-review") and "evidence was added" in got["message"]
    code, rows = api(hive, "GET", f"/api/tasks/{a}/comments")
    rows = rows["results"]
    assert sum(1 for c in rows if c["kind"] == "handover") == 1, "one hand-in note"
    assert sum(1 for c in rows if c["kind"] == "evidence") == 2


def test_release_says_why_in_words_not_a_url(hive):
    a = card(hive, "handed in")
    tool(hive, "claim", card=a[:8], header="me")
    tool(hive, "done", card=a[:8], evidence="ok", header="me")
    err, text = tool(hive, "release", card=a[:8], reason="oops", header="me")
    assert err and "handed in (needs-review)" in text and "/api/" not in text
    b = card(hive, "held by another")
    tool(hive, "claim", card=b[:8], header="ann")
    err, text = tool(hive, "release", card=b[:8], reason="mine", header="bob")
    assert err and "held by ann, not bob" in text


def test_claim_sends_the_card_once(hive):
    card(hive, "lean")
    err, got = tool(hive, "claim", project="web")
    assert not err and "description" not in got["task"] and "lean" in got["context"]["text"]
    assert got["task"]["short"] == got["task"]["id"][:8] and "UTC" in got["task"]["lease_until"]


def test_the_api_searches_and_pages_on_the_server(hive):
    for i in range(5):
        card(hive, f"export bug {i}", priority=i + 1)
    card(hive, "import works")
    code, got = api(hive, "GET", "/api/tasks?project=web&q=EXPORT%20bug&limit=2")
    assert code == 200 and [t["title"] for t in got["results"]] == ["export bug 0", "export bug 1"]
    assert got["truncated"] and got["next_offset"] == 2
    code, got = api(hive, "GET", "/api/tasks?project=web&q=export&limit=2&offset=4")
    assert [t["title"] for t in got["results"]] == ["export bug 4"] and not got["truncated"] and "next_offset" not in got
    x = card(hive, "closed one")
    api(hive, "PATCH", f"/api/tasks/{x}", {"status": "done"})
    code, got = api(hive, "GET", "/api/tasks?project=web&status=open&limit=100")
    assert code == 200 and "closed one" not in [t["title"] for t in got["results"]] and got["count"] == 6
    code, got = api(hive, "GET", "/api/tasks?project=web&status=all&limit=100")
    assert code == 200 and "closed one" in [t["title"] for t in got["results"]]
    code, _ = api(hive, "GET", "/api/tasks?offset=-1")
    assert code == 422
    err, got = tool(hive, "find", project="web", text="bug 3")
    assert not err and [c["title"] for c in got["cards"]] == ["export bug 3"]


def test_the_pack_says_who_else_is_changing_the_same_files(hive):
    """9d7daf53: two cards each removed the other's work on one file. The pack now names the other card and whom to ask."""
    mine = card(hive, "Tidy the inbox query")
    api(hive, "PATCH", f"/api/tasks/{mine}", {"description": "**Do.** change src/total_recall/task_inbox.py\n\n" + ACCEPT})
    theirs = card(hive, "Speed up the inbox")
    tool(hive, "claim", card=theirs[:8], header="ann")
    tool(hive, "evidence", card=theirs[:8], text="edited task_inbox.py:120 and tools/board.html", header="ann")
    idle = card(hive, "Later: rewrite task_inbox.py")       # todo: nobody is changing it yet
    code, pack = api(hive, "GET", f"/api/tasks/{mine}/context")
    text = pack["text"]
    assert "## Other cards changing the same files now" in text
    assert theirs[:8] in text and "src/total_recall/task_inbox.py" in text and "Coordinate with ann" in text
    assert idle[:8] not in text.split("## Other cards changing the same files now")[1].split("##")[0]
    code, pack = api(hive, "GET", f"/api/tasks/{idle}/context")
    assert "Coordinate with ann" in pack["text"], "a short file name matches the full path"


def test_propose_names_a_twin_once_and_files_when_told_it_is_none(hive):
    for t in ("Rotate the signing key", "Dark mode for settings", "Weekly digest email", "Archive old projects"):
        card(hive, t)
    old = card(hive, "Export the project list as CSV")
    say = dict(project="web", title="CSV export of the project list", what="People ask for it", accept="A file downloads")
    err, text = tool(hive, "propose", **say)
    assert err and old[:8] in text and "not_a_duplicate" in text and "Nothing was filed" in text
    err, got = tool(hive, "propose", **say, not_a_duplicate=True)
    assert not err and got["id"]
