"""The night shift's data for the board: GET /nightshift on the Explorer and GET /api/nightshift on the Hive, both from total_recall.nightshift_state."""
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from total_recall import nightshift_state

_spec = importlib.util.spec_from_file_location("memory_explorer", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]


def night(root, name, status="green", **extra):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    body = {"schema": "nightshift/1", "night": name, "status": status, "totals": {"suites": 2, "green": 2, "red": 0, "flaky": 0, "skipped": 0, "blocked": 0},
            "started": f"{name}T01:30:00Z", "finished": f"{name}T03:20:00Z", "suites": [], **extra}
    (d / "summary.json").write_text(json.dumps(body))
    return d


@pytest.fixture()
def state(tmp_path, monkeypatch):
    root = tmp_path / "nightshift"
    monkeypatch.setenv("TR_NIGHTSHIFT_DIR", str(root))
    return root


def test_no_folder_is_no_night_not_an_error(state):
    out = nightshift_state.read_state()
    assert out["available"] is False and out["latest"] is None and out["nights"] == [] and out["dir"] == str(state)


def test_latest_summary_and_the_last_fourteen_nights_newest_first(state):
    for d in range(1, 21):
        night(state, f"2026-12-{d:02d}", "red" if d == 17 else "green")
    (state / "lock").write_text("")
    (state / "quarantine.json").write_text("{}")
    out = nightshift_state.read_state()
    assert out["available"] and out["latest"]["night"] == "2026-12-20" and len(out["nights"]) == 14
    assert [n["night"] for n in out["nights"]][:3] == ["2026-12-20", "2026-12-19", "2026-12-18"] and out["nights"][-1]["night"] == "2026-12-07"
    assert {n["night"]: n["status"] for n in out["nights"]}["2026-12-17"] == "red" and out["nights"][0]["totals"]["suites"] == 2
    assert len(nightshift_state.read_state(nights=3)["nights"]) == 3


def test_a_night_without_a_readable_summary_is_missing_and_never_the_latest(state):
    night(state, "2026-12-10")
    (state / "2026-12-11").mkdir()
    (state / "2026-12-12").mkdir()
    (state / "2026-12-12" / "summary.json").write_text("{not json")
    out = nightshift_state.read_state()
    assert [(n["night"], n["status"]) for n in out["nights"]] == [("2026-12-12", "missing"), ("2026-12-11", "missing"), ("2026-12-10", "green")]
    assert out["latest"]["night"] == "2026-12-10"


def test_the_early_risers_record_comes_with_the_latest_night(state):
    d = night(state, "2026-12-14", "red")
    (d / "early-riser.json").write_text(json.dumps({"state": "queued", "via": "loopd", "prompt": "p1"}))
    assert nightshift_state.read_state()["early_riser"] == {"state": "queued", "via": "loopd", "prompt": "p1"}


def test_the_explorer_serves_it(state, tmp_path):
    night(state, "2026-12-13")
    night(state, "2026-12-14", "red")
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    c = TestClient(me.make_app(path, None))
    r = c.get("/nightshift")
    assert r.status_code == 200 and r.json()["latest"]["night"] == "2026-12-14" and [n["status"] for n in r.json()["nights"]] == ["red", "green"]
    assert len(c.get("/nightshift?nights=1").json()["nights"]) == 1
    assert c.get("/nightshift?nights=x").status_code == 422


def test_the_explorer_answers_before_any_night_has_run(state, tmp_path):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    r = TestClient(me.make_app(path, None)).get("/nightshift")
    assert r.status_code == 200 and r.json()["available"] is False


def test_the_hive_serves_the_same_answer(state, tmp_path):
    from total_recall.hive_server import make_hive_app

    night(state, "2026-12-14", "blocked")
    with TestClient(make_hive_app(str(tmp_path / "hive.db"))) as c:
        r = c.get("/api/nightshift")
        assert r.status_code == 200 and r.json() == nightshift_state.read_state()
        assert r.json()["latest"]["status"] == "blocked"


def test_a_guest_may_not_read_it(monkeypatch):
    from total_recall import people

    guest = {"role": people.GUEST, "projects": ["p"]}
    assert people.may(guest, "GET", "/nightshift") is False and people.may({"role": people.OWNER}, "GET", "/nightshift") is True
