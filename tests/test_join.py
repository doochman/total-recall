"""Joining a card into another that is the same work (task_join.py): what moves, what is refused, who may, and the undo."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import people  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import memory_explorer as me  # noqa: E402

OP = {"Authorization": "Bearer op", "X-TR-Agent": "claude-opus-5-6", "X-TR-Person": "Maya"}
SAM = {"Authorization": "Bearer op", "X-TR-Agent": "sam-bot", "X-TR-Person": "Sam"}


@pytest.fixture()
def hive(tmp_path, monkeypatch):
    monkeypatch.setenv("HIVE_SECRET", "op")
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    db = str(tmp_path / "join.db")
    toks = {r: people.add_person(db, name=n, role=r, projects=["web"])[1] for r, n in
            ((people.VIEWER, "Vic"), (people.GUEST, "Gus"), (people.MAINTAINER, "Priya"), (people.ADMIN, "Ann"))}
    monkeypatch.setattr(me, "_db_path_global", db)
    with TestClient(make_hive_app(db)) as h, TestClient(me.make_app(db), follow_redirects=False) as b:
        h.db, h.board, h.as_ = db, b, {r: {"Authorization": f"Bearer {t}"} for r, t in toks.items()}
        yield h


def card(h, title, text="", project="web", **meta):
    r = h.post("/api/tasks", json={"title": title, "project": project, "description": text, "metadata": meta}, headers=OP)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def get(h, i):
    return h.get(f"/api/tasks/{i}", headers=OP).json()


def plain(t):
    return {k: t[k] for k in ("title", "description", "status", "priority", "metadata")}


def notes(h, i):
    return [n["body"] for n in h.get(f"/api/tasks/{i}/comments", headers=OP).json()["results"]]


def join(h, a, b, headers=OP, **kw):
    return h.post(f"/api/tasks/{a}/join", json={"into": b, **kw}, headers=headers)


def files(h, i):
    return h.get(f"/api/tasks/{i}/attachments", headers=OP).json()["results"]


def test_everything_moves_and_undo_puts_everything_back(hive):
    need, shut = card(hive, "First this"), card(hive, "Closed already")
    hive.patch(f"/api/tasks/{shut}", json={"status": "done"}, headers={**OP, "X-TR-Anyway": "this test is about something else"})
    stays = card(hive, "Dark mode", "**Accept.** It is dark.", prs=["acme/web#1"])
    twin = card(hive, "A dark theme", "Asked for twice.", blocked_by=[need, shut], prs=["ACME/web#1", "acme/web#2"], waits_for_pr="acme/web#5")
    waiting = card(hive, "Dark icons", blocked_by=[twin])
    pic = hive.post(f"/api/tasks/{twin}/attachments?name=a.png", content=b"png", headers=OP).json()["id"]
    hive.patch(f"/api/tasks/{twin}", json={"description": f"Asked for twice. ![shot](/attachments/{pic})"}, headers=OP)
    was = {i: plain(get(hive, i)) for i in (stays, twin, waiting)}

    dry = join(hive, twin, stays, dry_run=True).json()
    assert dry["joined"] is False and (dry["blockers_moved"], dry["now_waiting"], dry["files_linked"], dry["prs_moved"]) == (1, 1, 1, 1)
    assert {i: plain(get(hive, i)) for i in was} == was and files(hive, stays) == []

    assert join(hive, twin[:8], stays[:8], reason="Same screen.").json()["joined"] is True
    s, t = get(hive, stays), get(hive, twin)
    assert s["description"].startswith("**Accept.** It is dark.") and f"From `{twin[:8]}`: A dark theme" in s["description"]
    assert s["metadata"]["blocked_by"] == [need] and [p["number"] for p in s["metadata"]["prs"]] == [1, 2]
    link = files(hive, stays)[0]
    assert link["sha256"] == files(hive, twin)[0]["sha256"] and f"/attachments/{link['id']}" in s["description"]      # one file, two cards
    assert t["status"] == "rejected" and t["metadata"]["joined_into"] == stays
    assert get(hive, waiting)["metadata"]["blocked_by"] == [stays]          # not set free by the closing of the twin
    assert any("Joined into" in n and "Same screen." in n for n in notes(hive, twin)) and any("joined into this card" in n for n in notes(hive, stays))

    u = hive.post(f"/api/tasks/{twin}/join/undo", headers=OP).json()
    assert u["kept"] == [] and {i: plain(get(hive, i)) for i in was} == was and files(hive, stays) == [] and len(files(hive, twin)) == 1
    assert hive.post(f"/api/tasks/{twin}/join/undo", headers=OP).status_code == 409


def test_the_card_that_stays_must_be_open(hive):
    a, b, c = card(hive, "A"), card(hive, "B"), card(hive, "C")
    hive.patch(f"/api/tasks/{b}", json={"status": "done"}, headers={**OP, "X-TR-Anyway": "this test is about something else"})
    r = join(hive, a, b)
    assert r.status_code == 409 and "the card that stays is closed" in r.json()["detail"] and get(hive, a)["status"] == "todo"
    assert join(hive, a, c).status_code == 200
    r = join(hive, b, c)                                                    # what is closed already has nothing to join
    assert r.status_code == 409 and "nothing left to join" in r.json()["detail"]
    d = card(hive, "D")
    assert "join into that one instead" in join(hive, d, a).json()["detail"]


def test_no_circle_of_joins_or_of_waiting(hive):
    a, b = card(hive, "A"), card(hive, "B")
    assert join(hive, a, a).status_code == 422
    join(hive, a, b)
    hive.patch(f"/api/tasks/{a}", json={"status": "todo"}, headers=OP)      # opened again by hand
    assert "joined_into" not in get(hive, a)["metadata"]
    assert "circle" in join(hive, b, a).json()["detail"]
    # stays waits for mid, mid waits for twin: joined, stays and mid would wait for each other
    twin = card(hive, "Twin")
    mid = card(hive, "Mid", blocked_by=[twin])
    stays = card(hive, "Stays", blocked_by=[mid])
    r = join(hive, twin, stays)
    assert r.status_code == 409 and "circle" in r.json()["detail"] and mid[:8] in r.json()["detail"]
    # waiting for the card itself is not a circle: that wait is over
    x = card(hive, "X")
    y = card(hive, "Y", blocked_by=[x])
    assert join(hive, x, y).json()["no_longer_waits"] is True and get(hive, y)["metadata"]["blocked_by"] == []


@pytest.mark.parametrize("held", ["source", "target"])
def test_a_card_somebody_else_holds_is_left_alone(hive, held):
    a, b = card(hive, "A"), card(hive, "B")
    h = a if held == "source" else b
    assert hive.post(f"/api/tasks/{h}/claim?agent=sam-bot", headers=SAM).status_code == 200
    r = join(hive, a, b)
    assert r.status_code == 409 and "held by sam-bot" in r.json()["detail"] and get(hive, a)["description"] == ""
    assert join(hive, a, b, headers={"Authorization": "Bearer op"}).status_code == 409                # not saying who you are is no way in
    assert hive.board.post(f"/tasks/{a}/join", json={"into": b}, headers=hive.as_["maintainer"]).status_code == 409      # nor is the board
    assert join(hive, a, b, headers={**OP, "X-TR-Anyway": "Sam asked for it"}).status_code == 200
    assert any("Sam asked for it" in n for n in notes(hive, a))


def test_the_holder_may_and_the_hold_ends(hive):
    a, b = card(hive, "A"), card(hive, "B")
    hive.post(f"/api/tasks/{a}/claim?agent=sam-bot", headers=SAM)
    assert join(hive, a, b, headers=SAM).status_code == 200
    hive.post(f"/api/tasks/{a}/join/undo", headers=SAM)
    t = get(hive, a)
    assert t["status"] == "todo" and "claimed_by" not in t["metadata"]


def test_undo_leaves_what_somebody_changed_since_and_says_so(hive):
    x, a, b = card(hive, "X"), card(hive, "A", "words of a"), card(hive, "B", "words of b")
    w = card(hive, "W", blocked_by=[a])
    join(hive, a, b)
    hive.patch(f"/api/tasks/{b}", json={"description": get(hive, b)["description"].replace("words of a", "better words")}, headers=OP)
    hive.patch(f"/api/tasks/{w}", json={"metadata": {"blocked_by": [b, x]}}, headers=OP)
    kept = " | ".join(hive.post(f"/api/tasks/{a}/join/undo", headers=OP).json()["kept"])
    assert "joined text" in kept and w[:8] in kept
    assert "better words" in get(hive, b)["description"] and get(hive, w)["metadata"]["blocked_by"] == [b, x] and get(hive, a)["status"] == "todo"


def test_text_added_around_the_joined_part_survives_the_undo(hive):
    a, b, c = card(hive, "A", "of a"), card(hive, "B", "of b"), card(hive, "C", "of c")
    join(hive, a, b)
    join(hive, c, b)
    hive.patch(f"/api/tasks/{b}", json={"description": get(hive, b)["description"] + "\n\nA later line."}, headers=OP)
    assert hive.post(f"/api/tasks/{a}/join/undo", headers=OP).json()["kept"] == []
    d = get(hive, b)["description"]
    assert "of a" not in d and "of c" in d and d.endswith("A later line.")


def test_a_join_inside_a_join_is_undone_from_the_outside(hive):
    a, b, c = card(hive, "A"), card(hive, "B"), card(hive, "C")
    join(hive, a, b)
    join(hive, b, c)
    assert "undo that join first" in hive.post(f"/api/tasks/{a}/join/undo", headers=OP).json()["detail"]


def test_a_decision_a_request_and_another_board_are_refused(hive):
    opts = {"kind": "decide", "options": [{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], "recommended": "a"}
    d, w, o = card(hive, "Pick", **opts), card(hive, "Work"), card(hive, "Elsewhere", project="api")
    asked = card(hive, "Asked", request={"from_board": "api", "state": "waiting"})
    step = card(hive, "YOU: sign", kind="you")
    for a, b, words in ((d, w, "a decision"), (w, d, "a decision"), (asked, w, "another team's request"), (w, o, "different boards"), (step, w, "step")):
        r = join(hive, a, b)
        assert r.status_code == 422 and words in r.json()["detail"], r.text
    assert join(hive, w, "ffffffff").status_code == 404 and join(hive, w, "").status_code == 404


@pytest.mark.parametrize("role,want", [("viewer", 403), ("guest", 403), ("maintainer", 200), ("admin", 200)])
def test_who_may_join_on_the_board_and_through_the_hive(hive, role, want):
    for send, path in ((hive.board.post, "/tasks/{}/join"), (hive.post, "/api/tasks/{}/join")):
        a, b = card(hive, "A"), card(hive, "B")
        assert send(path.format(a), json={"into": b}, headers=hive.as_[role]).status_code == want
        assert send(path.format(a) + "/undo", json={}, headers=hive.as_[role]).status_code == want


def test_a_card_on_a_board_you_cannot_see_is_no_card(hive):
    mine, secret = card(hive, "Mine"), card(hive, "A secret plan", project="api")
    for r in (hive.board.post(f"/tasks/{mine}/join", json={"into": secret}, headers=hive.as_["maintainer"]), join(hive, mine, secret, headers=hive.as_["maintainer"])):
        assert r.status_code == 404 and "secret" not in r.text and "api" not in r.text
    assert join(hive, secret, mine, headers=hive.as_["maintainer"]).status_code == 404


def test_one_failure_writes_nothing(hive, monkeypatch):
    a, b = card(hive, "A", "of a"), card(hive, "B")
    from total_recall import task_notes
    monkeypatch.setattr(task_notes, "add_event", lambda *x: (_ for _ in ()).throw(RuntimeError("disk full")))
    with pytest.raises(RuntimeError):
        join(hive, a, b)
    monkeypatch.undo()
    assert get(hive, b)["description"] == "" and get(hive, a)["status"] == "todo"
