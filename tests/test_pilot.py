"""The pilot report (pilot.py): six numbers from what the board already records, through the Hive, the board and tr-board."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import people, pilot  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def squad(tmp_path, monkeypatch):
    for k in ("HIVE_SECRET", "HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN", "TR_SERVER_MODE"):
        monkeypatch.delenv(k, raising=False)
    db = str(tmp_path / "p.db")
    with TestClient(make_hive_app(db)) as h:
        _, maya = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=["web"])
        yield h, db, {"Authorization": f"Bearer {maya}"}


def _card(h, title, **meta):
    return h.post("/api/tasks", json={"title": title, "project": "web", "metadata": {"accept": "it is done", **meta}}).json()["id"]


def test_the_six_numbers_from_a_small_history(squad):
    h, db, maya = squad
    # a decision answered: its wait counts
    dec = _card(h, "Decide: the plan", kind="decide", options=[{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], recommended="a")
    assert h.post(f"/api/tasks/{dec}/decide", json={"choice": "a"}).status_code == 200
    # a first-try pass: claimed by Maya's agent, done
    good = _card(h, "Export as CSV")
    assert h.post("/api/tasks/next?project=web&agent=claude", headers=maya).json()["task"]["id"] == good
    assert h.patch(f"/api/tasks/{good}", json={"status": "done"}, headers=maya).status_code == 200
    # a struggle: claimed, given back, claimed again, done
    hard = _card(h, "Import as CSV")
    assert h.post("/api/tasks/next?project=web&agent=claude", headers=maya).json()["task"]["id"] == hard
    assert h.post(f"/api/tasks/{hard}/release?agent=claude&reason=stuck", headers=maya).status_code == 200
    assert h.post("/api/tasks/next?project=web&agent=claude", headers=maya).json()["task"]["id"] == hard
    assert h.patch(f"/api/tasks/{hard}", json={"status": "done"}, headers=maya).status_code == 200
    # inbox time on two days
    now = time.time()
    for i in range(3):
        pilot.note_presence(db, "maya", now=now + i * 60)
    pilot.note_presence(db, "maya", now=now + 3 * 60 + 10)
    assert pilot.note_presence(db, "maya", now=now + 3 * 60 + 20) == 4          # within a minute: not counted again

    r = pilot.report(db, "web")
    assert r["decisions"]["answered"] == 1 and r["decisions"]["median_wait_hours"] is not None
    assert r["throughput"]["closed"] == 2
    assert r["first_try"] == {"rate": 0.5, "passed": 1, "of": 2, "target": 0.6}
    assert r["struggled"]["given_back_or_reopened"] >= 1
    assert r["inbox_minutes"]["median_per_person_day"] == 4
    assert r["join_minutes"]["people"] == 1 and r["join_minutes"]["median"] is not None and r["join_minutes"]["median"] < 5

    # the Hive answers it, scoped to Maya's board
    got = h.get("/api/pilot", headers=maya).json()
    assert got["project"] == "web" and got["first_try"]["passed"] == 1


def test_the_board_serves_it_and_counts_inbox_minutes(squad, monkeypatch):
    _, db, _ = squad
    spec = importlib.util.spec_from_file_location("memory_explorer_pilot", ROOT / "tools" / "memory_explorer.py")
    me = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(me)  # type: ignore[union-attr]
    c = TestClient(me.make_app(db, None), follow_redirects=False)
    assert c.post("/presence", headers={"Origin": "http://testserver"}).json()["minutes"] == 1
    r = c.get("/pilot?project=web").json()
    assert r["inbox_minutes"]["person_days"] == 1


def test_tr_board_prints_it(squad, tmp_path):
    _, db, _ = squad
    import socket
    import threading

    import uvicorn
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(make_hive_app(db), host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        env = {**os.environ, "HIVE": f"http://127.0.0.1:{port}", "PYTHONPATH": str(ROOT / "src"), "TR_CONFIG_DIR": str(tmp_path / "cfg")}
        env.pop("HIVE_TOKEN", None)
        out = subprocess.run([sys.executable, str(ROOT / "scripts" / "tr"), "pilot", "web"], capture_output=True, text=True, env=env, timeout=60)
        assert out.returncode == 0, out.stderr
        assert "Pilot report, web" in out.stdout and "First-try passes" in out.stdout
    finally:
        server.should_exit = True
        t.join(timeout=10)
