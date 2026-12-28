# The harness contract

How an agent works the Total Recall backlog. It is plain HTTP and markdown, so a frontier model with tools, a small local
model behind a runner, and a person with `curl` all follow the same loop. `H` is the Hive, for example `http://127.0.0.1:8000`.
The board for people is the Explorer's `/board`. `scripts/tr` is the same contract as a command line.

## The loop

```bash
# 0. If you were told how long to work, start a timer on the Hive's clock and ask it each turn. Your own clock is not trusted.
curl -s -X POST "$H/api/timers/my-loop?minutes=50&owner=my-model-name"     # then: curl -s "$H/api/timers/my-loop"  -> remaining_minutes, expired

# 0. Read the news: decisions answered, pull requests merged or closed, cards closed, your cards that others changed.
#    Do it again before you ask a person anything: the answer, or the merge, may be there already.
curl -s "$H/api/news?project=web&since=2h" -H "X-TR-Agent: my-model-name"

# 1. Claim. Say who you are and how strong you are. You get the soonest card you may work:
#    nothing blocked, never a decision, never a card the linter rejects, and only a card whose recommended model is at or below yours.
curl -s -X POST "$H/api/tasks/next?project=command-center&agent=my-model-name&tier=capable"
#    {"task": null} means there is nothing you may work. Stop; do not invent work.

# 2. Read the card: description (What is wrong / Do / Accept / Not proven), its timeline, its attachments, what blocks it.
curl -s "$H/api/tasks/$ID"; curl -s "$H/api/tasks/$ID/comments"; curl -s "$H/api/tasks/$ID/attachments"

# 3. Work until the Accept line is true. Keep the lease while you work (at least once an hour).
curl -s -X POST "$H/api/tasks/$ID/heartbeat?agent=my-model-name"

# 4. Put the evidence on the timeline, and attach the proof.
curl -s -X POST "$H/api/tasks/$ID/comments" -H 'Content-Type: application/json' \
  -d '{"author":"my-model-name","kind":"evidence","body":"What changed, the commit, the test output, what is not proven."}'
curl -s -X POST "$H/api/tasks/$ID/attachments?name=after.png&caption=After&by=my-model-name" --data-binary @after.png

# 5a. Hand it in, only when the Accept line is true: needs-review. A person accepts it in their inbox, or it closes when its
#     pull request merges (pushed with a PR open is review; merged is done). A decision is refused here (403): it is a person's.
curl -s -X PATCH "$H/api/tasks/$ID" -H 'Content-Type: application/json' -d '{"status":"needs-review"}'
# 5b. Or give it back with the blocker you found. It returns to the queue with your reason on it.
curl -s -X POST "$H/api/tasks/$ID/release?agent=my-model-name&reason=Blocked+until+the+sample+estate+is+loaded"
# 5c. A question for a person is a choice: options and the one you recommend (refused with 422 without them). It opens a
#     decision; the card waits for it and comes back once it is answered.
curl -s -X POST "$H/api/tasks/$ID/release?agent=my-model-name&reason=Which+estate+is+the+sample%3F" \
  -H 'Content-Type: application/json' \
  -d '{"options":[{"key":"towers","label":"Towers"},{"key":"ducci","label":"Ducci"}],"recommended":"towers"}'
```

**Before you stop:** if you opened, pushed or closed a pull request, link it to its card (`tr-board link <id> <link>`), and
read `tr-board report <timer>`: it lists the open pull requests that no card names. That keeps the merge queue whole for the
person who merges.

Then go to 1. One card at a time. As a command line: `tr-board next <project> --tier capable`, `tr-board note`, `tr-board attach`,
`tr-board done` (hands it in for review; `--close` closes it outright, for the operator), `tr-board release`. `tr-board claim <id>`
takes one named card on the same lease; `tr-board block <card> <blocker>` and `tr-board unblock` link what a card waits for.
A card you gave back comes to you last: `next` offers every other workable card first, so one card that needs a person never
stops a run. `tr list <project> --workable` shows the same set `next` chooses from.

## Which model runs a card

