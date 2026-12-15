"""The context pack (total_recall.task_context): what an agent reads before it starts a card, in order, inside a budget."""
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


def test_the_card_its_decision_its_blockers_hand_in_and_related_work_come_in_that_order(hive):
    dec = card(hive, "Decide: export format", kind="decide", options=[{"key": "a", "label": "CSV"}, {"key": "b", "label": "JSON"}], recommended="a")
    hive.post(f"/api/tasks/{dec}/decide", json={"choice": "a", "text": "people open it in a spreadsheet"})
    base = card(hive, "Export writer")
    hive.post(f"/api/tasks/{base}/comments", json={"author": "bot", "kind": "handover", "body": "writer lives in export/csv.py"})
    hive.patch(f"/api/tasks/{base}", json={"status": "done"})
    old = card(hive, "Export of invoices to CSV", "**Accept.** invoices export with a header row.")
    hive.patch(f"/api/tasks/{old}", json={"status": "done"})
    t = card(hive, "Export a project to CSV", "**Do.** add the button.\n\n**Accept.** the CSV opens in a spreadsheet.", blocked_by=[dec, base])
    hive.post(f"/api/tasks/{t}/comments", json={"author": "chris", "kind": "note", "body": "keep the column order of the table"})
    text = hive.get(f"/api/tasks/{t}/context").json()["text"]
    order = [text.index(s) for s in ("Export a project to CSV", "decided: CSV", "writer lives in export/csv.py", "Export of invoices to CSV",
                                    "keep the column order")]
    assert order == sorted(order)
    assert "```text" in text and text.rstrip().endswith("Nothing was left out.")


def test_the_budget_holds_and_the_last_line_says_what_did_not_fit(hive):
    for n in range(30):
        x = card(hive, f"Export variant {n}", "**Accept.** export " + "detail " * 60)
        hive.patch(f"/api/tasks/{x}", json={"status": "done"})
    t = card(hive, "Export the archive", "**Accept.** export works.")
    got = hive.get(f"/api/tasks/{t[:8]}/context?budget=2000").json()
    assert got["chars"] <= 2000 and got["left_out"] and got["text"].splitlines()[-1].startswith("Left out (over the budget):")


def test_a_missing_card_and_a_silly_budget_are_refused(hive):
    assert hive.get("/api/tasks/nope/context").status_code == 404
    t = card(hive, "x")
    assert hive.get(f"/api/tasks/{t}/context?budget=10").status_code == 422
