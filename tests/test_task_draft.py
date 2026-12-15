"""Drafting a card from a sentence, and grooming one: always a suggestion, always valid or marked as needing work, never dependent on a model."""
from __future__ import annotations

import json

from total_recall import task_draft, task_schema


def says(*replies):
    it = iter(replies)
    last = {"v": ""}

    def ask(msgs):
        try:
            last["v"] = next(it)
        except StopIteration:
            pass
        return json.dumps(last["v"]) if isinstance(last["v"], dict) else last["v"]

    return ask


GOOD = {"title": "Show the delivery state on each use case", "what_is_wrong": "The use case page lists products but not where they are on the line.",
        "do": "Add the lane state beside each product.", "accept": "Each product shows its lane state, read from the delivery line; a test covers the empty case.",
        "size": "M", "badge": "big-ticket", "model_tier": "capable", "model_why": "Several files, clear spec."}


def test_a_good_model_reply_becomes_a_card_that_passes_the_linter():
    r = task_draft.draft("use cases should show where their products are on the delivery line", "command-center", says(GOOD), "ollama:test")
    assert r["needs_work"] is False and r["model"] == "ollama:test"
    card = r["card"]
    assert card["title"] == GOOD["title"] and "**Accept.** Each product shows" in card["description"]
    assert card["metadata"]["model_tier"] == "capable" and card["metadata"]["badge"] == "big-ticket" and card["metadata"]["project"] == "command-center"
    assert [p for p in r["problems"] if p["level"] == "error"] == []


def test_a_reply_that_fails_the_linter_is_corrected_once_by_asking_again():
    bad = {**GOOD, "accept": ""}  # no Accept line: the card cannot be worked
    r = task_draft.draft("x", "p", says(bad, GOOD), "m")
    assert r["needs_work"] is False and "Each product shows" in r["card"]["description"]


def test_with_no_model_or_a_useless_answer_the_template_is_returned_and_marked():
    for ask in (None, says("I think you should add a button"), says({"title": ""})):
        r = task_draft.draft("Make the board faster", "p", ask) if ask else task_draft.draft("Make the board faster", "p")
        assert r["needs_work"] is True and r["model"] == "" and r["card"]["title"] == "Make the board faster"
        assert "(to be written" in r["card"]["description"]


def test_an_empty_sentence_is_refused():
    import pytest
    with pytest.raises(ValueError):
        task_draft.draft("   ", "p")


def test_duplicates_are_found_by_shared_words_without_a_model():
    mk = lambda i, t, st="todo": {"id": i, "title": t, "description": "", "status": st, "metadata": {"project": "p"}}  # noqa: E731
    tasks = [mk("a", "Drag to reorder cards within a column"), mk("b", "Reorder cards by dragging them in a column"), mk("c", "Renew the release locks"),
             mk("d", "Drag to reorder cards within a column", "done")]
    found = task_draft.duplicates(tasks, "a")
    assert [f["id"] for f in found] == ["b"] and found[0]["score"] >= 0.2   # the done copy and the unrelated card are not offered


def test_accept_line_and_split_return_what_the_model_said_or_nothing():
    card = {"title": "Make X", "description": "Do the thing."}
    assert task_draft.accept_line(card, says({"accept": "X exists and a test proves it."})) == "X exists and a test proves it."
    assert task_draft.accept_line(card, says("not json")) is None
    parts = task_draft.split(card, says({"cards": [{"title": "A", "accept": "a"}, {"title": "B", "accept": "b"}, {"title": "", "accept": "c"}]}))
    assert [p["title"] for p in parts] == ["A", "B"]
    assert task_draft.split(card, says({"cards": [{"title": "Only", "accept": "x"}]})) is None   # one part is not a split


def test_a_drafted_card_is_never_local_because_it_has_no_check_yet():
    r = task_draft.draft("rename the button", "p", says({**GOOD, "model_tier": "local"}), "m")
    assert r["card"]["metadata"]["model_tier"] == "capable" and "accept_cmd" in r["card"]["metadata"]["model_why"]
    assert [p for p in r["problems"] if p["field"].startswith("metadata.model") or p["field"] in ("metadata.accept_cmd", "metadata.files")] == []
