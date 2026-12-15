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
