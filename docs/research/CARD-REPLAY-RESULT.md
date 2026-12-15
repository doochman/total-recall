# Card replay: the result (13 December 2026)

Decision c62dd2cc said: run the one-day card-replay benchmark first, salvage what wins, archive the rest. This is that run.

**Verdict by the rule written before the run: delete the selector, keep plain search.** No search arm found meaningfully more of
the cards an agent later needed than simply showing the project's most recent cards. Today's selector made packs worse.

## What was measured

`benchmarks/card_replay.py` replays every closed card of the live backlog (a copy of the database, 843 cards) as of the moment it
was claimed. For each, it builds a context pack from what existed before that moment with six arms, at 500, 1,000 and 2,000
tokens. It then counts how many of the earlier cards that the card's own later comments cited were in the pack. Cards the agent
could already see are not counted: its blockers, its parent, and ids in its description. Raw output:
`benchmarks/results/card_replay.json`. That file carries ids and project names only.

33 cards qualified. 170 closed cards had no claim or evidence time, and 139 cited nothing new. Each qualifying card cited 2.4
earlier cards on average.

| Arm | recall @500 | @1,000 | @2,000 |
|---|---|---|---|
| newest: recent cards of the same project | 0.32 | **0.55** | 0.60 |
| bm25: keyword search | 0.35 | 0.54 | 0.64 |
| cosine: MiniLM embeddings | 0.26 | 0.43 | 0.55 |
| hybrid: the two fused, as `search()` does | 0.36 | 0.51 | **0.68** |
| selector: hybrid, then today's LazyGreedySelector | 0.28 | 0.40 | 0.61 |
| fixed: hybrid order, decisions first, near-duplicates skipped | **0.43** | **0.57** | 0.67 |

- **Rule at 1,000 tokens:** the best arm (fixed) beats `newest` by 4.5%. The threshold to build was 25%, and under 10% means delete
  the selector. The 95% bootstrap interval of the difference is −0.17 to +0.21: with 33 cards, search is not shown to help at all.
- **Today's selector costs 11 points** against plain hybrid at 1,000 tokens. Its re-scoring by raw cosine, found in
  MEMORY-ENGINE-SALVAGE.md, shows up as a real loss.
- **Embeddings alone are the weakest arm.** Card text is short and full of names and ids that keywords catch better.
- **Search only starts to pay at 2,000 tokens** (hybrid 0.68 against newest 0.60), and the same caveat about sample size applies.

## What this means for the product

1. The claim-time context pack (98524a32) should start with the project's most recent cards and keyword search, using the
   "fixed" ordering (decisions first, no near-duplicates) if anything. It should not use `get_context` or the memory engine.
2. `LazyGreedySelector` goes with the memory-era code (4aa2767a). Nothing in the product should call it.
3. Precedent ("you decided this way before") was not tested here. It needs its own small test over the answered decisions.
4. Run this again when the backlog has three times as many evidenced claims. The script is cheap: about 30 seconds.

## Not proven

- 33 cards is a small sample, and the interval crosses zero.
- Citations in comments are a proxy for "what the agent needed". Agents also read files and pages that no card names.
- Card descriptions are read as they are now, not as they were at claim time. A description edited later could leak.
