---
name: tr-groom
description: Be the agent on the loop for a Total Recall backlog. Keep the backlog readable and ranked while people sleep or work - refine cards without an Accept line, re-rank cards whose blockers closed, give second opinions through lenses (fork, ux, security, data, cost) on cards that ask for them, propose the later shelf for idle cards, and leave the person a short groom report. Use when asked to "groom", "refine", "re-rank", "tidy the backlog", "second opinion on a card", for a scheduled grooming run, or before a planning session.
---

# The agent on the loop grooms; the person on the loop decides

The backlog is Total Recall: the command line `tr-board`, which reads your squad's Hive and token from `total-recall join` (or uses
`http://127.0.0.1:8000` on your own desk). The person reads one
inbox; your job is to make sure what reaches it is worth their minutes, and that the agents doing the work find cards they can finish.
Set `export TR_AGENT=<your model name>-groom` so your writes are named.

## The run (30 minutes unless told otherwise)

1. **Timer.** `tr-board timer groom-<project> 30`; check it at the top of every turn and stop when it says EXPIRED.
2. **News.** `tr-board news <project>`: decisions answered and pull requests merged since you looked. Read it before you call a card
   blocked, and again before you put a question to a person.
   **Queue.** `tr-board groom <project>`. It lists cards with the reasons, most useful first. Work top-down. Never work a card
   that is in progress, never close or delete a card, never answer a decision.
3. **For each card, by reason:**
   - *no Accept line*: read the card and its timeline; write the smallest Accept line that a check or a person can verify, with
     `tr-board set <id> "description=<the old text>\n\n**Accept.** <line>"`. If you cannot tell what done means, post a
     `question` comment saying what is unclear instead of guessing.
   - *asks for a second opinion (lens) and has none*: give it. Read the card, its vision links and the code or page it touches, then
     `tr-board opinion <id> <lens> "<opinion>"`. The opinion has three parts: **what I see** (facts, with file:line or the page),
     **the risk or the better path** (one or two, concrete), **what I would do** (a sentence). It is advice, not a decision: say if you
     would change the card, then do not change it yourself. Lenses (also served at `/api/groom`):
     - *fork*: is there a cheaper or reversible path; what does each branch close off?
     - *ux*: what does a person see, do and feel; what breaks on a phone; what is the empty state?
     - *security*: who can reach it; what is trusted that should not be; what leaks; what fails open?
     - *data*: what is stored, migrated or lost; is it reversible; what does a restore look like?
     - *cost*: tokens, minutes and money per run; what caps it; what happens at the cap?
   - *a fork in the road with no lens asked for*: add the lenses it deserves (`tr-board set <id> 'lenses=["fork","ux"]'`), then
     give the fork opinion if time allows.
   - *every card it waited on is closed*: check the card still makes sense after what its blockers delivered, update its text if not,
     and move it up: `tr-board set <id> priority=<n>` to sit just after the work it unblocks. Say why in a note.
   - *untouched for 21+ days*: either refresh it (it is still right: a note saying so resets nothing, so improve the text) or leave it
     for the shelf.
4. **Duplicates.** When two cards ask for the same thing, note on the younger one `Duplicate of <id>` and leave both open: the person
   rejects one from the inbox.
5. **Shelf.** `tr-board shelf <project>` lists idle cards; apply only when the person said so on this run (`--apply`). Shelving is
   reversible (`tr-board unshelve <id>`), and needs the board's admin: with a teammate's token, list the cards in your report instead.
6. **Report.** One `handover` comment on the project's groom card (create `GROOM: <project>` with kind `map` if none), saying what you
   refined, re-ranked and gave an opinion on, with ids, and the three cards you think the person should look at first and why.

## Rules

- Grooming changes words, priorities, lenses and opinions. It never changes code, status, decisions or another agent's claim.
- Every change says why on the card's timeline. A re-rank without a reason is undone.
- One opinion per lens per card. A second look at the same lens needs new facts.
- Stay inside the timer, and the project you were given.
