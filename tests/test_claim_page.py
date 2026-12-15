"""A claim reads the first page of the backlog, and the rest only when that page has nothing workable (store.pick_next_task)."""
from __future__ import annotations

from total_recall.store import MemoryStore


def test_a_workable_card_behind_a_full_page_of_decisions_is_still_claimed(tmp_path):
    s = MemoryStore(str(tmp_path / "c.db"))
    for i in range(s.CLAIM_PAGE + 10):                       # more decisions than one page, all ahead of the work
        s.add_task(f"Decide {i}", "", 1, {"project": "web", "kind": "decide", "options": [{"key": "a", "label": "A"}]})
    work = s.add_task("Build it", "", 500, {"project": "web", "accept": "built"})
    got = s.pick_next_task("web", "claude")
    assert got and got["id"] == work
    assert s.pick_next_task("web", "claude") is None


def test_an_agent_is_not_handed_back_the_card_it_gave_back_but_others_and_an_expired_lease_are(tmp_path):
    """Dogfood sprint 2026-12-15: a run gave back its top card, next handed it straight back, and the run stopped."""
    s = MemoryStore(str(tmp_path / "g.db"))
    stuck = s.add_task("Needs a person's phone check", "", 1, {"project": "web", "accept": "checked"})
    other = s.add_task("Ordinary work", "", 2, {"project": "web", "accept": "done"})
    assert s.pick_next_task("web", "loopd-1")["id"] == stuck
    assert s.release_task(stuck, "loopd-1", "nothing left for an agent")
    assert s.pick_next_task("web", "loopd-1")["id"] == other                  # moves on
    assert s.pick_next_task("web", "loopd-1")["id"] == stuck                  # nothing else left: offered again, last
    assert s.release_task(stuck, "loopd-1", "still nothing for an agent")
    fresh = s.add_task("New work", "", 3, {"project": "web", "accept": "done"})
    assert s.pick_next_task("web", "loopd-2")["id"] == fresh                  # a new run (a new agent) also gets it last
    s.update_task(stuck, status="todo", metadata={"claimed_by": None, "lease_expires": None,
                                                  "released": {"by": "loopd-3", "reason": "the lease ran out"}})
    assert s.pick_next_task("web", "loopd-3")["id"] == stuck                  # an expired lease is offered again
