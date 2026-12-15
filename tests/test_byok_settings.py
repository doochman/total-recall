"""A person's own model (Settings › AI model) and the board's settings (its epics)."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from total_recall import llm

_spec = importlib.util.spec_from_file_location("memory_explorer_byok", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

KEY = "sk-test-0123456789abcdef"
CARD = {"title": "Show the backup age on the board", "what_is_wrong": "Nobody can see how old the newest backup is.",
        "do": "Show its age in Settings, Backups.", "accept": "Settings, Backups shows the newest backup's age in hours; a test checks the text.",
        "badge": "no-regret", "size": "S", "model_tier": "capable", "model_why": "A small change with a clear check."}


@pytest.fixture()
def provider(monkeypatch):
    """A stand-in for the providers' APIs: Anthropic's /v1/messages and OpenAI's /chat/completions. It records what it got."""
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
            wrong = self.headers.get("x-api-key", self.headers.get("Authorization", "").replace("Bearer ", "")) != KEY
            if wrong:
                out, code = {"error": {"message": f"invalid x-api-key {self.headers.get('x-api-key', '')}"}}, 401
            else:
                text = json.dumps({"ok": True} if "Are you there" in json.dumps(body) else CARD)
                out = ({"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"} if self.path.endswith("/messages")
                       else {"choices": [{"message": {"content": text}}]})
                code = 200
            data = json.dumps(out).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    monkeypatch.setitem(llm.PROVIDERS, "anthropic", {**llm.PROVIDERS["anthropic"], "endpoint": base})
    monkeypatch.setitem(llm.PROVIDERS, "openai", {**llm.PROVIDERS["openai"], "endpoint": base + "/v1"})
    yield seen
    srv.shutdown()


@pytest.fixture()
def board(tmp_path, monkeypatch):
    for v in ("TR_BOARD_OWNERS", "TR_BOARD_GUEST_PROJECTS", "TOTAL_RECALL_LLM_MODEL", "TOTAL_RECALL_LLM_URL", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    return TestClient(me.make_app(path, None), follow_redirects=False)


def mine(provider_name, key=KEY, model=""):
    return {"X-TR-AI-Provider": provider_name, "X-TR-AI-Model": model, "X-TR-AI-Key": key}


# ── choosing a model ──────────────────────────────────────────────────────────────────────────────────────────────
def test_a_person_chooses_only_from_the_fixed_providers():
    with pytest.raises(ValueError):
        llm.for_person("http://169.254.169.254", "x", KEY)        # no endpoint of one's own
    with pytest.raises(ValueError):
        llm.for_person("openai", "", KEY)                          # OpenAI has no default model: name one
    with pytest.raises(ValueError):
        llm.for_person("anthropic", "", "short")                   # a key is needed
    with pytest.raises(ValueError):
        llm.for_person("anthropic", "bad model name; rm -rf", KEY)
    _, name = llm.for_person("anthropic", "", KEY)
    assert name == "anthropic:claude-opus-5-5"


def test_whoami_lists_the_providers_and_the_boards_own_model(board, monkeypatch):
    ai = board.get("/whoami").json()["ai"]
    assert ai["host"] is None and set(ai["providers"]) == {"anthropic", "openai", "openrouter"}
    assert "endpoint" not in ai["providers"]["anthropic"] and ai["providers"]["anthropic"]["default"] == "claude-opus-5-5"


# ── using it ──────────────────────────────────────────────────────────────────────────────────────────────────────
def test_the_test_button_proves_a_claude_key(board, provider):
    r = board.post("/ai/test", headers=mine("anthropic", model="claude-haiku-5-5"), json={}).json()
    assert r["ok"] is True and r["model"] == "anthropic:claude-haiku-5-5"
    sent = provider[-1]
    assert sent["path"] == "/v1/messages" and sent["headers"]["x-api-key"] == KEY and sent["body"]["model"] == "claude-haiku-5-5"
    assert "temperature" not in sent["body"]


def test_a_wrong_key_says_so_without_repeating_it(board, provider):
    wrong = "sk-wrong-key-987654321"
    r = board.post("/ai/test", headers=mine("anthropic", key=wrong), json={}).json()
    assert r["ok"] is False and "refused the key (401)" in r["error"] and wrong not in r["error"] and wrong[:12] not in r["error"]


def test_drafting_uses_the_persons_own_openai_key(board, provider):
    r = board.post("/tasks/draft", headers=mine("openai", model="some-model"), json={"sentence": "show the backup age", "project": "alpha"}).json()
    assert r["model"] == "openai:some-model" and r["card"]["title"] == CARD["title"] and "model_error" not in r
    assert provider[-1]["path"] == "/v1/chat/completions" and provider[-1]["headers"]["authorization"] == f"Bearer {KEY}"


def test_a_failing_model_falls_back_to_the_template_and_says_why(board, provider):
    r = board.post("/tasks/draft", headers=mine("anthropic", key="sk-not-the-right-one-1"), json={"sentence": "show the backup age", "project": "alpha"}).json()
    assert r["needs_work"] is True and r["model"] == "" and "(401)" in r["model_error"]


def test_without_a_choice_the_boards_own_model_is_used(board):
    r = board.post("/ai/test", json={}).json()
    assert r["ok"] is False and "no model of its own" in r["error"]


def test_a_bad_choice_is_refused(board):
    assert board.post("/ai/test", headers=mine("somewhere-else"), json={}).status_code == 422


# ── the board's epics ─────────────────────────────────────────────────────────────────────────────────────────────
def test_the_host_sets_the_epics_and_everyone_reads_them(board):
    assert board.get("/settings").json()["epics"] == {}
    r = board.put("/settings/epics", json={"epics": {"a": "  Ship   the board ", "B2": "Second"}})
    assert r.status_code == 200 and r.json()["epics"] == {"A": "Ship the board", "B2": "Second"}
    assert board.get("/settings").json()["epics"] == {"A": "Ship the board", "B2": "Second"}
    assert board.put("/settings/epics", json={"epics": {"TOOLONG": "x"}}).status_code == 422
    assert board.put("/settings/epics", json={"epics": {"C": ""}}).status_code == 422


def test_only_the_host_changes_the_epics(board):
    link = board.post("/people", json={"name": "Mo", "role": "maintainer", "projects": None}).json()["link"]
    tok = link.split("t=", 1)[1]
    them = {"Authorization": f"Bearer {tok}", "X-Forwarded-For": "100.64.0.9"}
    assert board.get("/settings", headers=them).status_code == 200
    assert board.put("/settings/epics", headers=them, json={"epics": {"A": "x"}}).status_code == 403
