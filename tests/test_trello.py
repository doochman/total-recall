"""The Trello window (trello.py) against a fake Trello and a real Hive: out, in by role, refused, and done."""
from __future__ import annotations

import itertools
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from total_recall import people, trello  # noqa: E402
from total_recall.hive_server import make_hive_app  # noqa: E402


class FakeTrello:
    """Just enough of api.trello.com/1: lists, cards, checklists, comments and a card's actions (newest first, like Trello)."""

    def __init__(self):
        self.n = itertools.count(1)
        self.lists: dict[str, dict] = {}
        self.cards: dict[str, dict] = {}
        self.checklists: dict[str, dict] = {}
        self.actions: dict[str, list] = {}
        self.clock = itertools.count(1)

    def _id(self, kind):
        return f"{kind}{next(self.n)}"

    def _act(self, card, type_, username, data):
        self.actions.setdefault(card, []).insert(0, {"id": self._id("a"), "type": type_, "date": f"2026-12-15T10:{next(self.clock):05d}",
                                                     "memberCreator": {"username": username}, "data": data})

    def __call__(self, method, path, params=None):
        p = params or {}
        parts = path.strip("/").split("/")
        if method == "GET" and parts[0] == "members":
            return {"username": "bridge"}
        if method == "GET" and parts[0] == "boards" and len(parts) == 2:
            return {"name": "Squad decisions"}
        if method == "GET" and parts[-1] == "lists":
            return [lst for lst in self.lists.values() if lst["idBoard"] == parts[1]]
        if method == "POST" and path == "/lists":
            i = self._id("l")
            self.lists[i] = {"id": i, "name": p["name"], "idBoard": p["idBoard"]}
            return self.lists[i]
        if method == "POST" and path == "/cards":
            i = self._id("c")
            self.cards[i] = {"id": i, "name": p["name"], "desc": p["desc"], "idList": p["idList"], "checklists": []}
            return self.cards[i]
        if method == "POST" and parts[-1] == "checklists":
            i = self._id("k")
            self.checklists[i] = {"id": i, "name": p["name"], "card": parts[1], "items": []}
            self.cards[parts[1]]["checklists"].append(i)
            return self.checklists[i]
        if method == "POST" and parts[-1] == "checkItems":
            item = {"id": self._id("i"), "name": p["name"], "state": "incomplete"}
            self.checklists[parts[1]]["items"].append(item)
            return item
        if method == "PUT" and parts[-2] == "checkItem":
            self.item(parts[1], item_id=parts[-1])["state"] = p["state"]
            return {}
        if method == "POST" and parts[-1] == "comments":
            self._act(parts[1], "commentCard", "bridge", {"text": p["text"]})
            return {}
        if method == "GET" and parts[-1] == "actions":
            return list(self.actions.get(parts[1], []))
        if method == "PUT" and parts[0] == "cards" and len(parts) == 2:
            self.cards[parts[1]].update(p)
            return self.cards[parts[1]]
        raise AssertionError(f"the fake has no {method} {path}")

    # what a person does in the Trello app
    def item(self, card, name_has=None, item_id=None):
        for k in self.cards[card]["checklists"]:
            for it in self.checklists[k]["items"]:
                if (item_id and it["id"] == item_id) or (name_has and name_has in it["name"]):
                    return it
        raise KeyError(name_has or item_id)

    def tick(self, card, name_has, username):
        it = self.item(card, name_has)
        it["state"] = "complete"
        self._act(card, "updateCheckItemStateOnCard", username, {"checkItem": {"id": it["id"], "name": it["name"], "state": "complete"}})

    def comment(self, card, text, username):
        self._act(card, "commentCard", username, {"text": text})

    def list_of(self, card):
        return self.lists[self.cards[card]["idList"]]["name"]

    def bridge_said(self, card):
        return [a["data"]["text"] for a in self.actions.get(card, []) if a["type"] == "commentCard" and a["memberCreator"]["username"] == "bridge"]


@pytest.fixture()
def world(tmp_path, monkeypatch):
    for k in ("HIVE_SECRET", "HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN", "TR_SERVER_MODE"):
        monkeypatch.delenv(k, raising=False)
    db = str(tmp_path / "t.db")
    with TestClient(make_hive_app(db)) as h:
        _, maya = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=["web"], login="maya")
        people.add_person(db, name="Gus", role=people.GUEST, projects=["web"], login="gus")
        people.add_person(db, name="Vic", role=people.VIEWER, projects=["web"], login="vic")
        people.add_person(db, name="Otto", role=people.MAINTAINER, projects=["ops"], login="otto")

        def hive(method, path, params=None):
            if method == "GET":
                r = h.get(path, params=params)
            else:
                r = h.request(method, path, json=params)
            if r.status_code in (404, 409, 422):
                return {"_status": r.status_code, "_detail": r.text}
            assert r.status_code == 200, (method, path, r.status_code, r.text)
            return r.json()

        env = {"TR_TRELLO_BOARDS": "web=B1", "TR_TRELLO_MEMBERS": "maya_t=maya,gus_t=gus,vic_t=vic,@Otto_T=otto"}
        fake = FakeTrello()
        bridge = trello.Bridge(trello=fake, hive=hive, env=env, log=lambda m: None)
        yield SimpleNamespace(h=h, db=db, fake=fake, bridge=bridge, st={}, maya={"Authorization": f"Bearer {maya}"})


