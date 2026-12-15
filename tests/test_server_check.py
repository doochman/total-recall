"""The host's doctor (server_check.py) against a real Hive and board: green when set up right, red with a fix when not."""
from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import people, server_check  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402

_spec = importlib.util.spec_from_file_location("memory_explorer_sc", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]


@pytest.fixture()
def server(tmp_path, monkeypatch):
    for k in ("HIVE_SECRET", "HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    monkeypatch.setenv("TR_LINK_DAYS", "90")
    db = str(tmp_path / "s.db")
    people.add_person(db, name="Chris", role=people.ADMIN, login="chris@example.com")
    people.add_person(db, name="Maya", role=people.MAINTAINER, projects=["web"])
    with TestClient(make_hive_app(db, secret="op-token")) as h:
        b = TestClient(me.make_app(db, None))

        def fetch(url, headers):
            client, path = (h, url[len("http://hive"):]) if url.startswith("http://hive") else (b, url[len("http://board"):])
            r = client.get(path, headers=headers)
            try:
                return r.status_code, r.json()
            except ValueError:
                return r.status_code, None
        yield db, fetch, tmp_path


def _rows(rows):
    return {name: (ok, note) for name, ok, note in rows}


def test_a_server_set_up_right_is_green(server):
    db, fetch, tmp = server
    run = tmp / "backups" / "hive-20261215-034000"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text(json.dumps({"taken_at": time.time() - 3600, "tasks": 12}))
    (run / "copied.json").write_text("{}")
    rows = server_check.check("http://hive", "op-token", "http://board", str(tmp / "backups"), "gs://b/tr", fetch=fetch)
    red = [r for r in rows if r[1] is False]
    assert not red, red
    got = _rows(rows)
    assert got["Server mode is on"][0] and got["Personal links expire"][0] and got["The board shows nothing to a stranger"][0]
    assert got["The newest backup is off this machine"][0] and "12 cards" in got["A recent backup"][1]


def test_a_wrong_token_and_old_links_and_no_backup_are_red_with_a_fix(server, monkeypatch):
    db, fetch, tmp = server
    rows = _rows(server_check.check("http://hive", "wrong", fetch=fetch))
    assert rows["The operator token works"][0] is False and "HIVE_SECRET" in rows["The operator token works"][1]
    monkeypatch.setenv("TR_LINK_DAYS", "never")
    people.add_person(db, name="Old", role=people.GUEST, projects=["web"])
    (tmp / "backups").mkdir()
    rows = _rows(server_check.check("http://hive", "op-token", "", str(tmp / "backups"), fetch=fetch))
    assert rows["Personal links expire"][0] is False and "TR_LINK_DAYS" in rows["Personal links expire"][1]
    assert rows["A recent backup"][0] is False and rows["The board"][0] is None


def test_the_server_summary_is_for_the_operator_only(server):
    db, fetch, _ = server
    _, tok = people.add_person(db, name="Pat", role=people.MAINTAINER, projects=["web"])
    assert fetch("http://hive/api/server", {"Authorization": f"Bearer {tok}"})[0] in (401, 403, 404)
    code, s = fetch("http://hive/api/server", {"Authorization": "Bearer op-token"})
    assert code == 200 and s["people"] == 3 and s["admins"] == 1 and "Chris" not in json.dumps(s)


def test_a_board_reached_as_yourself_is_not_counted_as_open_to_strangers():
    """Through tailscale serve the check's own machine is a person: it says so instead of a false red."""
    def fetch(url, headers):
        if url.endswith("/health"):
            return 200, {}
        if url.endswith("/whoami"):
            return 200, {"name": "Chris", "login": "chris@example.com", "role": "admin"}
        if "/api/tasks" in url:
            return 401, None
        return 200, {"version": "x", "server_mode": True, "people": 0, "admins": 0, "links_never_expire": 0,
                     "links_expired": 0, "links_expire_within_7_days": 0, "disk": {}}
    rows = {n: (ok, note) for n, ok, note in server_check.check("http://hive", "t", "https://board", fetch=fetch)}
    assert rows["The board shows nothing to a stranger"][0] is None and "chris@example.com" in rows["The board shows nothing to a stranger"][1]
