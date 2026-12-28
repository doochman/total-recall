---
name: tr-harness
description: Work a Total Recall backlog as an execution loop for any board: start a timer, claim the next card for your model tier, work it to its Accept line, put evidence and screenshots on the card, release with a question when stuck, raise decisions as choices. Use when asked to "work the backlog", "run the harness", "loop through the backlog", for overnight or timed autonomous sessions, or with /loop.
---

# The backlog is the harness

The contract is `docs/HARNESS.md` in the total-recall repository. It is plain HTTP, so this skill is a thin wrapper around the
command line `tr-board` (installed with total-recall). On a squad's shared board, `total-recall join` set up the Hive's address and
your person's token, and `tr-board` reads them by itself; on your own desk it uses `http://127.0.0.1:8000`. `total-recall doctor`
says what is missing. If the Hive does not answer, say so and stop; do not keep a list anywhere else.

Set who you are once: `export TR_AGENT=<your model name>` (for example `claude-fable-5-2`). Your tier is `frontier` for the
strongest model, `capable` for a good hosted or large local model, `local` for a small local one.

## The loop

1. **Timer.** If you were told a length of time: `tr-board timer <name> <minutes>`, and `tr-board timer <name>` at the top of every
   turn. When it says EXPIRED, finish or release the card you hold and stop. Your own sense of time is wrong.
2. **Claim.** `tr-board next <project> --tier <your tier>`. News printed above the card is what changed since you looked: read it first. Nothing returned means nothing you may work: stop. Never pick a card by
   hand (`tr-board claim <id>` is for a card a person handed you by name), never take a `DECIDE`, never take two.
3. **Read.** First `tr-board context <id>`: one pack with the card, the decisions it depends on, what its blockers handed in, related cards and its last notes, inside a budget. Then the card, its timeline, its blockers, its `vision` links (read the part of the target state before designing anything
   a person will see), and its `model_why`. Anything stated as a fact on the card is a claim to check, not a given.
4. **Work** in the card's own worktree: `tr-board start <id>` makes a branch `tr/<id>-…` in your clone of the card's repository
   (your squad's mapping) and writes the context pack to `.tr/context.md` there. Work to the Accept line under the standing gates
   of that repository (read its AGENTS.md or CLAUDE.md; run its local checks before any push). Nothing outward (push, deploy,
   delete, message) unless the card names it. A card someone else holds is theirs: take the next one.
5. **Evidence.** `tr-board note <id> --kind evidence "<what changed, the commit, the test output, what is not proven>"` and
   `tr-board attach <id> <screenshot> "<caption>"` for anything a person sees.
6. **Hand in.** `tr-board done <id> "<evidence>"` only when Accept is true. It moves the card to `needs-review`, not done: a
   person accepts it in their inbox, or it closes when its pull request merges (pushed and a PR opened is review; merged is done).
   `done` refuses a decision or a person step: those are a person's. If Accept is partly true, say exactly what is left and
   `tr-board release <id> "<reason>"`. If the card needed a stronger model than its tier, release it and say which tier.
   **Before you ask a person anything, read the news** (`tr-board news <project>`): the decision may be answered or the pull request
   merged since you looked. Ask only what is still open.
   **A give-back that asks a person something brings the choice:** `tr-board release <id> "<question>?" --options "a=…|b=…" --rec a`
   (or `release` / `evidence` kind question with `options` + `recommended` in the work MCP). The Hive refuses a question
   without options (422); with them it opens a decision the card waits for, so do not open a second DECIDE card for it.
   **Then go back to 2.** Handed in or given back, take the next card. A run stops only when `next` returns nothing or the timer
   expires, or when it offers a card you already gave back in this run (then nothing new is left): one card you could not finish
   is never a reason to stop. A card given back comes last, so `next` offers the others first.
7. **Discover.** Look first (`tr-board like <words>`): add to the card that is already there. Otherwise new work becomes a new card (`tr-board new <project> "<title>" sprint=later badge=… size=… model_tier=… "description=**Accept.** …"`),
   priority 200 or later, with an Accept line. Put it in the backlog; do not do it.
8. **Decide.** A choice that is a person's becomes a decision card: `kind=decide`, two to four `options` (`{key,label,detail}`),
   `recommended`, your reasoning in the description, and the card that waits for it blocked on it (`tr-board block <card> <decision>`). Then take the next card.
   **Everything you hand a person is a choice.** A YOU card, a question or a give-back also carries `options` (two or three
   `{key,label,detail}`) and `recommended`, so the person picks one, writes "something else", or trashes the card from the inbox.
9. **Learn.** Anything a later session needs (a trap, a surprise) goes on the card as a note that starts `Lesson:`
   (`tr-board note <id> "Lesson: …"`); the board's owner compiles lessons into the repository's AGENTS.md.
10. **Report.** At the end of a timed loop, one handover comment on the sprint's map card: handed in (with ids), released and why,
    decisions raised, cards discovered, time used (from the timer).

## Do not

Answer a decision. Mark done with the Accept line untrue. Prepend logs to a description. Grow the sprint. Push, deploy or delete
without the card saying so. Keep working after the timer says stop.

## Your repository's own rules

Each repository the board works on keeps its own rules in its AGENTS.md or CLAUDE.md. They come before this skill: read them before
the first change, and follow its checks, its commit identity and its pull request rules.
