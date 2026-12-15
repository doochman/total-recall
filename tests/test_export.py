"""Take it with you (board_export.py): a board's whole record as JSON or Markdown, through the Hive and the board, scoped by person."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import board_export, people  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402

_spec = importlib.util.spec_from_file_location("memory_explorer_export", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]


@pytest.fixture()
def hive(tmp_path, monkeypatch):
    for k in ("HIVE_SECRET", "HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN", "TR_SERVER_MODE"):
        monkeypatch.delenv(k, raising=False)
    db = str(tmp_path / "x.db")
    with TestClient(make_hive_app(db)) as h:
        work = h.post("/api/tasks", json={"title": "Export as CSV", "project": "web", "description": "Customers want a file.",
                                          "metadata": {"accept": "a CSV downloads"}}).json()["id"]
        h.post(f"/api/tasks/{work}/comments", json={"body": "Done in 3 lines", "author": "claude", "kind": "evidence"})
        dec = h.post("/api/tasks", json={"title": "Decide: which format", "project": "web", "metadata": {
            "accept": "a choice", "kind": "decide", "options": [{"key": "a", "label": "CSV"}, {"key": "b", "label": "Parquet"}], "recommended": "a"}}).json()["id"]
        h.post(f"/api/tasks/{dec}/decide", json={"choice": "a", "by": "Maya"})
        h.post("/api/tasks", json={"title": "Secret ops thing", "project": "ops", "metadata": {"accept": "x"}})
        _, tok = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=["web"])
        yield h, db, {"Authorization": f"Bearer {tok}"}


def test_the_record_of_one_board(hive):
    h, db, _ = hive
    d = board_export.export(db, "web")
    assert d["format"] == "total-recall-export/1" and d["projects"] == ["web"]
    assert {c["title"] for c in d["cards"]} == {"Export as CSV", "Decide: which format"}
    csv = next(c for c in d["cards"] if c["title"] == "Export as CSV")
    assert [n["body"] for n in csv["comments"]] == ["Done in 3 lines"]
    assert any(e["kind"] == "decided" for e in d["events"]) and all(e["card"] in {c["id"] for c in d["cards"]} for e in d["events"])
    json.dumps(d)                                                                       # all of it serialises
    assert board_export.export(db)["counts"]["cards"] == 3


def test_the_board_as_a_document(hive):
    _, db, _ = hive
    md = board_export.markdown(board_export.export(db, "web"))
    assert md.startswith("# web\n") and "## Done (1)" in md and "## Todo (1)" in md
    assert "**Accept.** a CSV downloads" in md and "- a: CSV (recommended)" in md and "**Decided:** CSV" in md
    assert "**claude** (evidence): Done in 3 lines" in md and "Secret ops thing" not in md


def test_through_the_hive_a_person_gets_only_their_board(hive):
    h, _, maya = hive
    assert h.get("/api/export", params={"project": "web"}).json()["counts"]["cards"] == 2
    assert h.get("/api/export", params={"project": "web", "fmt": "markdown"}).text.startswith("# web")
    mine = h.get("/api/export", headers=maya).json()                                    # her only board, by default
    assert mine["project"] == "web" and "Secret ops thing" not in json.dumps(mine)
    assert h.get("/api/export", params={"project": "ops"}, headers=maya).status_code == 404


def test_through_the_board_as_a_download(hive, monkeypatch):
    _, db, maya = hive
    c = TestClient(me.make_app(db, None))
    r = c.get("/export", params={"project": "web", "fmt": "markdown"})
    assert r.status_code == 200 and 'filename="total-recall-web-' in r.headers["content-disposition"] and "# web" in r.text
    away = {"X-Forwarded-For": "100.64.0.9", **maya}
    assert c.get("/export", headers=away).status_code == 422                            # a limited person names a board
    assert c.get("/export", params={"project": "ops"}, headers=away).status_code == 404
    assert c.get("/export", params={"project": "web"}, headers=away).json()["counts"]["cards"] == 2
