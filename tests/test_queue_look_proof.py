"""The merge queue that keeps itself, look before you file, and done means proven (merge_queue.py, similar.py, proof.py)."""
import json
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from total_recall import merge_queue, people, proof, similar, task_prs
from total_recall.hive_server import make_hive_app

AI = {"X-TR-Agent": "claude-opus-5-6"}


@pytest.fixture
def hive(tmp_path, monkeypatch):
    for k in ("HIVE_SECRET", "HIVE_ADMIN_TOKEN", "HIVE_READ_TOKEN", "TR_SERVER_MODE"):
        monkeypatch.delenv(k, raising=False)
    db = str(tmp_path / "t.db")
    with TestClient(make_hive_app(db)) as c:
        c.db = db
        yield c


def card(c, title, project="app", text="**Accept.** It works.", **meta):
    r = c.post("/api/tasks", json={"title": title, "project": project, "description": text, "metadata": meta})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def age(c, cid, seconds):
    conn = sqlite3.connect(c.db)
    conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (time.time() - seconds, cid))
    conn.commit()
    conn.close()


def pr(n, state="green", repo="o/app", **more):
    return {"repo": repo, "number": n, "url": f"https://github.com/{repo}/pull/{n}", "title": f"PR {n}", "state": state, "base": "main", "head": f"b{n}", **more}


def guest(db, project="app"):
    _p, token = people.add_person(db, "Sam", "guest", [project])
    return {"Authorization": f"Bearer {token}"}


# ── the merge queue ──────────────────────────────────────────────────────────────────────────────────────────────────────
def test_ready_ones_first_and_a_stack_keeps_its_order():
    snap = {"at": time.time(), "repos": ["o/app", "a/zed"], "prs": [
        pr(1, "red"), pr(2, "green"), pr(3, "green", base="b1"), pr(9, "draft", repo="a/zed"), pr(8, "green", repo="a/zed")]}
    q = task_prs.queue([], snap, True)
    assert [(r["number"], r["ready"]) for r in q] == [(8, True), (2, True), (1, False), (3, False), (9, False)]
    assert q[3]["needs"] == "#1 first, then merge it"


def test_a_merged_pull_request_leaves_the_queue_without_the_card_being_touched(hive):
    cid = card(hive, "Faster search", prs=[{"repo": "o/app", "number": 5, "url": "https://github.com/o/app/pull/5", "state": "green"}])
    assert [r["number"] for r in hive.get("/api/prs").json()["queue"]] == [5]
    assert hive.get("/api/prs").json()["checked_at"] is None and hive.get("/api/prs").json()["stale"] is True
    assert hive.post("/api/prs", json={"repos": ["o/app"], "prs": [pr(6)]}).json() == {"saved": 1, "repos": 1}
    got = hive.get("/api/prs").json()
    assert [(r["number"], r["card"]) for r in got["queue"]] == [(6, None)] and got["ready"] == 1 and got["stale"] is False
    assert hive.get(f"/api/tasks/{cid}").json()["metadata"]["prs"][0]["state"] == "green"      # only read, never changed


def test_a_repository_that_could_not_be_read_keeps_what_the_cards_say(hive):
    card(hive, "Faster search", prs=[{"repo": "o/other", "number": 5, "url": "https://github.com/o/other/pull/5", "state": "green"}])
    hive.post("/api/prs", json={"repos": ["o/app"], "prs": []})
    assert [r["number"] for r in hive.get("/api/prs").json()["queue"]] == [5]


def test_an_old_answer_says_so(hive):
    merge_queue.save(hive.db, {"repos": ["o/app"], "prs": [pr(1)]}, "t")
    assert merge_queue.read(hive.db, [], True)["stale"] is False
    assert merge_queue.read(hive.db, [], True, now=time.time() + 3700)["stale"] is True


def test_somebody_on_one_board_never_sees_a_pull_request_no_card_names(hive):
    card(hive, "Faster search", prs=[{"repo": "o/app", "number": 5, "state": "green", "url": "https://github.com/o/app/pull/5"}])
    hive.post("/api/prs", json={"repos": ["o/app"], "prs": [pr(5), pr(6, title="secret plan")]})
    sam = guest(hive.db)
    got = hive.get("/api/prs?project=app", headers=sam)
    assert got.status_code == 200 and [r["number"] for r in got.json()["queue"]] == [5] and "secret plan" not in got.text
    assert "secret plan" not in hive.get("/api/prs", headers=sam).text
    assert hive.post("/api/prs", json={"repos": [], "prs": []}, headers=sam).status_code == 403


@pytest.mark.parametrize("body", [{}, {"repos": ["o/app"], "prs": [pr(1, repo="o/not-asked")]}, {"repos": ["o/app"], "prs": [pr(1, "purple")]},
                                  {"repos": ["o/app"], "prs": [{**pr(1), "url": "javascript:alert(1)"}]}])
def test_a_snapshot_that_makes_no_sense_is_refused(hive, body):
    assert hive.post("/api/prs", json=body).status_code == 422


