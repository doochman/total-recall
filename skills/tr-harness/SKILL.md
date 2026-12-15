---
name: tr-harness
description: Work a Total Recall backlog as an execution loop for any project (command-center, tower-products, total-recall): start a timer, claim the next card for your model tier, work it to its Accept line, put evidence and screenshots on the card, release with a question when stuck, raise decisions as choices. Use when asked to "work the backlog", "run the harness", "loop through the backlog", for overnight or timed autonomous sessions, or with /loop. This replaces cc-harness; cc-backlog still defines the Command Centre's spine and rules.
---

# The backlog is the harness

The contract is `docs/HARNESS.md` in the total-recall repo (`~/00-plenary/dustlabs/total-recall/total-recall`). It is plain HTTP, so
this skill is a thin wrapper: the command line is `tr-board` (a link to `scripts/tr`), the API is `http://127.0.0.1:8000`, and the
board for people is `http://127.0.0.1:7331/board`. If the Hive does not answer, say so and stop; do not keep a list anywhere else.

Set who you are once: `export TR_AGENT=<your model name>` (for example `claude-fable-5-2`). Your tier is `frontier` for the
strongest model, `capable` for a good hosted or large local model, `local` for a small local one.

## The loop

1. **Timer.** If you were told a length of time: `tr-board timer <name> <minutes>`, and `tr-board timer <name>` at the top of every
   turn. When it says EXPIRED, finish or release the card you hold and stop. Your own sense of time is wrong.
2. **Claim.** `tr-board next <project> --tier <your tier>`. Nothing returned means nothing you may work: stop. Never pick a card by
   hand, never take a `DECIDE`, never take two.
3. **Read.** First `tr-board context <id>`: one pack with the card, the decisions it depends on, what its blockers handed in, related cards and its last notes, inside a budget. Then the card, its timeline, its blockers, its `vision` links (read the part of the target state before designing anything
   a person will see), and its `model_why`. Anything stated as a fact on the card is a claim to check, not a given.
4. **Work** to the Accept line, under the standing gates of the repository you are touching (read its CLAUDE.md; run its local
   checks before any push). Nothing outward (push, deploy, delete, message) unless the card names it.
5. **Evidence.** `tr-board note <id> --kind evidence "<what changed, the commit, the test output, what is not proven>"` and
   `tr-board attach <id> <screenshot> "<caption>"` for anything a person sees.
6. **Close.** `tr-board done <id> "<evidence>"` only when Accept is true. If it is partly true, say exactly what is left and
   `tr-board release <id> "<reason>"`. If the card needed a stronger model than its tier, release it and say which tier.
7. **Discover.** New work becomes a new card (`tr-board new <project> "<title>" sprint=later badge=… size=… model_tier=… "description=**Accept.** …"`),
   priority 200 or later, with an Accept line. Put it in the backlog; do not do it.
8. **Decide.** A choice that is a person's becomes a decision card: `kind=decide`, two to four `options` (`{key,label,detail}`),
   `recommended`, your reasoning in the description, and `blocked_by` on the card that waits for it. Then take the next card.
9. **Learn.** Store anything a later session needs (a trap, a surprise) with `POST /api/store`, tagged with the project and card.
10. **Report.** At the end of a timed loop, one handover comment on the sprint's map card: done (with ids), released and why,
    decisions raised, cards discovered, time used (from the timer).

## Do not

Answer a decision. Mark done with the Accept line untrue. Prepend logs to a description. Grow the sprint. Push, deploy or delete
without the card saying so. Keep working after the timer says stop.

## The Command Centre

For `command-center` cards also read `cc-backlog`: the flow is the architecture, six doors, say each number once, tell the truth
about what is not proven, and the tech track never depends on the Centre. The Command Centre is not rewritten: reuse what is there
and prefer small changes with a large effect.
