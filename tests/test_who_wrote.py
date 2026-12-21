"""One person, one name (card 3595e1de): a change made through the Hive's API carries who made it, never just "api"."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import people  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402

OP = "operator-token-for-who-wrote"


@pytest.fixture()
def hive(tmp_path, monkeypatch):
    monkeypatch.setenv("HIVE_SECRET", OP)
    for k in ("HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    db = str(tmp_path / "w.db")
    with TestClient(make_hive_app(db)) as h:
        yield h, db


def actors(h, card):
    return [(e["kind"], e["actor"]) for e in h.get(f"/api/events?card={card}", headers={"Authorization": f"Bearer {OP}"}).json()["events"]]


def test_the_operator_token_writes_as_the_agent_it_names(hive):
    h, _ = hive
    op = {"Authorization": f"Bearer {OP}", "X-TR-Agent": "nightly-ci"}
    card = h.post("/api/tasks", json={"title": "Build broke", "project": "web"}, headers=op).json()
    assert card["metadata"]["created_by"] == "nightly-ci"
    assert h.patch(f"/api/tasks/{card['id']}", json={"priority": 3}, headers=op).status_code == 200
    assert ("created", "nightly-ci") in actors(h, card["id"]) and ("priority", "nightly-ci") in actors(h, card["id"])
    bare = h.post("/api/tasks", json={"title": "No name given", "project": "web"}, headers={"Authorization": f"Bearer {OP}"}).json()
    assert "created_by" not in bare["metadata"] and ("created", "api") in actors(h, bare["id"]), "a caller that says nothing is 'api'"
    named = h.post("/api/tasks", json={"title": "Says who", "project": "web", "metadata": {"created_by": "trello"}}, headers=op).json()
    assert named["metadata"]["created_by"] == "trello", "a bridge that names the author keeps it"


def test_a_persons_token_writes_as_their_agent_and_them(hive):
    h, db = hive
    _, maya = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=["web"])
    me = {"Authorization": f"Bearer {maya}", "X-TR-Agent": "claude"}
    card = h.post("/api/tasks", json={"title": "Export as CSV", "project": "web"}, headers=me).json()
    assert card["metadata"]["created_by"] == "claude (Maya)"
    h.patch(f"/api/tasks/{card['id']}", json={"priority": 4}, headers=me)
    plain = h.post("/api/tasks", json={"title": "By hand", "project": "web"}, headers={"Authorization": f"Bearer {maya}"}).json()
    assert plain["metadata"]["created_by"] == "Maya", "no agent named: the person"
    assert ("priority", "claude (Maya)") in actors(h, card["id"])