# ── look before you file ─────────────────────────────────────────────────────────────────────────────────────────────────
def alike(c, title, headers=None, **more):
    r = c.post("/api/tasks/similar", json={"title": title, **more}, headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()["similar"]


def filler(c):
    for t in ("Rotate the signing key", "Dark mode for the settings page", "Invoices as a PDF", "Weekly digest email", "Faster login on a slow phone",
              "Map of the warehouses", "Translate the help texts", "Archive old projects"):
        card(c, t)


def test_a_twin_is_found_in_other_words_order_and_endings(hive):
    filler(hive)
    cid = card(hive, "Export the project list as CSV")
    got = alike(hive, "CSV export for projects lists")
    assert got[0]["id"] == cid and got[0]["close"] is True and got[0]["became"] == "to do"
    assert alike(hive, "Paint the bicycle shed") == []


def test_what_became_of_it_is_told(hive):
    filler(hive)
    rid = card(hive, "Export the project list as CSV")
    hive.post(f"/api/tasks/{rid}/act", json={"action": "trash", "text": "nobody uses it"})
    did = card(hive, "Decide: keep deleted invoices for 7 or 30 days?", kind="decide", options=[{"key": "a", "label": "30 days"}, {"key": "b", "label": "7 days"}],
               recommended="a")
    hive.post(f"/api/tasks/{did}/decide", json={"choice": "a", "by": "Ada"})
    assert alike(hive, "Export project list to CSV")[0]["became"].startswith("rejected")
    got = alike(hive, "How long to keep deleted invoices: 7 or 30 days")[0]
    assert got["id"] == did and got["became"] == "decided: 30 days"


def test_only_cards_on_your_own_boards_are_shown(hive):
    filler(hive)
    card(hive, "Buy the Contoso company", project="board-room")
    sam = guest(hive.db)
    assert alike(hive, "Buy the Contoso company")[0]["project"] == "board-room"
    assert alike(hive, "Buy the Contoso company", headers=sam) == []


def test_a_changed_card_is_read_again(hive):
    filler(hive)
    cid = card(hive, "Something else entirely")
    assert alike(hive, "Export invoices to the accountant") == [] or alike(hive, "Export invoices to the accountant")[0]["id"] != cid
    hive.patch(f"/api/tasks/{cid}", json={"title": "Export invoices to the accountant"})
    assert alike(hive, "Export invoices to the accountant")[0]["id"] == cid


def test_a_few_thousand_cards_are_quick(tmp_path):
    from total_recall import task_ops
    db = str(tmp_path / "big.db")
    with TestClient(make_hive_app(db)):
        pass
    conn = sqlite3.connect(db)
    for i in range(2000):
        task_ops.add(conn, f"Card number {i} about topic {i % 37} and area {i % 11}", "text " * 60, 100, {"project": "app"})
    conn.close()
    t = time.time()
    similar.similar(db, "Card about topic 12 and area 3")
    assert time.time() - t < 2.0


# ── done means proven ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_an_ai_cannot_close_a_card_without_proof_and_is_told_what_to_do(hive):
    cid = card(hive, "Faster search")
    r = hive.patch(f"/api/tasks/{cid}", json={"status": "done"}, headers=AI)
    assert r.status_code == 422 and "evidence" in r.json()["detail"] and hive.get(f"/api/tasks/{cid}").json()["status"] == "todo"
    assert hive.patch(f"/api/tasks/{cid}", json={"status": "needs-review"}, headers=AI).status_code == 200      # handing in is always free
    hive.post(f"/api/tasks/{cid}/comments", json={"kind": "note", "body": "I am done", "author": "x"}, headers=AI)
    assert hive.patch(f"/api/tasks/{cid}", json={"status": "done"}, headers=AI).status_code == 422              # a note is not evidence
    hive.post(f"/api/tasks/{cid}/comments", json={"kind": "evidence", "body": "p95 is 40 ms", "author": "x"}, headers=AI)
    assert hive.patch(f"/api/tasks/{cid}", json={"status": "done"}, headers=AI).status_code == 200


def test_a_file_or_a_merged_pull_request_is_proof_too(hive):
    a = card(hive, "With a file")
    hive.post(f"/api/tasks/{a}/attachments?name=x.png", content=b"\x89PNG\r\n\x1a\n" + b"0" * 32, headers=AI)
    b = card(hive, "With a merge", prs=[{"repo": "o/app", "number": 1, "state": "merged"}])
    n = card(hive, "With an open one", prs=[{"repo": "o/app", "number": 2, "state": "green"}])
    assert [hive.patch(f"/api/tasks/{i}", json={"status": "done"}, headers=AI).status_code for i in (a, b, n)] == [200, 200, 422]


def test_people_automation_and_a_caller_without_a_name_are_not_held_to_it(hive):
    for headers in ({}, {"X-TR-Agent": "pr-sync"}):
        assert hive.patch(f"/api/tasks/{card(hive, 'A card')}", json={"status": "done"}, headers=headers).status_code == 200


def test_the_way_round_is_written_down(hive):
    cid = card(hive, "Faster search")
    assert hive.patch(f"/api/tasks/{cid}", json={"status": "done"}, headers={**AI, "X-TR-Anyway": "nothing to show: a typo"}).status_code == 200
    assert any("Closed without proof" in c["body"] and "a typo" in c["body"] for c in hive.get(f"/api/tasks/{cid}/comments").json()["results"])


def test_an_admin_can_switch_the_rule_off(hive):
    from total_recall import board_settings
    board_settings.put(hive.db, proof.SETTING, {"on": False})
    assert hive.patch(f"/api/tasks/{card(hive, 'A card')}", json={"status": "done"}, headers=AI).status_code == 200


# ── loose ends ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def groups(c, project=None, headers=None):
    r = c.get("/api/loose-ends" + (f"?project={project}" if project else ""), headers=headers or {})
    assert r.status_code == 200, r.text
    return {g["key"]: [x["id"] for x in g["cards"]] for g in r.json()["groups"]}


def make_loose(c):
    merged = card(c, "Merged work", prs=[{"repo": "o/app", "number": 1, "state": "merged"}])
    half = card(c, "Half merged", prs=[{"repo": "o/app", "number": 2, "state": "merged"}, {"repo": "o/app", "number": 3, "state": "red"}])
    left = card(c, "Left behind")
    today = card(c, "Started today")
    held = card(c, "Held right now")
    for i in (merged, half, left, today):
        c.patch(f"/api/tasks/{i}", json={"status": "in-progress"})
    c.post(f"/api/tasks/{held}/claim?agent=claude-opus-5-6")
    quick = card(c, "Closed with a word")
    c.patch(f"/api/tasks/{quick}", json={"status": "done"}, headers={**AI, "X-TR-Anyway": "trust me"})
    by_hand = card(c, "Closed by a person")
    c.patch(f"/api/tasks/{by_hand}", json={"status": "done"})
    for i in (merged, left, held):
        age(c, i, 2 * 86400)
    return merged, left, quick


def test_loose_ends_are_the_cards_whose_status_is_not_true(hive):
    merged, left, quick = make_loose(hive)
    assert groups(hive) == {"landed": [merged], "unheld": [left], "unproven": [quick]}
    assert groups(hive, "elsewhere") == {}


def test_putting_them_right_is_one_bulk_change_that_one_call_undoes(hive):
    merged, left, _quick = make_loose(hive)
    plan = hive.post("/api/loose-ends", json={"key": "landed"}).json()
    assert plan["applied"] is False and plan["count"] == 1 and hive.get(f"/api/tasks/{merged}").json()["status"] == "in-progress"
    did = hive.post("/api/loose-ends", json={"key": "landed", "apply": True}).json()
    back = hive.post("/api/loose-ends", json={"key": "unheld", "ids": [left, merged], "apply": True}).json()
    assert back["count"] == 1                                           # merged is no loose end of that kind: it is left alone
    assert [hive.get(f"/api/tasks/{i}").json()["status"] for i in (merged, left)] == ["done", "todo"]
    for batch in (did["batch"], back["batch"]):
        assert hive.post(f"/api/bulk/{batch}/undo").status_code == 200
    assert [hive.get(f"/api/tasks/{i}").json()["status"] for i in (merged, left)] == ["in-progress", "in-progress"]


def test_a_card_that_is_right_again_is_left_alone(hive):
    _merged, left, _quick = make_loose(hive)
    hive.post(f"/api/tasks/{left}/claim?agent=claude-sonnet-5-6")
    r = hive.post("/api/loose-ends", json={"key": "unheld", "ids": [left], "apply": True})
    assert r.status_code == 422 and hive.get(f"/api/tasks/{left}").json()["status"] == "in-progress"
    assert hive.post("/api/loose-ends", json={"key": "unproven", "apply": True}).status_code == 422


def test_a_decision_is_never_a_loose_end(hive):
    cid = card(hive, "Decide: a or b?", kind="decide", options=[{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], recommended="a")
    hive.patch(f"/api/tasks/{cid}", json={"status": "in-progress"})
    age(hive, cid, 5 * 86400)
    assert groups(hive) == {}


def test_somebody_on_one_board_sees_its_loose_ends_and_cannot_change_them(hive):
    make_loose(hive)
    other = card(hive, "Contoso takeover", project="board-room")
    hive.patch(f"/api/tasks/{other}", json={"status": "in-progress"})
    age(hive, other, 3 * 86400)
    sam = guest(hive.db)
    assert other in groups(hive)["unheld"] and other not in json.dumps(groups(hive, "app", sam))
    assert "Contoso" not in hive.get("/api/loose-ends", headers=sam).text
    assert hive.post("/api/loose-ends", json={"key": "unheld", "apply": True}, headers=sam).status_code == 403


def test_a_card_whose_pull_request_is_open_is_not_left_behind(hive):
    waits = card(hive, "Waits in its pull request", prs=[{"repo": "o/app", "number": 1, "state": "red"}])
    dropped = card(hive, "Its pull request was closed", prs=[{"repo": "o/app", "number": 2, "state": "closed"}])
    for i in (waits, dropped):
        hive.patch(f"/api/tasks/{i}", json={"status": "in-progress"})
        age(hive, i, 3 * 86400)
    assert groups(hive) == {"unheld": [dropped]}
