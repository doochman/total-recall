"""tools/dispatch.py: a card becomes a GitHub issue for a cloud agent, and the hand-off is recorded on the card."""
from __future__ import annotations

import importlib.util
import os
import stat
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("dispatch", Path(__file__).resolve().parent.parent / "tools" / "dispatch.py")
dispatch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dispatch)  # type: ignore[union-attr]


@pytest.fixture()
def hive(tmp_path):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    with TestClient(make_hive_app(str(tmp_path / "hive.db"))) as client:
        class H:
            def call(self, method, path, body=None):
                r = client.request(method, path, json=body)
                assert r.status_code < 400, r.text
                return r.json()
        yield client, H()


def card(client, **kw):
    body = {"title": "Export a project as CSV", "project": "p", "description": "**Do.** add the button.\n\n**Accept.** the CSV opens.",
            "metadata": {"files": ["app/export.py"], "accept_cmd": "pytest tests/test_export.py"}}
    body.update(kw)
    return client.post("/api/tasks", json=body).json()["id"]


def test_the_issue_carries_the_whole_brief_and_the_card_line(hive):
    client, h = hive
    t = card(client)
    got = dispatch.dispatch(h, t[:8], "o/r", log=lambda *_: None)
    assert not got["sent"] and f"card {t[:8]}" in got["title"]
    for part in ("**Accept.** the CSV opens.", "`app/export.py`", "`pytest tests/test_export.py`", f"card {t[:8]}", "Do not merge"):
        assert part in got["body"]
    assert "worker" not in client.get(f"/api/tasks/{t}").json()["metadata"]   # a dry run records nothing


def test_decisions_closed_cards_and_cards_without_accept_are_refused(hive):
    client, h = hive
    d = card(client, title="Decide x", metadata={"kind": "decide", "options": [{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], "recommended": "a"})
    vague = card(client, description="make it better")
    for t in (d, vague):
        with pytest.raises(SystemExit):
            dispatch.dispatch(h, t, "o/r", log=lambda *_: None)


def test_with_yes_it_opens_the_issue_and_records_the_hand_off(hive, tmp_path):
    client, h = hive
    t = card(client)
    fake = tmp_path / "gh"
    fake.write_text("#!/bin/sh\necho \"$@\" > " + str(tmp_path / "args") + "\necho https://github.com/o/r/issues/7\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    got = dispatch.dispatch(h, t, "o/r", yes=True, gh=str(fake), log=lambda *_: None)
    assert got["url"] == "https://github.com/o/r/issues/7"
    args = (tmp_path / "args").read_text()
    assert "issue create -R o/r" in args and "--assignee @copilot" in args
    after = client.get(f"/api/tasks/{t}").json()
    assert after["status"] == "in-progress" and after["metadata"]["worker"] == "copilot" and after["metadata"]["issue"].endswith("/7")
    with pytest.raises(SystemExit, match="already handed"):
        dispatch.dispatch(h, t, "o/r", yes=True, gh=str(fake), log=lambda *_: None)
    assert os.path.exists(tmp_path / "args")


def test_to_claude_mentions_it_and_assigns_no_one(hive, tmp_path):
    client, h = hive
    t = card(client)
    fake = tmp_path / "gh"
    fake.write_text("#!/bin/sh\necho \"$@\" > " + str(tmp_path / "args") + "\necho https://github.com/o/r/issues/9\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    got = dispatch.dispatch(h, t, "o/r", yes=True, gh=str(fake), log=lambda *_: None, to="claude")
    assert "@claude please work this card" in got["body"]
    assert "--assignee" not in (tmp_path / "args").read_text()
    assert client.get(f"/api/tasks/{t}").json()["metadata"]["worker"] == "claude"
