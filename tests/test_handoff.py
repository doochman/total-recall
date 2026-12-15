"""The hand-in note (total_recall.task_handoff): closing a card with a summary writes one memory, linked to the card, and the context pack carries it."""
from __future__ import annotations

import pytest


@pytest.fixture()
def hive(tmp_path):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    with TestClient(make_hive_app(str(tmp_path / "hive.db"))) as client:
        yield client


def card(hive, title, desc="**Accept.** it works.", **meta):
    return hive.post("/api/tasks", json={"title": title, "project": "p", "description": desc, "metadata": meta}).json()["id"]


def test_a_summary_becomes_a_handoff_memory_found_by_its_card_tag_and_the_pack_of_a_dependent_card_carries_it(hive):
    dec = card(hive, "Decide: export format", kind="decide", options=[{"key": "a", "label": "CSV"}, {"key": "b", "label": "JSON"}], recommended="a")
    hive.post(f"/api/tasks/{dec}/decide", json={"choice": "a", "text": "spreadsheets"})
    base = card(hive, "Export writer", epic="X", blocked_by=[dec])
    hive.patch(f"/api/tasks/{base}", json={"status": "done"})
    r = hive.post(f"/api/tasks/{base[:8]}/handoff", json={"summary": "the writer lives in export/csv.py and quotes with RFC 4180",
                                                          "files": ["export/csv.py", "tests/test_csv.py"], "checks": ["pytest: 12 passed"], "by": "bot"})
    assert r.status_code == 200, r.text
    assert set(r.json()["tags"]) >= {f"card:{base[:8]}", "project:p", "epic:X"}

    found = hive.get("/api/search", params={"q": f"card:{base[:8]}", "k": 5}).json()["results"]
    hit = next(m for m in found if (m.get("metadata") or {}).get("memory_type") == "handoff")
    assert hit["metadata"]["card"] == base and f"card:{base[:8]}" in hit["metadata"]["tags"]
    assert "export/csv.py" in hit["text"] and "pytest: 12 passed" in hit["text"] and "Decisions answered" in hit["text"]

    assert hive.get(f"/api/tasks/{base}").json()["metadata"]["handoff_memory"] == r.json()["memory"]
    notes = hive.get(f"/api/tasks/{base}/comments").json()
    notes = notes["results"] if isinstance(notes, dict) else notes
    assert any(n["kind"] == "handover" and n["body"].startswith("Hand-in note.") for n in notes)

    nxt = card(hive, "Export a project", blocked_by=[base])
    text = hive.get(f"/api/tasks/{nxt}/context").json()["text"]
    assert "the writer lives in export/csv.py" in text and "pytest: 12 passed" in text


def test_done_cards_of_the_same_epic_hand_their_notes_to_a_related_card_and_a_card_without_one_says_nothing_untrue(hive):
    old = card(hive, "Earlier piece", epic="Y")
    hive.patch(f"/api/tasks/{old}", json={"status": "done"})
    hive.post(f"/api/tasks/{old}/handoff", json={"summary": "learned that the cache key needs the tenant"})
    bare = card(hive, "Closed without a note", epic="Y")
    hive.patch(f"/api/tasks/{bare}", json={"status": "done"})
    t = card(hive, "Later piece", epic="Y")
    text = hive.get(f"/api/tasks/{t}/context").json()["text"]
    assert "Hand-in notes from the same epic" in text and "the cache key needs the tenant" in text
    assert text.count("Hand-in note.") == 1


def test_a_missing_summary_or_card_is_refused(hive):
    t = card(hive, "x")
    assert hive.post(f"/api/tasks/{t}/handoff", json={"summary": "  "}).status_code == 422
    assert hive.post("/api/tasks/nope/handoff", json={"summary": "s"}).status_code == 404
