"""Many cards at once (bulk.py): a dry run first, a reason on every card, an undo; and whose the cards of one import are."""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import people, task_ops  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402

DAY = datetime.fromtimestamp(time.time(), timezone.utc).strftime("%Y-%m-%d")
OP = {"Authorization": "Bearer op", "X-TR-Agent": "claude-opus-5-6"}


@pytest.fixture()
def hive(tmp_path, monkeypatch):
    monkeypatch.setenv("HIVE_SECRET", "op")
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    db = str(tmp_path / "bulk.db")
    _, tok = people.add_person(db, name="Ada", role=people.MAINTAINER, projects=["web"])
    _, part = people.add_person(db, name="Bo", role=people.ADMIN, projects=["web"])
    people.add_person(db, name="Sam", role=people.VIEWER, projects=["web"])
    with TestClient(make_hive_app(db)) as h:
        h.db, h.ada, h.bo = db, {"Authorization": f"Bearer {tok}"}, {"Authorization": f"Bearer {part}"}
        yield h


def card(h, title="A card", status=None, **meta):
    i = h.post("/api/tasks", json={"title": title, "project": "web", "priority": 50, "metadata": meta}, headers=OP).json()["id"]
    if status:
        h.patch(f"/api/tasks/{i}", json={"status": status}, headers=OP)
    return i


def get(h, i):
    return h.get(f"/api/tasks/{i}", headers=OP).json()


def bulk(h, changes, apply=False, **kw):
    return h.post("/api/bulk", json={"changes": changes, "reason": "triage", "apply": apply, **kw}, headers=OP)


def plain(t):
    return {k: t[k] for k in ("title", "description", "status", "priority", "metadata")}


def test_a_dry_run_writes_nothing(hive):
    i = card(hive)
    before, notes = get(hive, i), hive.get(f"/api/tasks/{i}/comments", headers=OP).json()["count"]
    r = bulk(hive, [{"id": i[:8], "status": "rejected", "priority": 9}]).json()
    assert r["applied"] is False and r["count"] == 1 and r["cards"][0]["change"]["status"] == {"from": "todo", "to": "rejected"}
    assert get(hive, i) == before and hive.get(f"/api/tasks/{i}/comments", headers=OP).json()["count"] == notes
    assert hive.get("/api/bulk", headers=OP).json()["batches"] == []


def test_applied_then_undone_leaves_the_cards_as_they_were(hive):
    a, b = card(hive, "One", badge="bug"), card(hive, "Two")
    was = [plain(get(hive, x)) for x in (a, b)]
    r = bulk(hive, [{"id": a, "status": "rejected", "metadata": {"badge": None, "verdict": {"verdict": "obsolete"}}, "reason": "the screen is gone"},
                    {"id": b, "priority": 5, "metadata": {"verdict": {"verdict": "keep"}}}], apply=True).json()
    assert r["applied"] and r["count"] == 2 and get(hive, a)["status"] == "rejected" and get(hive, b)["priority"] == 5
    note = hive.get(f"/api/tasks/{a}/comments", headers=OP).json()["results"][-1]
    assert "the screen is gone" in note["body"] and note["who"]["ai"] == "Opus 5.6"
    u = hive.post(f"/api/bulk/{r['batch']}/undo", headers=OP).json()
    assert u["count"] == 2 and [plain(get(hive, x)) for x in (a, b)] == was
    assert hive.post(f"/api/bulk/{r['batch']}/undo", headers=OP).status_code == 422                  # once
    assert hive.get("/api/bulk", headers=OP).json()["batches"][0]["undone_at"]


def test_undo_keeps_what_somebody_changed_since(hive):
    a, b = card(hive, "One"), card(hive, "Two")
    batch = bulk(hive, [{"id": x, "priority": 5} for x in (a, b)], apply=True).json()["batch"]
    hive.patch(f"/api/tasks/{a}", json={"priority": 7}, headers=OP)
    u = hive.post(f"/api/bulk/{batch}/undo", headers=OP).json()
    assert u["count"] == 1 and u["left_out"][0]["id"] == a and (get(hive, a)["priority"], get(hive, b)["priority"]) == (7, 50)