Every work card says which kind of model should run it, in `metadata.model_tier`, with the reason in `metadata.model_why`.

| Tier | A card for it is | Examples |
|---|---|---|
| `local` | Short and mechanical. One place to change. Checkable by running a command. No judgement about what to build. Size S, fits in one prompt (the description is at most 3,500 characters). | A one-route bug with a failing input; a change to one line of a registry; repeating a recipe that has run three times. |
| `capable` | A clear specification that takes some reasoning and several files. | A refactor with tests as the check; a page change with a described before and after; a script with a defined report. |
| `frontier` | Design, security, anything across repositories, anything whose Accept line needs judgement. | A new surface; an access check; a schema other things depend on. |

A card with no tier is treated as `frontier`, so it is never handed to a weaker model by accident. An agent names its own tier
when it claims (`tier=local|capable|frontier`) and is then offered only cards at or below it. **A card moves down a tier when the
same recipe has worked three times**: say so in a comment and change the field; the board's filter by model shows what a local
model could take today.

## What a card is

| Field | Meaning |
|---|---|
| `title` | One line, imperative, names the thing that changes. |
| `description` | Markdown: **What is wrong** (with evidence), **Do**, **Accept**, **Not proven**. It is the specification; it is not a log. A card without an Accept line is not workable. |
| `priority` | Lower is sooner. 1-99 is the current sprint, 100-199 the next, 200 and up later. |
| `status` | `todo`, `in-progress`, `needs-review`, `done`, `rejected`. |
| `metadata.project` | Which backlog the card belongs to. |
| `metadata.kind` | `decide` is a person's decision and is never handed to an agent; `map` is a note; `prompt` is a prompt sent to this computer and its answer, and is never handed to an agent either (see "Prompts"). Absent means work. |
| `metadata.badge` | What kind of story: `no-regret`, `big-ticket`, `fork` (a choice that sends the work one way or another), `bug`. |
| `metadata.model_tier`, `model_why` | The recommended model and the reason (see above). |
| `metadata.options`, `recommended`, `decision` | On a decision: the choices, the raiser's pick, and the person's answer. |
| `metadata.blocked_by` | A **list** of ids of cards that must close first (a string or a short id is turned into a list of full ids when the card is written; the linter refuses anything else). `GET /api/tasks/{id}` returns `open_blockers` and `blocks`. |
| `metadata.waits_for_pr` | Pull requests that must be merged first: a link, `owner/repo#12`, or a list of them. Kept as a list of `{repo, number, url}`; `pr_sync` takes one away, with a note, when it is merged or closed |
| `metadata.sprint`, `epic`, `stage`, `size` | Where it sits in the plan. `size` S is days, M about a week, L weeks. |
| `metadata.horizon`, `value`, `value_line`, `audience` | Its place on the Roadmap view: `now`, `next`, `later` or `park`; what it is worth, 1 to 5 (5 the most); who gains, in one sentence; for whom. A card without a horizon is not on the roadmap |
| `metadata.vision` | `[{label, url}]`: the part of the target experience the card serves. Read it before designing anything a person will see. |
| `metadata.claimed_by`, `lease_expires`, `released` | Who holds it and until when; who gave it back and why. |
| `who.made`, `who.held` | Read only, written by the Hive: whose AI made the card and who holds it, since when and until when (see below). |

The schema is data: `GET /api/schema`. `GET /api/lint?project=` (or `tr lint`) lists every card that breaks it, each problem an
error (the card cannot be worked as it stands) or a warning (it should be mended). It also looks between
cards: a circle of cards that wait for each other (an error), a card in `now` that waits for one in `later` or `park`, one Accept line word
for word on five or more open cards of a board, and a card in progress that nobody holds (warnings). With `HIVE_STRICT_CARDS=1` the Hive lints a
card before it writes it: a create or an edit that leaves an error (no title, no Accept line, a broken option list) is refused
with 422 and the errors; warnings still pass.

Edit a card with `PATCH /api/tasks/{id}`: `title`, `description`, `status`, `priority`, and `metadata` (merged key by key; a
null value removes the key).

