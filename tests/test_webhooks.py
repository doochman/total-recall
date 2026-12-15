"""Webhooks out (webhooks.py): signed, filtered, in order, one cursor per URL, and a URL that is down never holds the others back."""
from __future__ import annotations

import json

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import webhooks  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402


@pytest.fixture()
def hive(tmp_path, monkeypatch):
    for k in ("HIVE_SECRET", "HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN", "TR_SERVER_MODE"):
        monkeypatch.delenv(k, raising=False)
    with TestClient(make_hive_app(str(tmp_path / "w.db"))) as h:
        yield h


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def _setup(h, urls="https://a.example/hook,https://b.example/hook", **env):
    got: dict[str, list] = {}
    down: set[str] = set()

    def post(url, body, headers):
        if url in down:
            return 503
        got.setdefault(url, []).append((json.loads(body), headers, body))
        return 200
    clock = Clock()
    d = webhooks.Deliverer(get=lambda p: h.get(p).json(), post=post, now=clock, log=lambda m: None,
                           env={"TR_WEBHOOKS": urls, "TR_WEBHOOK_SECRET": "s3cret", **env})
    return d, got, down, clock


def _card(h, title, project="web"):
    return h.post("/api/tasks", json={"title": title, "project": project, "metadata": {"accept": "x"}}).json()["id"]


def test_new_events_go_out_signed_and_the_past_is_not_flooded(hive):
    h = hive
    _card(h, "Before the hook", project="old")
    d, got, _, _ = _setup(h)
    st: dict = {}
    assert d.look(st) == {"https://a.example/hook": 0, "https://b.example/hook": 0}
    c = _card(h, "Export as CSV")
    h.post("/api/tasks/next?project=web&agent=claude")
    d.look(st)
    a = got["https://a.example/hook"]
    assert "claimed" in [p["kind"] for p, _, _ in a] and all(p["card"] == c and p["title"] == "Export as CSV" for p, _, _ in a)
    p, hd, body = a[-1]
    assert hd["X-TR-Event"] == p["kind"] and hd["X-TR-Delivery"] == str(p["id"]) and p["project"] == "web"
    assert webhooks.verify("s3cret", body, hd["X-TR-Signature"]) and not webhooks.verify("other", body, hd["X-TR-Signature"])
    assert len(got["https://b.example/hook"]) == len(a)
    assert d.look(st) == {"https://a.example/hook": 0, "https://b.example/hook": 0}                    # nothing twice


def test_a_url_that_is_down_waits_catches_up_in_order_and_holds_no_one_back(hive):
    h = hive
    d, got, down, clock = _setup(h)
    st: dict = {}
    d.look(st)
    down.add("https://b.example/hook")
    for i in range(3):
        _card(h, f"Card {i}")
    d.look(st)
    assert len(got["https://a.example/hook"]) >= 3 and "https://b.example/hook" not in got
    assert st["cursors"]["https://b.example/hook"]["fails"] == 1
    down.clear()
    d.look(st)                                                                                        # still pausing
    assert "https://b.example/hook" not in got
    clock.t += 31
    d.look(st)
    ids = [p["id"] for p, _, _ in got["https://b.example/hook"]]
    assert ids == sorted(ids) and ids == [p["id"] for p, _, _ in got["https://a.example/hook"]]


def test_filters_by_board_and_kind(hive):
    h = hive
    d, got, _, _ = _setup(h, urls="https://a.example/hook", TR_WEBHOOK_PROJECTS="web", TR_WEBHOOK_KINDS="claimed")
    st: dict = {}
    d.look(st)
    _card(h, "Web card")
    _card(h, "Ops card", project="ops")
    h.post("/api/tasks/next?project=ops&agent=claude")
    h.post("/api/tasks/next?project=web&agent=claude")
    d.look(st)
    sent = got["https://a.example/hook"]
    assert [(p["kind"], p["project"]) for p, _, _ in sent] == [("claimed", "web")]


def test_it_will_not_run_unsigned_unless_told(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("TR_WEBHOOKS", "https://a.example/hook")
    monkeypatch.delenv("TR_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("TR_WEBHOOK_UNSIGNED", raising=False)
    assert webhooks.main(SimpleNamespace(once=True, test=False, squad=None)) == 2
    monkeypatch.delenv("TR_WEBHOOKS")
    assert webhooks.main(SimpleNamespace(once=True, test=False, squad=None)) == 2
