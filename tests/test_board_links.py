"""A board's links: its architecture page, target UI/UX, docs, README, repository and environments. Data on the board,
shown to people on the board and on each card, and to agents at the top of every context pack."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from total_recall import board_settings, task_context

_spec = importlib.util.spec_from_file_location("memory_explorer_links", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

LINKS = [
    {"kind": "architecture", "label": "As-is and to-be", "url": "http://localhost:5210/flux-aquifer-architecture.html"},
    {"kind": "target", "label": "Clickable prototype", "url": "http://localhost:5210/bloom-prototype.html", "note": "the decided target"},
    {"kind": "environment", "label": "Hot build", "url": "http://localhost:5300/"},
    {"kind": "readme", "label": "README", "url": "https://github.com/example/app#readme"},
]


@pytest.fixture()
def board(tmp_path, monkeypatch):
    for v in ("TR_BOARD_OWNERS", "TR_BOARD_GUEST_PROJECTS"):
        monkeypatch.delenv(v, raising=False)
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    c = TestClient(me.make_app(path, None), follow_redirects=False)
    ids = {p: c.post("/tasks", json={"title": f"A card in {p}", "project": p, "metadata": {"project": p}}).json()["task_id"] for p in ("alpha", "beta")}
    return c, ids, path


# ── what a link may be ────────────────────────────────────────────────────────────────────────────────────────────
def test_links_are_cleaned_and_bad_ones_refused():
    out = board_settings.clean_links([{"kind": "Architecture", "label": "  The   map ", "url": "https://example.org/a"}])
    assert out == [{"kind": "architecture", "label": "The map", "url": "https://example.org/a"}]
    for bad in ([{"kind": "spaceship", "label": "x", "url": "https://x.org"}], [{"kind": "docs", "label": "x", "url": "javascript:alert(1)"}],
                [{"kind": "docs", "label": "", "url": "https://x.org"}], [{"kind": "docs", "label": "x", "url": "ftp://x.org"}],
                [{"kind": "docs", "label": "x", "url": f"https://x.org/{i}"} for i in range(25)], {"not": "a list"}):
        with pytest.raises(ValueError):
            board_settings.clean_links(bad)


# ── the host sets them, everyone who sees the board reads them ────────────────────────────────────────────────────
def test_the_host_sets_a_boards_links_and_the_board_reads_them(board):
    c, _, _ = board
    r = c.put("/settings/links/alpha", json={"links": LINKS})
    assert r.status_code == 200 and len(r.json()["links"]) == 4
    st = c.get("/settings").json()
    assert st["links"]["alpha"][1]["note"] == "the decided target" and st["link_kinds"]["target"] == "Target UI/UX"
    assert c.put("/settings/links/alpha", json={"links": [{"kind": "docs", "label": "x", "url": "javascript:x"}]}).status_code == 422
    assert c.put("/settings/links/..%2Fetc", json={"links": []}).status_code in (404, 422)


def test_only_the_host_changes_links_and_a_person_sees_only_their_boards(board):
    c, _, _ = board
    c.put("/settings/links/alpha", json={"links": LINKS})
    c.put("/settings/links/beta", json={"links": LINKS[:1]})
    tok = c.post("/people", json={"name": "Mo", "role": "maintainer", "projects": ["alpha"]}).json()["link"].split("t=", 1)[1]
    them = {"Authorization": f"Bearer {tok}", "X-Forwarded-For": "100.64.0.9"}
    assert set(c.get("/settings", headers=them).json()["links"]) == {"alpha"}
    assert c.put("/settings/links/alpha", headers=them, json={"links": []}).status_code == 403


# ── agents get them ───────────────────────────────────────────────────────────────────────────────────────────────
def test_the_context_pack_starts_with_the_boards_links(board):
    c, ids, path = board
    c.put("/settings/links/alpha", json={"links": LINKS})
    text = task_context.pack(path, ids["alpha"])["text"]
    assert text.startswith("## This board's links (where to look)")
    assert "- Architecture: [As-is and to-be](http://localhost:5210/flux-aquifer-architecture.html)" in text
    assert "(the decided target)" in text
    assert "This board's links" not in task_context.pack(path, ids["beta"])["text"]


def test_the_hive_serves_a_boards_links(tmp_path):
    from fastapi.testclient import TestClient as FastClient

    from total_recall.hive_server import make_hive_app
    path = str(tmp_path / "h.db")
    board_settings.put(path, board_settings.links_key("alpha"), board_settings.clean_links(LINKS), "test")
    with FastClient(make_hive_app(path)) as h:
        one = h.get("/api/projects/alpha/links").json()
        every = h.get("/api/links").json()
        none = h.get("/api/projects/gamma/links").json()
    assert one["links"][0]["kind"] == "architecture" and one["kinds"]["environment"] == "Environment"
    assert set(every["boards"]) == {"alpha"} and none["links"] == []
