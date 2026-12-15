"""The trust ladder (total_recall.task_trust): autonomy per kind of work, earned from the ledger (card 6152dc29)."""
from __future__ import annotations

import pytest

ACCEPT = "**Accept.** true."


@pytest.fixture()
def hive(tmp_path):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    with TestClient(make_hive_app(str(tmp_path / "hive.db"))) as client:
        yield client


def first_try(hive, work_kind, tier="capable"):
    t = hive.post("/api/tasks", json={"title": "w", "project": "p", "description": ACCEPT, "metadata": {"work_kind": work_kind, "model_tier": tier}}).json()["id"]
    got = hive.post("/api/tasks/next?project=p&agent=bot").json()["task"]
    assert got["id"] == t
    hive.patch(f"/api/tasks/{t}", json={"status": "done"})
    return t


def row(hive, work_kind):
    return next(r for r in hive.get("/api/ladder?project=p").json()["rows"] if r["work_kind"] == work_kind)


def test_three_first_try_passes_lift_docs_to_level_two_but_not_features(hive):
    for _ in range(2):
        first_try(hive, "docs")
    assert row(hive, "docs")["level"] == 1 and row(hive, "docs")["next"] == "1 more first-try passes to level 2"
    first_try(hive, "docs")
    assert row(hive, "docs")["level"] == 2
    for _ in range(4):
        first_try(hive, "feature")
    assert row(hive, "feature")["level"] == 1 and "only docs, tests and generated" in row(hive, "feature")["next"]


def test_a_reopen_after_done_is_an_escape_and_moves_the_kind_down(hive):
    ids = [first_try(hive, "tests") for _ in range(3)]
    assert row(hive, "tests")["level"] == 2
    hive.patch(f"/api/tasks/{ids[0]}", json={"status": "todo"})          # it was not done after all
    r = row(hive, "tests")
    assert (r["level"], r["escapes"], r["streak"]) == (1, 1, 0)


def test_a_give_back_then_done_is_a_struggle_not_a_pass(hive):
    t = hive.post("/api/tasks", json={"title": "w", "project": "p", "description": ACCEPT, "metadata": {"work_kind": "docs"}}).json()["id"]
    hive.post("/api/tasks/next?project=p&agent=bot")
    hive.post(f"/api/tasks/{t}/release?agent=bot&reason=stuck")
    hive.post("/api/tasks/next?project=p&agent=bot2")
    hive.patch(f"/api/tasks/{t}", json={"status": "done"})
    r = row(hive, "docs")
    assert (r["passes"], r["struggles"], r["fails"]) == (0, 1, 0)


def test_open_cards_carry_the_level_of_their_kind(hive):
    for _ in range(3):
        first_try(hive, "docs")
    t = hive.post("/api/tasks", json={"title": "next docs", "project": "p", "description": ACCEPT, "metadata": {"work_kind": "docs", "model_tier": "capable"}}).json()["id"]
    assert hive.get("/api/ladder").json()["levels"][t] == 2


def test_a_green_pr_of_a_kind_at_level_two_is_a_one_minute_merge_in_the_inbox(hive):
    for _ in range(3):
        first_try(hive, "docs")
    t = hive.post("/api/tasks", json={"title": "more docs", "project": "p", "description": ACCEPT,
                                       "metadata": {"work_kind": "docs", "model_tier": "capable", "pr_state": "green",
                                                    "prs": [{"repo": "o/r", "number": 5, "state": "green"}]}}).json()["id"]
    inbox = hive.get("/api/inbox?project=p").json()
    item = next(i for i in inbox["items"] if i["id"] == t)
    assert item["trust_level"] == 2 and "earned level 2" in item["why"] and inbox["minutes"] == 1


def test_levels_are_recomputed_at_most_once_a_minute_on_a_busy_board(tmp_path, monkeypatch):
    """On a busy board every write changes the ledger; the inbox must not rebuild the whole ladder on each read."""
    from total_recall import task_events, task_trust
    db = str(tmp_path / "l.db")
    import sqlite3
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, description TEXT, status TEXT, priority INT, branch TEXT, "
                 "created_at REAL, updated_at REAL, metadata_json TEXT)")
    task_events.ensure(conn)
    conn.commit()
    conn.close()
    calls = []
    real = task_trust.ladder
    monkeypatch.setattr(task_trust, "ladder", lambda p, project=None: calls.append(p) or real(p, project))
    task_trust._CACHE.clear()
    task_trust.levels_cached(db, now=1000)
    task_events.post(db, "tool.tick", None, "test", {})                     # the ledger moved
    task_trust.levels_cached(db, now=1030)                                  # within the minute: no rebuild
    assert len(calls) == 1
    task_trust.levels_cached(db, now=1061)                                  # after it: rebuilt, once
    task_trust.levels_cached(db, now=1062)
    assert len(calls) == 2
    task_trust.levels_cached(db, now=1200)                                  # nothing new in the ledger: no rebuild
    assert len(calls) == 2
