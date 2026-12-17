"""Links that work for everyone: the host maps local ports to served ports once (TR_BOARD_SERVED), the board reads the map from
/settings, and a context pack's localhost links point where a partner's agent can reach them (total_recall.served)."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from total_recall import served

ENV = {"TR_BOARD_SERVED": '{"5210": 10000, "5300": "8444", "bad": 1, "70000": 1}', "TR_BOARD_PUBLIC_URL": "https://desk.example.ts.net:8443"}


class TestRewrite:
    def test_the_map_keeps_only_port_to_port(self):
        assert served.ports(ENV) == {"5210": 10000, "5300": 8444}

    def test_a_mapped_local_link_points_at_the_served_port_and_an_unmapped_one_stays(self):
        text = ("See http://localhost:5210/target-state.html#door-value, the lab (http://127.0.0.1:5300/lab) "
                "and http://localhost:9999/x.")
        assert served.rewrite(text, ENV) == ("See https://desk.example.ts.net:10000/target-state.html#door-value, the lab "
                                             "(https://desk.example.ts.net:8444/lab) and http://localhost:9999/x.")

    def test_a_port_that_only_starts_like_a_mapped_one_is_not_touched(self):
        assert served.rewrite("http://localhost:52100/x", ENV) == "http://localhost:52100/x"

    @pytest.mark.parametrize("env", [{}, {"TR_BOARD_SERVED": "{}"}, {"TR_BOARD_SERVED": "not json"},
                                     {"TR_BOARD_SERVED": '{"5210": 10000}'},                                  # no public URL
                                     {"TR_BOARD_SERVED": '{"5210": 10000}', "TR_BOARD_PUBLIC_URL": "ftp://x"}])
    def test_without_a_map_and_a_host_nothing_changes(self, env):
        assert served.rewrite("http://localhost:5210/a", env) == "http://localhost:5210/a"


@pytest.fixture()
def hive(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient as HiveClient

    from total_recall.hive_server import make_hive_app

    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    path = str(tmp_path / "hive.db")
    with HiveClient(make_hive_app(path)) as client:
        client.db = path
        yield client


def test_a_context_pack_gives_the_agent_links_it_can_reach(hive):
    task_id = hive.post("/api/tasks", json={"title": "Draw the Value door", "project": "p",
                                            "description": "Target: http://localhost:5210/target-state.html\n\n**Accept.** drawn."}).json()["id"]
    hive.post(f"/api/tasks/{task_id}/comments", json={"body": "Checked on http://localhost:5300/value", "author": "claude", "kind": "note"})
    from total_recall import task_context
    text = task_context.pack(hive.db, task_id)["text"]
    assert "https://desk.example.ts.net:10000/target-state.html" in text and "https://desk.example.ts.net:8444/value" in text
    assert "localhost:5210" not in text and "localhost:5300" not in text
    stored = sqlite3.connect(hive.db).execute("SELECT description FROM tasks WHERE id = ?", (task_id,)).fetchone()[0]
    assert "http://localhost:5210/target-state.html" in stored   # nothing stored changes


_spec = importlib.util.spec_from_file_location("memory_explorer_served", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]


def test_the_board_reads_the_hosts_map_from_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("TR_BOARD_SERVED", ENV["TR_BOARD_SERVED"])
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    c = TestClient(me.make_app(path, None), follow_redirects=False)
    assert c.get("/settings").json()["served"] == {"5210": 10000, "5300": 8444}
    monkeypatch.delenv("TR_BOARD_SERVED")
    assert c.get("/settings").json()["served"] == {}
