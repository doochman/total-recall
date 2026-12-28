"""What only shows between cards (task_schema.lint_all): circles, the plan's order, stock Accept lines, and work nobody holds."""
from __future__ import annotations

import time

from total_recall import task_schema


def card(i, status="todo", accept="", **meta):
    return {"id": i, "title": f"Card {i}", "status": status, "priority": 5, "description": f"**What.** A thing.\n\n**Accept.** {accept or f'Page {i} opens.'}",
            "metadata": {"project": "web", "sprint": "S1", "badge": "bug", "size": "S", "model_tier": "capable", **meta}}


def found(tasks, every=None):
    return {c["id"]: [(p["level"], p["field"], p["message"]) for p in c["problems"]] for c in task_schema.lint_all(tasks, every)["problems"]}


def test_a_circle_is_an_error_on_every_card_in_it_and_on_no_other():
    ring = [card("aaaaaaaa1", blocked_by=["bbbbbbbb2"]), card("bbbbbbbb2", blocked_by=["cccccccc3"]), card("cccccccc3", blocked_by=["aaaaaaaa1"])]
    got = found([*ring, card("dddddddd4", blocked_by=["aaaaaaaa1"])])
    assert set(got) == {t["id"] for t in ring} and all(p[0][:2] == ("error", "metadata.blocked_by") for p in got.values())
    assert "aaaaaaaa waits for bbbbbbbb waits for cccccccc waits for aaaaaaaa" in got["aaaaaaaa1"][0][2]
    assert found([*ring[:2], {**ring[2], "status": "done"}]) == {}                       # a closed card holds nobody up


def test_a_circle_through_another_board_is_seen_and_named_by_id_only():
    mine, theirs = card("aaaaaaaa1", blocked_by=["bbbbbbbb2"]), card("bbbbbbbb2", project="secret", blocked_by=["aaaaaaaa1"])
    got = found([mine], [mine, theirs])
    assert list(got) == ["aaaaaaaa1"] and "Card" not in got["aaaaaaaa1"][0][2]


def test_now_does_not_wait_for_later_or_park():
    plan = {"value": 3, "value_line": "People find it"}
    a = card("a", horizon="now", blocked_by=["b", "c"], **plan)
    others = [card("b", horizon="park"), card("c", horizon="next", **plan)]
    got = found([a, *others])
    assert list(got) == ["a"] and len(got["a"]) == 1 and "waits for b, which is in park" in got["a"][0][2]
    assert found([a, {**others[0], "status": "done"}, others[1]]) == {}


def test_one_accept_line_on_many_cards_says_nothing():
    stock = [card(str(n), accept="The change is merged  and its test passes") for n in range(task_schema.STOCK)]
    got = found(stock)
    assert len(got) == task_schema.STOCK and "word for word on 5 open cards" in got["0"][0][2]
    assert found(stock[1:]) == {} and found([*stock[1:], card("z", accept="The change is merged and its test passes", project="api")]) == {}


def test_in_progress_with_nobody_on_it():
    now = time.time()
    got = found([card("nobody", "in-progress"), card("ran-out", "in-progress", claimed_by="bot", lease_expires=now - 9),
                 card("held", "in-progress", claimed_by="bot", lease_expires=now + 900), card("waits")])
    assert set(got) == {"nobody", "ran-out"} and "nobody holds it" in got["nobody"][0][2] and "ran out" in got["ran-out"][0][2]