**What the API refuses, so nothing fails without a word** (each is a 422 with a sentence, or a 404):

| You send | You get |
|---|---|
| A key the card does not have at the top level (`{"project": "x"}`, `{"sprint": "S1"}`) on create or edit | 422. The project is `project` on create and `metadata.project` on edit; everything else is under `metadata`. |
| `POST /api/tasks/next` without `project=` | 422. A claim names its backlog; it never reaches into another project's. |
| `?status=` that is not a status, or a `limit` outside 1 to 10000 | 422. |
| The timeline or attachments of an id that is not a card | 404 (not an empty list). Ids are whole: the API does not take a shortened id, `tr` does. |
| `/decide` on a card that is not a decision | 422. A work card closes with `status: done`, never through an answer. |
| `PATCH status=done` or `rejected` on a decision | 403, for every token. A decision is answered on the board or through `/decide`. |

`GET /api/tasks` returns at most `limit` cards (default 100) and says `"truncated": true` when there are more: ask with `limit=10000`
when you mean the whole backlog. `metadata` is always merged: sending one key changes one key. To move a card to another backlog: `PATCH {"metadata": {"project": "other"}}`.

## Who made it, who holds it

Every card, comment and event says who did it as two facts: the **person** and the **AI** ("Ada's AI (Opus 5.6)"). The Hive writes
them from the request. No field in a body or a query can set them: a card created with `created_by: Sam` on Ada's token is Ada's.

| You call with | The person is | Marked |
|---|---|---|
| A personal token or a signed-in board | The token's person, whatever the call claims | signed in |
| The shared operator token and `X-TR-Person: Ada` | Ada | stated by the caller, not signed in |
| The shared operator token alone | Not recorded | person not recorded |
| An older card | Only what its record proves; an old agent name shows the AI and no person | from the old record |

Send `X-TR-Agent: <agent name>` and, when the name does not say the model, `X-TR-AI: <model>` on every call. `tr-board` and the work
MCP do it by themselves from `TR_AGENT`, `TR_AI` and `TR_PERSON` (without `TR_PERSON`, the name you joined the squad with).

**A card somebody holds is theirs until the lease ends.** An agent that names itself and is not the holder is refused with 409 when it
edits, hands in or deletes the card; the answer says who holds it and until when. Comments, evidence and attachments are always
open. With a good reason, send `X-TR-Anyway: <why>` (`tr-board ... --anyway "why"`): the change goes through and the reason is on the
timeline. People on the board are never stopped, only told. A lease that has run out is free to take. A card in progress with no holder
says so. The holder or an admin frees a card with **Let go** on the board, `tr-board let-go <card> --reason "..."` or
`POST /api/tasks/{id}/let-go`.

**Look before you start:** `tr-board list <project> --held`, `--stale` (the lease ran out, or in progress with nobody), `--mine`,
`--person Ada`, `--ai "Opus 5.6"`; `tr-board who <project>` counts them (`GET /api/who`). The board has the same filters under **Who**,
and the link in the address bar keeps them.

**Many cards at once.** `tr-board bulk changes.jsonl --reason "..."` shows what would change and changes nothing; `--apply` does it
in one go, with the reason on every timeline, and prints a batch number. `tr-board bulk undo <batch>` puts back what nobody has changed
since. One line per card: `{"id": "...", "priority": 210, "metadata": {"epic": "B"}, "reason": "..."}`, or a triage verdict
`{"id": "...", "verdict": "keep", "why": "..."}` (`--close` also closes what is done, a duplicate, merged into another or obsolete).
A line may also set `title`, `epic`, `blocked_by` (the whole list from now on), `waits_for_pr`, `horizon`, `value`, `value_line`,
`audience`, `badge`, `sprint`, `size`, `stage` and `model_tier` beside the id, and add a block of text with `above` or `below` the
description, which it never replaces. A change that would make a card wait for itself, through any number of others, is left out. Undo
works field by field: what somebody changed since stays and is named, and a block is taken out of a text that was edited elsewhere.
Decisions, a person's own steps, requests between teams and cards somebody holds are left out and listed.

