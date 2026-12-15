"""Notifications (notify.py): new decisions once each, a morning brief once a day, down and back, to four kinds of channel."""
from __future__ import annotations

import json
import time

import pytest

from total_recall import notify


@pytest.fixture()
def env(monkeypatch, tmp_path):
    for k in ("TR_NOTIFY_SLACK", "TR_NOTIFY_TEAMS", "TR_NOTIFY_DISCORD", "TR_NOTIFY_NTFY", "TR_NOTIFY_DETAIL", "TR_NOTIFY_BRIEF_AT", "TR_NOTIFY_WATCH"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TR_NOTIFY_SLACK", "https://hooks.example/slack")
    monkeypatch.setenv("TR_NOTIFY_NTFY", "https://ntfy.example/topic")
    monkeypatch.setenv("TR_BOARD_PUBLIC_URL", "https://board.example.ts.net")
    monkeypatch.setenv("TR_NOTIFY_STATE", str(tmp_path / "state.json"))
    sent: list[tuple[str, bytes, dict]] = []
    return sent, (lambda url, data, headers: sent.append((url, data, headers)))


def _inbox(*items):
    return lambda path: {"items": list(items)} if path.startswith("/api/inbox") else {
        "decisions": {"median_wait_hours": 2.5}, "first_try": {"rate": 0.75}}


DEC = {"id": "aaaaaaaa-1111", "kind": "decide", "title": "Decide: free tier limits", "project": "web", "unblocks": 3,
       "options": [{"key": "a", "label": "3 projects, 1 seat"}, {"key": "b", "label": "unlimited"}], "recommended": "a", "label": "Decide"}


def test_each_service_gets_its_own_shape(env):
    for ch in ("slack", "discord", "teams"):
        body, headers = notify.payload(ch, "T", "text", "https://l")
        assert headers["Content-Type"] == "application/json" and json.loads(body)
    assert "Open on the board" in json.loads(notify.payload("teams", "T", "x", "https://l")[0])["attachments"][0]["content"]["actions"][0]["title"]
    body, headers = notify.payload("ntfy", "Tïtle", "text", "https://l")
    assert body == b"text" and headers["Click"] == "https://l" and headers["Title"].isascii()


def test_a_new_decision_is_sent_once_and_the_first_look_floods_nothing(env):
    sent, post = env
    st: dict = {}
    assert notify.new_decisions(st, get=_inbox(DEC), post=post) == 0           # the first look only learns what is there
    new = {**DEC, "id": "bbbbbbbb-2222", "title": "Decide: sign-in"}
    assert notify.new_decisions(st, get=_inbox(DEC, new), post=post) == 1
    assert len(sent) == 2                                                       # slack and ntfy
    slack = json.loads(next(d for u, d, _ in sent if "slack" in u))["text"]
    assert "Decide: sign-in" in slack and "frees 3 cards" in slack and "board.example.ts.net/board#card=bbbbbbbb" in slack
    assert notify.new_decisions(st, get=_inbox(DEC, new), post=post) == 0     # never twice


def test_counts_only_never_sends_a_title(env, monkeypatch):
    sent, post = env
    monkeypatch.setenv("TR_NOTIFY_DETAIL", "counts")
    st: dict = {"decisions": []}
    notify.new_decisions(st, get=_inbox(DEC), post=post)
    assert sent and all(b"free tier" not in d for _, d, _ in sent)
    sent.clear()
    notify.brief(st, get=_inbox(DEC), post=post)
    assert sent and all(b"free tier" not in d for _, d, _ in sent)


def test_the_brief_is_once_a_day_after_its_time(env, monkeypatch):
    sent, post = env
    monkeypatch.setenv("TR_NOTIFY_BRIEF_AT", "07:00")
    morning = time.mktime(time.strptime("2026-12-16 07:30", "%Y-%m-%d %H:%M"))
    st: dict = {}
    assert not notify.brief_due(st, now=morning - 3600)
    assert notify.brief_due(st, now=morning)
    notify.brief(st, get=_inbox(DEC), now=morning, post=post)
    text = json.loads(next(d for u, d, _ in sent if "slack" in u))["text"]
    assert "1 thing wait" in text and "free tier" in text and "decisions waited 2.5 h" in text and "75%" in text
    assert not notify.brief_due(st, now=morning + 600)


def test_down_after_two_failed_looks_and_back_once(env, monkeypatch):
    sent, post = env
    monkeypatch.setenv("TR_NOTIFY_WATCH", "https://board.example.ts.net/health")
    st: dict = {}
    assert notify.watch(st, fetch=lambda u: False, post=post) == []
    assert notify.watch(st, fetch=lambda u: False, post=post) == ["down https://board.example.ts.net/health"]
    assert notify.watch(st, fetch=lambda u: False, post=post) == []           # said once
    assert notify.watch(st, fetch=lambda u: True, post=post) == ["up https://board.example.ts.net/health"]


def test_a_failing_channel_does_not_stop_the_others(env):
    sent, post = env
    logs = []

    def flaky(url, data, headers):
        if "slack" in url:
            raise OSError("slack is down")
        post(url, data, headers)
    assert notify.send("T", "x", post=flaky, log=logs.append) == ["ntfy"]
    assert logs and "slack" in logs[0]


def test_state_survives_a_restart(env):
    st = {"decisions": ["x"], "brief_day": "2026-12-16"}
    notify.save_state(st)
    assert notify.load_state() == st


def test_a_disk_filling_up_is_said_once_and_room_again_once():
    from collections import namedtuple

    from total_recall import notify
    U = namedtuple("U", "total used free")
    sent, st = [], {}
    env = {"TR_NOTIFY_DISK": "/data", "TR_NOTIFY_DISK_MIN": "2GB", "TR_NOTIFY_SLACK": "https://hooks.example/x"}
    post = lambda url, data, headers: sent.append(data)  # noqa: E731
    g = 1 << 30
    assert notify.disk(st, usage=lambda f: U(30 * g, 29 * g, 1 * g), env=env, post=post, log=lambda m: None) == ["low /data"]
    assert notify.disk(st, usage=lambda f: U(30 * g, 29 * g, 1 * g), env=env, post=post, log=lambda m: None) == []
    assert notify.disk(st, usage=lambda f: U(30 * g, 20 * g, 10 * g), env=env, post=post, log=lambda m: None) == ["ok /data"]
    assert len(sent) == 2 and b"Disk filling up" in sent[0]
    assert notify._min_free(100, {"TR_NOTIFY_DISK_MIN": "10%"}) == 10 and notify._min_free(100, {}) == 10