def test_what_is_a_person_s_or_held_is_left_out(hive):
    opts = {"options": [{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], "recommended": "a"}
    decision, held, fine = card(hive, "Pick", kind="decide", **opts), card(hive, "Held"), card(hive, "Fine")
    hive.post(f"/api/tasks/{held}/claim?agent=bot", headers=OP)
    r = bulk(hive, [{"id": decision, "status": "rejected"}, {"id": held, "priority": 1}, {"id": fine, "priority": 1}, {"id": fine, "priority": 2},
                    {"id": "ffffffff"}, {"id": fine, "metadata": {"decision": {}}}, {"id": fine, "description": "x"}, {"id": fine, "status": "in-progress"}],
             apply=True).json()
    why = " | ".join(x["left_out"] for x in r["left_out"])
    assert r["count"] == 1 and len(r["left_out"]) == 7
    for words in ("a person's to close", "held by bot", "named twice", "no such card", "cannot be changed in bulk", "not description", "status is one of"):
        assert words in why
    assert get(hive, decision)["status"] == "todo" and get(hive, held)["priority"] == 50


def test_one_failure_writes_nothing_at_all(hive, monkeypatch):
    a, b = card(hive, "One"), card(hive, "Two")
    from total_recall import bulk as mod
    real, seen = mod._write, []

    def broken(conn, i, fields, by):
        seen.append(i)
        if len(seen) == 2:
            raise ValueError("the disk is full")
        real(conn, i, fields, by)
    monkeypatch.setattr(mod, "_write", broken)
    with pytest.raises(ValueError):
        bulk(hive, [{"id": a, "priority": 1}, {"id": b, "priority": 1}], apply=True)
    assert get(hive, a)["priority"] == 50 and hive.get("/api/bulk", headers=OP).json()["batches"] == []


def test_only_an_admin_of_every_board(hive):
    i = card(hive)
    for who in (hive.ada, hive.bo):
        assert hive.post("/api/bulk", json={"changes": [{"id": i, "priority": 1}], "reason": "x", "apply": True}, headers=who).status_code == 403
        assert hive.post("/api/attributions", json={}, headers=who).status_code == 403
    assert bulk(hive, [{"id": i, "priority": 1}], reason=" ").status_code == 422


# ── whose the cards of one import are ───────────────────────────────────────────────────────────────────────────────────
def old(db, created_by, days_ago, **meta):
    conn = sqlite3.connect(db)
    i = task_ops.add(conn, f"{created_by} {days_ago}", "", 10, {"project": "web", "created_by": created_by, **meta})
    conn.execute("UPDATE tasks SET created_at = ?, updated_at = ? WHERE id = ?", (time.time() - days_ago * 86400,) * 2 + (i,))
    conn.commit()
    conn.close()
    return i


def day(days_ago):
    return datetime.fromtimestamp(time.time() - days_ago * 86400, timezone.utc).strftime("%Y-%m-%d")


def attribute(h, apply=False, **kw):
    return h.post("/api/attributions", json={"source": "trello", "until": day(5), "person": "Sam", "reason": "Sam wrote these in Trello", "apply": apply, **kw}, headers=OP)


def test_an_import_becomes_a_person_s_up_to_a_date_and_back(hive):
    mine, later = old(hive.db, "trello-sync", 5, trello_id="1"), old(hive.db, "trello-sync", 2, trello_id="2")
    linked = old(hive.db, "claude-sonnet-5-5", 9, trello_id="3")                # made here, only linked: not the import's
    dry = attribute(hive).json()
    assert (dry["applied"], dry["count"], dry["imported_later"], dry["only_linked"]) == (False, 1, 1, 1)
    assert get(hive, mine)["who"]["made"]["text"] == "Import: Trello"
    touched = get(hive, mine)["updated_at"]
    r = attribute(hive, apply=True).json()
    m = get(hive, mine)["who"]["made"]
    assert m["text"] == "Sam, imported from Trello" and m["basis"] == "admin" and "ai" not in m and "not signed in" in m["how"] and "Sam wrote" in m["how"]
    assert get(hive, mine)["updated_at"] == touched                             # saying whose it is does not make it fresh work
    assert get(hive, later)["who"]["made"]["text"] == "Import: Trello" and "person" not in get(hive, linked)["who"]["made"]
    counts = hive.get("/api/who?project=web", headers=OP).json()
    assert counts["people"] == [{"name": "Sam", "count": 1}] and counts["imports_without_a_person"] == [{"name": "trello", "count": 1}]
    assert attribute(hive, apply=True).json()["count"] == 0                     # its record names a person now
    assert hive.post(f"/api/bulk/{r['batch']}/undo", headers=OP).json()["count"] == 1
    assert get(hive, mine)["who"]["made"]["text"] == "Import: Trello"


def test_an_import_made_tomorrow_is_nobody_s(hive):
    old(hive.db, "trello-sync", 5)
    attribute(hive, apply=True)
    new = card(hive, "New import", created_by="trello-sync")
    assert "Sam" not in str(get(hive, new)["who"])


def test_the_date_the_person_and_the_reason_are_needed(hive):
    for bad in ({"until": ""}, {"until": "soon"}, {"until": "2999-01-01"}, {"person": ""}, {"reason": ""}, {"source": ""}):
        assert attribute(hive, **bad).status_code == 422, bad


def test_a_card_that_names_its_person_is_never_taken_over(hive):
    hive.post("/api/tasks", json={"title": "Ada ran it", "metadata": {"created_by": "trello-sync"}}, headers=hive.ada)
    r = attribute(hive, until=DAY, apply=True).json()
    assert r["count"] == 0 and "already names Ada" in r["left_out"][0]["left_out"]


# ── title, epic, what it waits for, and text around the description ─────────────────────────────────────────────────────
def test_title_epic_blockers_and_text_change_together_and_go_back(hive):
    first, a = card(hive, "First this"), card(hive, "Old title", epic="A", badge="bug")
    hive.patch(f"/api/tasks/{a}", json={"description": "**Accept.** It opens."}, headers=OP)
    was = plain(get(hive, a))
    change = {"id": a, "title": "New title", "epic": "B", "blocked_by": [first[:8]], "horizon": "Now", "value": "4", "waits_for_pr": "acme/web#7",
              "above": "Why this matters.", "below": "See also the header."}
    dry = bulk(hive, [change]).json()["cards"][0]["change"]
    assert dry["title"] == {"from": "Old title", "to": "New title"} and set(dry["metadata"]) == {"epic", "blocked_by", "horizon", "value", "waits_for_pr"}
    assert "above the description" in dry["above"][0] and plain(get(hive, a)) == was
    r = bulk(hive, [change], apply=True).json()
    t = get(hive, a)
    assert t["title"] == "New title" and t["description"] == "Why this matters.\n\n**Accept.** It opens.\n\nSee also the header."
    assert t["metadata"]["blocked_by"] == [first] and (t["metadata"]["epic"], t["metadata"]["value"], t["metadata"]["horizon"]) == ("B", 4, "now")
    assert "nothing would change" in bulk(hive, [change]).json()["left_out"][0]["left_out"]                     # sent twice, added once
    assert hive.post(f"/api/bulk/{r['batch']}/undo", headers=OP).json()["count"] == 1 and plain(get(hive, a)) == was


def test_undo_goes_field_by_field_and_says_what_it_left(hive):
    a, b = card(hive, "One", epic="A"), card(hive, "Two")
    batch = bulk(hive, [{"id": a, "title": "One, renamed", "epic": "B", "below": "A block."}, {"id": b, "below": "A block."}], apply=True).json()["batch"]
    hive.patch(f"/api/tasks/{a}", json={"title": "Sam's title", "description": "Sam's line.\n\nA block. And more."}, headers=OP)
    hive.patch(f"/api/tasks/{b}", json={"description": "Rewritten."}, headers=OP)
    u = hive.post(f"/api/bulk/{batch}/undo", headers=OP).json()
    assert u["count"] == 1 and u["cards"][0]["kept"] == ["title"] and "the text put below" in u["left_out"][0]["left_out"]
    t = get(hive, a)
    assert (t["title"], t["metadata"]["epic"], t["description"]) == ("Sam's title", "A", "Sam's line.\n\n And more.")
    assert "undone in part" in hive.get(f"/api/tasks/{a}/comments", headers=OP).json()["results"][-1]["body"]


def test_no_card_ends_up_waiting_for_itself(hive):
    a, b, c = card(hive, "A"), card(hive, "B"), card(hive, "C")
    hive.patch(f"/api/tasks/{b}", json={"metadata": {"blocked_by": [a]}}, headers=OP)
    r = bulk(hive, [{"id": c, "blocked_by": [b]}, {"id": a, "blocked_by": [c]}, {"id": c, "blocked_by": ["ffffffff"]}, {"id": b, "blocked_by": 4}]).json()
    assert r["count"] == 1 and "it would wait for itself" in r["left_out"][0]["left_out"]
    assert "waits for no" not in str(r) and any("no card ffffffff" in x["left_out"] for x in r["left_out"]) and any("list of card ids" in x["left_out"] for x in r["left_out"])
    # judged on the backlog after the whole batch: turning an order round is no circle, whichever card comes first
    batch = bulk(hive, [{"id": a, "blocked_by": [b]}, {"id": b, "blocked_by": []}], apply=True).json()
    assert batch["count"] == 2
    assert hive.post(f"/api/bulk/{batch['batch']}/undo", headers=OP).json()["left_out"] == []
    assert get(hive, b)["metadata"]["blocked_by"] == [a] and "blocked_by" not in get(hive, a)["metadata"]


def test_undo_does_not_close_a_circle_that_came_since(hive):
    a, b = card(hive, "A"), card(hive, "B")
    hive.patch(f"/api/tasks/{b}", json={"metadata": {"blocked_by": [a]}}, headers=OP)
    batch = bulk(hive, [{"id": b, "blocked_by": None, "priority": 3}], apply=True).json()["batch"]
    hive.patch(f"/api/tasks/{a}", json={"metadata": {"blocked_by": [b]}}, headers=OP)
    u = hive.post(f"/api/bulk/{batch}/undo", headers=OP).json()
    assert "wait for itself" in u["cards"][0]["kept"][0] and "blocked_by" not in get(hive, b)["metadata"] and get(hive, b)["priority"] == 50


def test_bulk_text_and_titles_keep_the_rules_of_a_card(hive):
    a = card(hive, "A")
    key = "ghp_" + "a1B2" * 9
    bulk(hive, [{"id": a, "below": f"Use {key}"}], apply=True)
    assert key not in get(hive, a)["description"]
    r = bulk(hive, [{"id": a, "title": "DECIDE: which"}, {"id": a, "title": "  "}, {"id": a, "above": 3}, {"id": a, "waits_for_pr": "that one"}]).json()
    why = " | ".join(x["left_out"] for x in r["left_out"])
    assert r["count"] == 0 and all(w in why for w in ("make a decision", "line of text", "above and below are text", "owner/repo#12"))
