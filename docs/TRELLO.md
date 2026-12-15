# Answer decisions from Trello

Some people who decide never open a developer tool. They live in Trello, on their phone. `total-recall trello` puts a board's
decisions in a Trello list and sends their answers back to the board as theirs. The board stays the record: Trello is a window
onto the decisions, not a second backlog.

## What happens

1. An agent raises a decision on the board (a card with options and a recommendation).
2. Within a minute the bridge makes a card in the Trello list **Decide**: the question, a checklist **Options** with the
   recommended option starred, how many cards an answer frees, and a link back to the board.
3. Someone ticks an option in Trello, or comments `something else: ` and what instead.
4. The bridge finds out who they are on the board, and applies their role there, as the board would:

   | Their role on the board | What their tick does |
   |---|---|
   | maintainer or admin, on this board | **Decides**, signed "Name (Trello)". The blocked cards are freed and agents take them. |
   | guest | Kept as a **suggestion** on the card's timeline. The tick is undone, and Trello says so. |
   | viewer, another board's maintainer, or a Trello member not on the list | **Refused**: the tick is undone, Trello says why, and the ledger records `trello.refused`. |

5. When the decision is answered, in Trello or on the board, the Trello card moves to **Done** with what was decided and by whom.

Other comments from people who may comment are copied to the card. If someone answered on the board first, the board's answer
stands and a later tick in Trello is told so.

## Set it up

1. Make a Trello board for the squad's decisions (the bridge makes the lists **Decide** and **Done** if they are missing). Its
   id is in the board's URL, or in `https://trello.com/b/<short-id>.json`.
2. Get a key and a token for a Trello account that is a member of that board: <https://trello.com/power-ups/admin>, make a
   Power-Up, then generate an API key and, from the same page, a token. Use an account made for the bridge, not a person's.
3. Add everyone who will answer from Trello to the board's **People** page with the role they should have, then map them:

   ```bash
   TRELLO_KEY=...  TRELLO_TOKEN=...                         # keep these in the .env, never in a repository
   TR_TRELLO_BOARDS="web=5f1c0a..."                         # Total Recall project = Trello board id; more with commas
   TR_TRELLO_MEMBERS="maya_k=maya@example.com,sam=sam"      # Trello username = board login
   total-recall trello --check                              # the key, the token, each board and each member: ok or BAD
   total-recall trello --once                               # one look
   total-recall trello                                      # the loop: a look a minute (TR_TRELLO_EVERY)
   ```

   It reads and answers the Hive with `HIVE` and `HIVE_TOKEN`, which must be the operator token, because it answers as other
   people. On the Google Cloud server, fill the `TRELLO_*` lines in `.env` and run `docker compose --profile trello up -d`.

## What leaves the board

Nothing, until `TR_TRELLO_BOARDS` names a project. Then only that project's decisions go to Trello: their title, description
and options. Working cards, evidence, comments and memories never do. The key and token travel in the `Authorization` header,
never in a URL. What the bridge has already sent is remembered in `TR_TRELLO_STATE` (default
`~/.local/state/total-recall/trello.json`; on the server `/data/trello.json`), so a restart sends nothing twice.

## When Trello is down

The window goes stale and nothing else does: the board and the agents carry on. The bridge reads each Trello card's actions from
where it stopped, so ticks made meanwhile are answered when Trello is back.
