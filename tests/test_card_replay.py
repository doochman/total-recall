"""The card-replay benchmark's pieces that decide a verdict: BM25 ranking, rank fusion, filling a budget, finding cited cards."""
from __future__ import annotations

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("card_replay", Path(__file__).resolve().parent.parent / "benchmarks" / "card_replay.py")
cr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cr)  # type: ignore[union-attr]


def test_bm25_ranks_the_matching_document_first_and_drops_non_matches():
    bm = cr.BM25({"a": cr.words("nightly export of the backlog"), "b": cr.words("phone layout for the board"), "c": cr.words("restore the backlog export")})
    assert cr.BM25.rank(bm, cr.words("backlog export restore"), ["a", "b", "c"]) == ["c", "a"]


def test_rank_fusion_rewards_agreement():
    order, _ = cr.rrf(["x", "y", "z"], ["y", "x", "w"])
    assert order[:2] in (["x", "y"], ["y", "x"]) and order.index("w") > 1


def test_fill_skips_what_does_not_fit_and_keeps_going():
    assert cr.fill(["big", "small", "mid"], {"big": 900, "small": 50, "mid": 100}, 1000) == ["big", "small"]


def test_cited_ids_resolve_only_when_unique():
    named = cr.resolver({"0123abcd-0000-0000-0000-000000000000": {}, "feedbeef-0000-0000-0000-000000000000": {}, "feedbeef-1111-0000-0000-000000000000": {}})
    assert named("see 0123abcd and feedbeef") == {"0123abcd-0000-0000-0000-000000000000"}