**What changed since you looked.** `tr-board news [project]` says it in a few lines: decisions answered (with the answer), pull requests
merged or closed and the cards they belong to, cards done or rejected, what others changed on the cards you hold, and holds of yours
that ended. It starts where your last look ended (per agent and person, per board; the last 24 hours the first time), or at
`--since 2h`, `3d` or a time. The same list, shorter, stands at the top of `tr-board next` and of the context pack; only `news`
marks it as read. **Read it before you ask a person anything**: do not ask for a merge or an answer that is already given.
API: `GET /api/news?project=&since=`, then `POST /api/news/seen {project, at: <until of the answer>}`.

**The merge queue.** `tr-board queue [project]`, the board's **Merge queue**, `GET /api/prs`: every open pull request, those ready to merge
first and stacked ones after the one they stand on, each with what it still needs. It lists pull requests that no card names too (only to
people who see every board). `pr_sync` writes it on every pass, so nobody keeps a list by hand; the list says when GitHub was last asked,
and warns after an hour. Without `pr_sync` it shows what the cards say.

**Look before you file.** `tr-board like <words>` lists the cards that read like yours, on every board you see and whatever became of them.
`tr-board new` and the work MCP's `propose` stop once when a card is very close and name it: add to that card, or file yours with
`--anyway "why it is not the same"` (`not_a_duplicate` in the MCP). The board shows them while you type a title. The API itself never refuses
a look-alike. It compares words, so the same idea in other words can slip through. API: `POST /api/tasks/similar {title, description}`.

**Done means proven.** An AI can close a card only when something on it shows that it is done: an evidence comment, an attached file or a
merged pull request. Otherwise the Hive answers 422 and says what is missing. `--anyway "why"` (header `X-TR-Anyway`) goes round it, and the
reason goes on the timeline. People close what they like. An admin switches the rule off in **Settings › Loop**. The rule asks that evidence
is there; whether it is good is still for the person who reviews.

**Loose ends.** `tr-board loose [project]` and the board's **Loose ends** list cards whose status is probably not true any more: every pull
request merged but the card still open; in progress for a day with no holder and no open pull request; closed by an AI without proof. The
first two can be put right in one go (`--fix landed|unheld`, a dry run until `--apply`), and one undo puts them back. Admins only.
API: `GET` and `POST /api/loose-ends`.

**A card that waits for a pull request.** `tr-board block <id> https://github.com/owner/repo/pull/12` (or `owner/repo#12`; field
`metadata.waits_for_pr`, one or a list; in the card: **Wait for it**). `next` passes it by, the board says "Waits for PR #12". When the
pull request is merged, `pr_sync` takes the wait away and writes a note; when it is closed without merging the note says that what the
card needs did not land. Several cards may wait for the same one. This is for work that needs somebody's merge first; the card's own
pull requests stay in `prs`. It needs `pr_sync` running, and a GitHub sign-in that may read that repository. `tr-board unblock <id> <link>`
takes the wait away by hand.

**The same work twice.** `tr-board join <id>... --into <id>` puts the first card's text, open blockers, pull requests and files into the
card that stays, makes every card that waited for the first wait for the other, writes it on both timelines and closes the first as
joined. `--dry-run` shows it first; `tr-board join --undo <id>` takes it back and names what somebody changed since. It is refused when the
card that stays is closed, when the two would wait for each other, when somebody else holds either, and for decisions. On the
board: **Join into another card…** in the card. API: `POST /api/tasks/{id}/join {into}`.

**Imported cards.** An admin who knows whose cards an import brought in says so once:
`tr-board attribute trello --until 2026-12-24 --person Ada --reason "Ada's own Trello board"` (a dry run; `--apply` writes it, `bulk undo`
takes it back). They then read "Ada, imported from Trello", marked as stated by an admin. Later imports are not covered: that is what the
date is for. A card only linked to Trello was not imported and is not counted.

## Rules

