"""Card replay: had a context pack been attached when a card was claimed, would it have held what the card's own evidence later cited?

This is the gate for decision c62dd2cc (what to keep from the memory engine). It replays every closed card of a Total Recall backlog
as of its claim time, builds a pack with each arm at a fixed token budget from what existed before that moment, and scores the pack
against the cards the card's own later comments named.

    python benchmarks/card_replay.py --db copy.db [--out benchmarks/results/card_replay.json]

Run it on a COPY of the database. It reads only. Results carry card ids and project names, never titles or text.

Arms (each fills the same budget, in its own order):
    newest       the most recently active earlier cards of the same project (what an agent gets without any search)
    bm25         keyword search over earlier cards (OR query, standard BM25)
    cosine       embedding similarity (all-MiniLM-L6-v2, the memory engine's embedder)
    hybrid       reciprocal rank fusion of bm25 and cosine (what search() does)
    selector     hybrid, then today's LazyGreedySelector (lambda 0.5, decision boost 1.4), as get_context uses it
    fixed        hybrid order, decisions first by the same boost, near-duplicates (cosine > 0.9) skipped: the "fixed selector"

Decision rule, written before the first run (MEMORY-ENGINE-SALVAGE.md): at the 1,000-token budget, if the best search arm finds at
least 25% more of the cited cards than `newest`, build the claim-time pack; under 10%, delete the selector and keep plain search;
in between, try it live on ten cards.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

BUDGETS = (500, 1000, 2000)
ARMS = ("newest", "bm25", "cosine", "hybrid", "selector", "fixed")
HEX = re.compile(r"\b([0-9a-f]{8})(?:-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?\b")
WORD = re.compile(r"[a-z0-9_]{2,}")
STOP = set("the and for with that this from into are was were has have not but you your our its can will all any per via one two use".split())
ACCEPT = re.compile(r"\*\*accept\.?\*\*\s*(.+)", re.I)


def tokens_of(text: str) -> int:
    return max(1, len(text) // 4)


def words(text: str) -> list[str]:
    return [w for w in WORD.findall(text.lower()) if w not in STOP]


def load(db: str):
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    cards = {}
    for r in conn.execute("SELECT id, title, description, status, created_at, updated_at, metadata_json FROM tasks"):
        try:
            meta = json.loads(r["metadata_json"] or "{}")
        except ValueError:
            meta = {}
        cards[r["id"]] = {"id": r["id"], "title": r["title"] or "", "description": r["description"] or "", "status": r["status"],
                          "created": float(r["created_at"] or 0), "updated": float(r["updated_at"] or 0), "meta": meta if isinstance(meta, dict) else {}}
    comments: dict[str, list[dict]] = {}
    for r in conn.execute("SELECT task_id, at, author, kind, body FROM task_comments ORDER BY at"):
        comments.setdefault(r["task_id"], []).append(dict(r))
    conn.close()
    return cards, comments


def resolver(cards):
    by_prefix: dict[str, list[str]] = {}
    for cid in cards:
        by_prefix.setdefault(cid[:8], []).append(cid)
    return lambda text: {by_prefix[m][0] for m in HEX.findall(text or "") if len(by_prefix.get(m, [])) == 1}


def claim_time(card, notes) -> float | None:
    for c in notes:
        if c["kind"] == "event" and c["body"].startswith("Claimed by"):
            return float(c["at"])
    ev = [c for c in notes if c["kind"] in ("evidence", "handover")]
    return float(ev[0]["at"]) - 1 if ev else None


def decided_at(card) -> float | None:
    d = card["meta"].get("decision")
    return float(d.get("at") or 0) if isinstance(d, dict) and d.get("at") else None


def entry_text(card, notes, t) -> str:
    """What a pack would show for an earlier card: title, Accept line, and the start of its latest evidence before t."""
    m = ACCEPT.search(card["description"])
    ev = [c for c in notes if c["kind"] in ("evidence", "handover", "decision") and float(c["at"]) < t]
    d = card["meta"].get("decision") if (decided_at(card) or 1e18) < t else None
    parts = [card["title"], ("Accept: " + m.group(1)[:200]) if m else "", ("Decided: " + str(d.get("label"))) if isinstance(d, dict) else "",
             (ev[-1]["body"][:240] if ev else "")]
    return "\n".join(p for p in parts if p)


def search_text(card) -> str:
    return card["title"] + "\n" + card["description"][:1500]


class BM25:
    def __init__(self, docs: dict[str, list[str]], k1: float = 1.2, b: float = 0.75):
        self.docs, self.k1, self.b = docs, k1, b
        self.len = {k: len(v) for k, v in docs.items()}
        self.avg = (sum(self.len.values()) / len(docs)) if docs else 1
        self.tf = {k: Counter(v) for k, v in docs.items()}
        df = Counter(w for v in docs.values() for w in set(v))
        n = len(docs)
        self.idf = {w: math.log(1 + (n - f + 0.5) / (f + 0.5)) for w, f in df.items()}

    def rank(self, query: list[str], ids) -> list[str]:
        q = set(query)
        out = []
        for i in ids:
            tf, dl = self.tf[i], self.len[i]
            s = sum(self.idf.get(w, 0) * tf[w] * (self.k1 + 1) / (tf[w] + self.k1 * (1 - self.b + self.b * dl / self.avg)) for w in q if tf[w])
            if s > 0:
                out.append((s, i))
        return [i for _, i in sorted(out, reverse=True)]


def fill(order, cost, budget) -> list[str]:
    used, pack = 0, []
    for i in order:
        if used + cost[i] <= budget:
            pack.append(i)
            used += cost[i]
    return pack


def rrf(*rankings, k=60) -> list[str]:
    score: dict[str, float] = {}
    for r in rankings:
        for pos, i in enumerate(r):
            score[i] = score.get(i, 0) + 1 / (k + pos + 1)
    return sorted(score, key=lambda i: -score[i]), score


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True)
    ap.add_argument("--out", default="benchmarks/results/card_replay.json")
    ap.add_argument("--limit", type=int, default=0, help="replay at most this many cards (0 = all)")
    a = ap.parse_args(argv)

    import numpy as np

    from total_recall.embedders import NeuralEmbedder
    from total_recall.interfaces.scorer import LazyGreedySelector, Scored

    started = time.time()
    cards, comments = load(a.db)
    named = resolver(cards)
    emb = NeuralEmbedder()
    ids = list(cards)
    vecs = np.array(emb.embed_batch([search_text(cards[i]) for i in ids]), dtype=np.float32)
    if getattr(emb, "_model", None) is None:
        sys.exit("the neural embedder did not load (sentence-transformers or the cached all-MiniLM-L6-v2 model is missing): results would be meaningless")
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-9
    V = dict(zip(ids, vecs))
    bm = BM25({i: words(search_text(cards[i])) for i in ids})

    replays, skipped = [], Counter()
    for c in sorted(cards.values(), key=lambda x: x["created"]):
        if c["status"] != "done":
            continue
        notes = comments.get(c["id"], [])
        t = claim_time(c, notes)
        if t is None:
            skipped["no claim or evidence time"] += 1
            continue
        seen_at_claim = {c["id"]} | set(x for x in c["meta"].get("blocked_by") or [] if isinstance(x, str)) | named(c["description"])
        if isinstance(c["meta"].get("parent_id"), str):
            seen_at_claim.add(c["meta"]["parent_id"])
        cited = set()
        for n in notes:
            if float(n["at"]) >= t and n["kind"] != "event":
                cited |= named(n["body"])
        earlier = [i for i in ids if cards[i]["created"] < t and i != c["id"]]
        gt = {i for i in cited if i in set(earlier)} - seen_at_claim
        if not gt:
            skipped["cites no earlier card it could not already see"] += 1
            continue
        replays.append((c, t, gt, earlier))
        if a.limit and len(replays) >= a.limit:
            break

    results = {arm: {b: {"recall": [], "hit": [], "tokens_per_found": [], "has_decision": []} for b in BUDGETS} for arm in ARMS}
    misses = []
    selector = LazyGreedySelector(lambda_=0.5, kind_boost=1.4)
    for c, t, gt, earlier in replays:
        project = c["meta"].get("project")
        accept = ACCEPT.search(c["description"])
        query = c["title"] + ("\n" + accept.group(1)[:300] if accept else "")
        qv = np.array(emb.embed(query), dtype=np.float32)
        qv /= np.linalg.norm(qv) + 1e-9
        notes_of = {i: comments.get(i, []) for i in earlier}
        cost = {i: tokens_of(entry_text(cards[i], notes_of[i], t)) for i in earlier}
        is_dec = {i: (decided_at(cards[i]) or 1e18) < t for i in earlier}

        def last_active(i):
            ts = [float(n["at"]) for n in notes_of[i] if float(n["at"]) < t]
            return max([cards[i]["created"], *ts])
        order = {}
        order["newest"] = sorted([i for i in earlier if cards[i]["meta"].get("project") == project], key=lambda i: -last_active(i))
        order["bm25"] = bm.rank(words(query), earlier)
        cos = {i: float(V[i] @ qv) for i in earlier}
        order["cosine"] = sorted(earlier, key=lambda i: -cos[i])
        order["hybrid"], fused = rrf(order["bm25"], order["cosine"][:300])
        # the fixed selector: fused order, a decision boost, near-duplicates skipped
        boosted = sorted(order["hybrid"], key=lambda i: -(fused[i] * (1.4 if is_dec[i] else 1.0)))
        packs = {}
        for b in BUDGETS:
            for arm in ("newest", "bm25", "cosine", "hybrid"):
                packs[(arm, b)] = fill(order[arm], cost, b)
            cands = [Scored(id=i, text=entry_text(cards[i], notes_of[i], t), tier="semantic", score=fused[i], tokens=cost[i], embedding=V[i],
                            metadata={"tag": "decision" if is_dec[i] else ""}) for i in order["hybrid"][:150]]
            packs[("selector", b)] = [s.id for s in selector.select(qv, cands, b)]
            chosen, used = [], 0
            for i in boosted:
                if used + cost[i] > b or any(float(V[i] @ V[j]) > 0.9 for j in chosen):
                    continue
                chosen.append(i)
                used += cost[i]
            packs[("fixed", b)] = chosen
        for (arm, b), pack in packs.items():
            found = gt & set(pack)
            r = results[arm][b]
            r["recall"].append(len(found) / len(gt))
            r["hit"].append(1.0 if found else 0.0)
            r["tokens_per_found"].append(sum(cost[i] for i in pack) / len(found) if found else None)
            r["has_decision"].append(1.0 if any(is_dec[i] for i in pack) else 0.0)
        best = packs[("hybrid", 1000)]
        if not gt & set(best):
            misses.append({"card": c["id"][:8], "project": project, "cited": sorted(x[:8] for x in gt),
                           "cited_rank_in_hybrid": sorted(order["hybrid"].index(x) + 1 if x in order["hybrid"] else None for x in gt)[:5]})

    def mean(xs):
        xs = [x for x in xs if x is not None]
        return round(sum(xs) / len(xs), 4) if xs else None
    summary = {arm: {str(b): {k: mean(v) for k, v in results[arm][b].items()} for b in BUDGETS} for arm in ARMS}
    newest = summary["newest"]["1000"]["recall"] or 0
    search_arms = ("bm25", "cosine", "hybrid", "selector", "fixed")
    best_arm = max(search_arms, key=lambda arm: summary[arm]["1000"]["recall"] or 0)
    best = summary[best_arm]["1000"]["recall"] or 0
    lift = (best - newest) / newest if newest else None
    import random
    rnd = random.Random(7)
    pairs = list(zip(results[best_arm][1000]["recall"], results["newest"][1000]["recall"]))
    diffs = []
    for _ in range(2000):
        sample = [pairs[rnd.randrange(len(pairs))] for _ in pairs]
        diffs.append(sum(x for x, _ in sample) / len(sample) - sum(y for _, y in sample) / len(sample))
    diffs.sort()
    ci = (round(diffs[50], 4), round(diffs[1949], 4)) if pairs else (None, None)
    verdict = ("build the claim-time pack" if lift is None or lift >= 0.25 else "delete the selector, keep plain search" if lift < 0.10
               else "try it live on ten cards")
    out = {
        "benchmark": "card_replay/1", "db": Path(a.db).name, "ran_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "seconds": round(time.time() - started, 1), "cards": len(cards), "replayed": len(replays), "skipped": dict(skipped),
        "cited_per_card": mean([len(g) for _, _, g, _ in replays]), "budgets": BUDGETS, "results": summary,
        "decision_rule": {"budget": 1000, "baseline": "newest", "baseline_recall": newest, "best_arm": best_arm, "best_recall": best,
                          "lift": None if lift is None else round(lift, 4), "verdict": verdict,
                          "best_minus_baseline_recall_95ci": ci, "cards": len(replays),
                          "selector_vs_hybrid": round((summary["selector"]["1000"]["recall"] or 0) - (summary["hybrid"]["1000"]["recall"] or 0), 4),
                          "fixed_vs_hybrid": round((summary["fixed"]["1000"]["recall"] or 0) - (summary["hybrid"]["1000"]["recall"] or 0), 4)},
        "worst_misses": misses[:20],
    }
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out["decision_rule"], indent=1))
    print("replayed", len(replays), "of", len(cards), "cards; skipped", dict(skipped))
    for arm in ARMS:
        print(f"  {arm:9}", "  ".join(f"{b}: recall {summary[arm][str(b)]['recall']} hit {summary[arm][str(b)]['hit']}" for b in BUDGETS))


if __name__ == "__main__":
    main()