def _decision(h, title="Decide: which export", project="web", **meta):
    return h.post("/api/tasks", json={"title": title, "project": project, "description": "Which format do customers get first?",
                                      "metadata": {"accept": "a choice", "kind": "decide", "options": [{"key": "a", "label": "CSV"},
                                                   {"key": "b", "label": "Parquet"}], "recommended": "a", **meta}}).json()["id"]


def _card_of(w, task_id):
    return w.st["cards"][task_id]["trello"]


def test_decisions_go_out_once_and_only_the_mapped_boards(world):
    w = world
    dec = _decision(w.h)
    _decision(w.h, project="ops")                                                       # not mapped: never leaves
    w.h.post("/api/tasks", json={"title": "Build the export", "project": "web", "metadata": {"accept": "done"}})   # not a decision
    assert w.bridge.look(w.st)["published"] == 1
    assert w.bridge.look(w.st)["published"] == 0                                        # once
    card = w.fake.cards[_card_of(w, dec)]
    assert w.fake.list_of(card["id"]) == "Decide" and card["name"] == "which export"
    assert "Which format do customers get first?" in card["desc"]
    names = [i["name"] for i in w.fake.checklists[card["checklists"][0]]["items"]]
    assert names == ["★ CSV (recommended)", "Parquet"]


def test_a_maintainer_decides_from_trello_and_the_card_moves_to_done(world):
    w = world
    dec = _decision(w.h)
    w.bridge.look(w.st)
    w.fake.tick(_card_of(w, dec), "Parquet", "maya_t")
    assert w.bridge.look(w.st)["closed"] == 1
    d = w.h.get(f"/api/tasks/{dec}").json()["metadata"]["decision"]
    assert (d["choice"], d["by"]) == ("b", "Maya (Trello)")
    assert w.fake.list_of(_card_of(w, dec)) == "Done"
    assert any(t.startswith("Decided: Parquet") for t in w.fake.bridge_said(_card_of(w, dec)))


def test_something_else_in_a_comment(world):
    w = world
    dec = _decision(w.h)
    w.bridge.look(w.st)
    w.fake.comment(_card_of(w, dec), "Something else: both, CSV first then Parquet in a week", "maya_t")
    w.bridge.look(w.st)
    d = w.h.get(f"/api/tasks/{dec}").json()["metadata"]["decision"]
    assert d["choice"] == "other" and "Parquet in a week" in d["text"]


def test_a_guest_suggests_and_the_tick_is_undone(world):
    w = world
    dec = _decision(w.h)
    w.bridge.look(w.st)
    card = _card_of(w, dec)
    w.fake.tick(card, "CSV", "gus_t")
    w.bridge.look(w.st)
    t = w.h.get(f"/api/tasks/{dec}").json()
    assert t["status"] != "done" and not t["metadata"].get("decision")
    notes = w.h.get(f"/api/tasks/{dec}/comments").json()
    notes = notes["results"]
    assert any("Suggests a: CSV" in c["body"] and c["author"] == "Gus (Trello)" for c in notes)
    assert w.fake.item(card, "CSV")["state"] == "incomplete" and w.fake.list_of(card) == "Decide"


@pytest.mark.parametrize("username,why", [("stranger", "not mapped"), ("vic_t", "does not allow"), ("otto_t", "does not allow")])
def test_unknown_members_viewers_and_other_boards_are_refused_and_recorded(world, username, why):
    w = world
    dec = _decision(w.h)
    w.bridge.look(w.st)
    card = _card_of(w, dec)
    w.fake.tick(card, "CSV", username)
    w.bridge.look(w.st)
    assert not w.h.get(f"/api/tasks/{dec}").json()["metadata"].get("decision")
    assert w.fake.item(card, "CSV")["state"] == "incomplete"
    assert any(t.startswith("Not answered:") and why in t for t in w.fake.bridge_said(card))
    ev = w.h.get("/api/events", params={"kind": "trello.refused"}).json()["events"]
    assert ev and ev[-1]["card"] == dec


def test_the_record_wins_when_the_board_answered_first(world):
    w = world
    dec = _decision(w.h)
    w.bridge.look(w.st)
    card = _card_of(w, dec)
    assert w.h.post(f"/api/tasks/{dec}/decide", json={"choice": "a", "by": "Chris"}).status_code == 200
    w.fake.tick(card, "Parquet", "maya_t")                                              # in Trello, a moment too late
    w.bridge.look(w.st)
    assert w.h.get(f"/api/tasks/{dec}").json()["metadata"]["decision"]["choice"] == "a"
    assert w.fake.list_of(card) == "Done"
    assert any("Decided: CSV" in t and "Chris" in t for t in w.fake.bridge_said(card))
    w.fake.tick(card, "Parquet", "maya_t")                                              # closed cards are not read again
    assert w.bridge.look(w.st) == {"published": 0, "closed": 0}


def test_the_people_endpoint_is_for_the_operator_only(world):
    w = world
    got = w.h.get("/api/people/maya").json()
    assert got == {"login": "maya", "name": "Maya", "role": "maintainer", "projects": ["web"]}
    assert w.h.get("/api/people/nobody").status_code == 404
    assert w.h.get("/api/people/maya", headers=w.maya).status_code in (403, 404)       # a person's own token cannot list people


def test_check_and_off_by_default(world, monkeypatch):
    rows = world.bridge.check()
    assert all(ok for _, ok, _ in rows[:2]) and ("@stranger" not in " ".join(r[0] for r in rows))
    assert dict((r[0], r[1]) for r in rows)["@maya_t -> maya"]
    monkeypatch.delenv("TR_TRELLO_BOARDS", raising=False)
    assert trello.main(SimpleNamespace(check=False, once=True, squad=None)) == 2