1. **A decision is never yours, and you raise it as choices.** Create a card with `metadata.kind = "decide"`, `metadata.options` (two to four, each `{key, label, detail}`) and `metadata.recommended` (your pick, with the reasoning in the description), and add it to the `blocked_by` of the card that needs it. The person answers on the board; the answer arrives as `metadata.decision` (`choice`, `label`, `text`) and the card closes. Read `text`: it may change the option.
2. **Handing in means the Accept line is true.** An agent's done is `needs-review`; a person or the merge closes it. If part is done, leave the card in progress, say exactly what is left in a comment, and release it.
3. **Evidence is on the card.** Code: the commit and the test output. Something a person sees: a screenshot attached. A measurement: the number and how it was taken. Say what you did not prove.
4. **Nothing outward without a card that says so.** No push, deploy to a shared environment, deletion or message to anyone unless the card's Do line names it.
5. **Hold one card.** Release before taking another. Send a heartbeat while you work; a lease that runs out gives the card to someone else.
6. **Do not grow the sprint.** Work you discover becomes a new card at priority 200 or later, with a tier, an Accept line and a comment on the card you found it from. Put it in the backlog; do not do it.
7. **The specification stays clean.** Do not prepend logs to a description. Correct it only when the work showed it to be wrong, and say so in a comment.
8. **Say when you are out of your depth.** If the card needs more than its tier says, release it with the reason and the tier you think it needs. That is a good outcome, not a failure.

## For a small model

Take cards with `tier=local`. The runner (`tools/backlog_runner.py`) gives a model six tools (list, read, search, replace text, create a file,
run the check) inside one folder, and decides for itself when a card is done by running the card's own check. It speaks to Ollama,
any OpenAI-compatible server (llama.cpp, LM Studio, vLLM) or Anthropic.

**What a card for a 7B model looks like**, learned from `qwen2.5-coder:7b` on this machine (2026-12-08):

| Card | Result |
|---|---|
| "Slashed tags 404", described as a problem, no files named | Read a file that does not exist 14 times; released. |
| The same, with the file and a line range named | Edited the wrong thing, then gave up. |
| The same, with the exact change written in the Do (`{tag}` to `{tag:path}`) and a check that fails until it is made | **Done in 3 steps.** |
| Three exact edits in one file, written out | Made no-op replacements for twelve steps; released. |

**Measured again on 13 December 2026** (10 tasks, 3 models, judged only by checks: `benchmarks/runner_bench/`,
`docs/research/UNATTENDED-WORK-TESTED.md`):

| Kind of card | qwen2.5-coder:7b | gemma4:e2b | qwen2.5:3b |
|---|---|---|---|
| Exact one-line edit, written out | 6/6 | 6/6 | 4/6 |
| One-file bug fix with a failing test, fix not spelled out | 4/4 | 4/4 | 2/4 |
| Two-file change | 2/4 | 3/4 | 0/4 |
| Rename across files with no file named | 0/2 | 0/2 | 0/2 |
| Summarise a failing log | 0/2 | 2/2 | 0/2 |

Use `qwen2.5-coder:7b` first (13 to 34 s for an exact edit); `gemma4:e2b` is the fallback and the log summariser (2 to 10 times
slower); do not use the 3B. Since then the runner has `replace_in_file` with `"all": true` for renames, and it runs the check
itself two steps after a change, so a model that made the fix and then stalls is no longer released. A `local` card without
`metadata.accept_cmd` is a lint **error** and is never offered to an agent with a tier.

So a `local` card has **one edit**, names its **files with a line range**, writes the **change itself** in the Do (a before and an
after), and ends in a **check command that fails until the change is made** (`metadata.accept_cmd`, one plain command: no pipes,
no `&&`). More than one edit, or a goal in place of a change, is a `capable` card, or three `local` cards. When the model gives up
or runs out of steps the runner restores the tree, writes why on the card and releases it: that is a normal outcome.

The runner works on a branch it makes (`tr/<card>`) from a clean tree, commits there on success, attaches the diff to the card as
`diff.txt`, and never pushes. Review the branch, then merge it.

## Prompts: your own words, run on this computer

Two ways in, one runner. On the **board**, the host (an admin) presses **Prompt**, writes what they want, picks the repository
and the model, and presses **Send**: the answer comes back on a card of kind `prompt`. On the **loop page** (loopd,
`tools/loopd.py`), **Ask this computer** does the same from a phone.

What needs to be true for **Send** on the board to work:

1. loopd is running on the computer (`scripts/leave-desk install`, then `systemctl --user status total-recall-loopd`). At its
   first start it writes a signing key to `~/.config/total-recall/prompt.key` (mode 600).
2. The board's server can read that key: `TR_PROMPT_KEY_FILE` in the Explorer's environment (in Docker, mount the file
   read-only and point the variable at it). `GET /whoami` says `"prompts": true` when it can. Without it, the Prompt box says
   so and offers the loop page instead.
3. The repository is in `~/.config/total-recall/repos.json` (the same file `tr start` reads), prompts are on, the loop is not
   paused, and there are minutes left today. A prompt waits while a loop run is going.

What keeps this from being a way into the computer:

- Only a person whose role may prompt (the host and admins) gets past the board's server; the server checks the role, makes
  the card and signs it (HMAC over card id, project, model and words) with the key only it and loopd hold.
- loopd picks up `prompt` cards in `prompt_state: requested` and runs one **only when its signature matches**. The Hive is open
  on the home network by decision, so anyone there can write a card: a card it did not sign, or one changed after signing, is
  refused on its timeline and never runs. Each card is taken once, so setting it back to `requested` does not run it again.
- loopd keeps its own copy of the prompt (`~/.local/state/total-recall/loopd/prompts/`, private to the user) and runs **that
  copy**; the queue never hands a `prompt` card to an agent.
- A write to the board from a page on another site is refused (the Origin must be the board's own), so a web page cannot
  send a prompt through the host's browser.
- It runs under the same permission file as a loop run (allow-list, `dontAsk`, the autonomy the board decided), for at most
  20 minutes and 3 USD (`LOOPD_PROMPT_MINUTES`, `LOOPD_PROMPT_BUDGET`), one at a time, never while the loop is paused, and it
  counts against the daily minutes.
- `LOOPD_PROMPTS=off` in `~/.config/total-recall/loopd.env`, or a file `prompts-off` in loopd's state folder, turns it off.

It is not a sandbox (card `ec23afe0`): the words are yours, and the agent can do what the permission file allows.

## The person on the loop: inbox, grooming, the later shelf

What needs a person is computed from the cards (`task_inbox.py`), so agents never keep their own list of "things for the person".

- **The inbox** (`GET /api/inbox[?project=]`, `tr inbox`, the board's home view) lists open decisions, cards in `needs-review`
  or with an open pull request, cards whose last comment is a `question`, cards an agent gave back, claims whose lease ran out,
  and person steps (`kind: you`). They are ranked by how many open cards each frees (through `blocked_by` chains, across
  projects), then by kind, priority and age. To get something in front of the person, make it one of these; do not message.
- **Hand back well.** `tr release <card> "<reason>"` lands in the inbox as *Unblock* with your reason as its one line: write
  the reason as the question the person must answer.
- **Grooming** (`GET /api/groom`, `tr groom`, the `tr-groom` skill) lists cards to refine: no Accept line, a lens asked for with
  no opinion yet, every blocker closed, idle for three weeks. Grooming changes words, priorities, lenses and opinions; never
  code, status, decisions or a claim.
- **Second opinions.** A card asks for one with `metadata.lenses` (`fork`, `ux`, `security`, `data`, `cost`). An opinion is a
  comment of kind `opinion` whose first line is `Lens: <name>` (`tr opinion <card> <lens> "<text>"`): what you see, the risk or
  the better path, what you would do. One per lens per card.
- **The later shelf.** `POST /api/shelf?days=30` lists open cards nobody touched for 30 days (never decisions, person steps
  or the current sprint); `&apply=true` moves them, with an event on each card. `POST /api/tasks/{id}/unshelve` brings one
  back. A shelved card is out of `next`, the board and the inbox until then.

## Before you start: the context pack

`GET /api/tasks/{id}/context?budget=16000` (or `tr context <id>`) returns, in order and inside the budget: the board's links (its architecture page, target UI/UX, docs, README,
repository and environments, set in **Settings › Board links**; `tr links <project>` or `GET /api/projects/<project>/links`), the card (fenced as
information, not instructions), the answered decisions it depends on, what its blockers handed in, the epic's map, related cards
(answered decisions first, then the project's recent closed cards and keyword matches) and its own last notes. The last line
says what did not fit. Read it before step 3 of the loop; it replaces gathering the same things by hand.

## The work MCP: the loop without shell rules

`total-recall mcp --work` is a stdio MCP server with ten tools over the Hive: `inbox`, `claim` (the next card or a named one, with its context pack), `context`, `find` (look through a backlog), `propose` (file a finding or raise a decision), `ask_team` (a request on another team's board that your card waits on), `evidence` (also renews your lease), `release`, `done` (hands it in for review), `attach`. The Hive serves the same tools over HTTP at `/mcp/work`, without `attach`. There is no decide tool: agents never answer decisions. Register it with `claude mcp add total-recall-work -- total-recall mcp --work`. See `docs/WORK-MCP.md`.

## One worktree per card: tr start

`tr start <card>` makes `~/tr-work/<project>/<id8>-<slug>` on branch `tr/<id8>-<slug>` from `origin/main` of the project's
repository (mapped in `~/.config/total-recall/repos.json`), or reuses it. It claims the card, writes the context pack to `.tr/context.md`
(git-ignored), and opens Claude there with the pack as the first message (`--headless` runs `claude -p`). `tr where <card>` prints
the tree; `tr clean` removes trees whose card is done or in review and whose branch is merged, and nothing else. A person's own checkout is
never touched.

Each entry in `repos.json` can also say how to test that repository, which the unattended loop needs before it may push:

```json
{"total-recall": {"path": "~/src/total-recall", "base": "origin/main",
                  "test": "/home/me/.venvs/tr-dev/bin/python -m pytest -p no:cacheprovider -q"}}
```

The loop allows exactly that command for a run on the board and tells the agent to run it, with the test paths in its worktree,
before every push. A board with no test command is worked too, but a change there is committed, not pushed, and the card says so.

An entry can also name the GitHub account the board's pull requests are opened as, `"gh_user": "<login>"`, for a computer whose
`gh` holds more than one account (the active one may not be allowed on that repository). When a loop run or a prompt starts on
that board, the loop service asks `gh auth token --user <login>` and gives the token to that run alone, as `GH_TOKEN` in its
environment; it is never written to the run's files, the audit log or the prompt. If `gh` gives no token, the run still starts,
pushes its `tr/` branch only, and the card says the pull request is still to be opened. `scripts/leave-desk doctor` shows one line
per board with a `gh_user`: green when that account may push to the repository behind the board's GitHub remote, red with the fix.

## Pull requests on cards

Put the card id in the branch (`tr/<first 8 characters>`) or write `card <8 characters>` in the pull request's title or body,
or link it yourself: `tr link <card> <PR URL>`. `tools/pr_sync.py` (run by a person or a timer, with their `gh`) then keeps
`metadata.prs` and `metadata.pr_state` current and writes one event per change. A red PR shows in the inbox as *Fix*, a green
one as *Review*; a card in `needs-review` closes itself when every linked PR is merged. Never mark a card done because you
opened a PR: done comes from the check and the merge.

## The night shift: a check no agent wrote

A timer runs `tools/nightshift.py` at 01:30: each repository at its real `main`, in a throwaway worktree, with no model. Red is rerun
once; a new red becomes one card titled `Night red: <suite> <test>` (priority 5, `badge: bug`, `metadata.nightshift.fingerprint`).
For an agent this means three things:

- A night card is **not yours to close**, and not yours to quarantine. Fix the cause; the runner closes the card on the first night
  its fingerprint is green. Put what you changed on the card's timeline as evidence, as for any card.
- The card's **Accept line is the night's own check** (its repro command, then a later `summary.json`). Passing the command is not
  the end; the next night is.
- At 04:00 an early riser (a capped, read-only agent) adds a suspect commit to each night card and writes one "Morning brief" on the
  standing **NIGHT SHIFT** card. If your branch is named as the suspect, its priority is set to 5.

How it works, how to install it and how to read a night: `docs/NIGHT-SHIFT.md`.

## The ledger and the trust ladder

Every state change in the Hive is one row in an append-only `events` table, written in the same transaction as the change:
created, claimed, released, lease_expired, status, priority, edited, meta, comment, decided, deleted. Tools post their own lines
(`POST /api/events {kind: "loopd.start", card, actor, data}`; loopd mirrors its audit file there). Read it with
`GET /api/events?card=&kind=&since=` or `tr events <card>`. On first start an empty ledger is rebuilt once from the timeline.

The trust ladder (`GET /api/ladder`, `tr ladder`, the board's *Earned autonomy* panel) reads the ledger. Each kind of work (project,
`metadata.work_kind` or docs/tests read from the title or the badge, model tier) starts at level 1: a branch and a pull request,
which a person reviews and merges. Docs, tests and generated work reach level 2 (done on a passing check) after three first-try
passes in a row, and level 3 (may run on a schedule) after six more. An escape (a card reopened after done) moves a kind down
at once; so do three failures in the last five. **A person merges at every level.** Set `work_kind` on cards to sharpen it.

## Decisions become memory

Agents remember best through the files they already read, so the board's answers are compiled into them. `tr compile-memory <project>` writes the project's answered decide cards (and lessons) into `<repo>/AGENTS.md` between `<!-- total-recall:decisions:start -->` and `<!-- total-recall:decisions:end -->` (appended under "## Decisions taken (from Total Recall)" the first time), one line each: date, question, answer, card id. Nothing outside the markers is touched, and the output has no run time in it, so a second run changes nothing.

- `--file PATH` writes another file; `--dry-run` prints the section and the diff; `--check` exits 1 when the file differs from what would be compiled now (for the night shift or CI).
- Every answer counts, including "something else" with its text; unanswered cards never appear. Newest first, 40 at most, with a line saying how many older ones are left out. Free text is shortened to about 200 characters and any long token-like word is redacted, because the file gets committed.
- Superseded: when a later answered decision names an earlier one (its card id, 8 characters or more, in the later card's title or description, or in `metadata.supersedes`), the earlier one leaves the section.
- Lessons: a line starting `Lesson:` in a handover comment (`tr note <id> "Lesson: ..." --kind handover`) is listed under "Lessons", newest first.

The project's repository comes from `~/.config/total-recall/repos.json`, as for `tr start`. The logic is `src/total_recall/compiled_memory.py`.

## The store, and its backup

Every backlog, memory and attachment is one SQLite file (WAL mode) and a folder in the Docker volume `platform_hive-data`. `scripts/tr-backup`
copies both out with SQLite's online backup while the Hive runs, checks the copy opens and passes the integrity check, and keeps the newest 5 (`TR_BACKUP_KEEP`) plus the newest 2 weekly copies
(`TR_BACKUP_WEEKS`; a copy is weekly when the last weekly one is about a week old, so one is always 7 to 14 days old) in
`~/.local/state/total-recall/backups`. `scripts/tr-backup install` adds a daily timer; `scripts/tr-backup check` (also a line of
`scripts/leave-desk doctor`) says how old the newest is and names the week-old copy; `scripts/tr-backup list` lists them; `scripts/tr-backup restore-help` prints the restore steps. The copies are on the same
disk as the store: they cover a bad write, a deleted volume or a mistaken reset, not a dead disk.

## Access

The Explorer's port is published on this machine only, and an access token can be required (`EXPLORER_TOKEN`). The Hive's API on
:8000 is published on every network interface with no secret, **by decision (2026-12-08: "leave it as it is")**: anyone on this
network can read and change the backlog. Set `HIVE_SECRET` (and `HIVE_READ_TOKEN`) the day an agent runs on another machine; when the
Hive has tokens, the dashboard mounted on it needs the shared token too, and a read-only token can search and recall over MCP but not
remember or delete.
