# Many teams on one server

One Total Recall server can hold several teams. Each team has its own boards and sees only those. When one team needs work
from another, it asks for it. One page shows every board you can see side by side, with who waits on whom.

This page is for the admin who sets the teams up and for the people who work across them. For a single squad, start with
[TEAMS.md](TEAMS.md).

## What a team is

A team is a name, the boards it works and the people on it. Joining a team gives a person its boards. Leaving it takes them
away, unless another team of theirs gives the same board. A person's role (viewer, guest, maintainer, admin) stays one role
everywhere they go ([SECURITY-MODEL.md](SECURITY-MODEL.md)).

| Who | May |
|---|---|
| An admin | make, rename and delete teams, choose their boards and leads |
| A team's lead | add and remove the team's members |
| Everyone | see the teams they are on, and teams that share a board with them |

Make a team on the board (**Settings › Teams**), with the command line or with the API. People must be on **Settings › People**
first, and boards must exist. On **Settings › Teams** everyone sees their teams and who is on them. A lead adds people by their
login and removes them, an admin makes and changes teams, and a board's creator opens or closes the board to requests from other
teams.

```bash
tr-board teams create "Payments" --boards payments-api,payments-ledger --members raj@x.com,lee@x.com --leads raj@x.com
tr-board teams add payments sam@x.com        # a lead adds someone
tr-board teams                               # the teams you see
```

```http
POST /api/teams    {"title": "Payments", "boards": ["payments-api"], "members": ["raj@x.com"], "leads": ["raj@x.com"]}
PATCH /api/teams/payments    {"add_members": ["sam@x.com"]}
```

## Asking another team for work

A card on your board needs something only another team can do: a field on their API, a fix in their service. You ask them.
This files a **request** on their board, and your card waits on it.

- **On the board**, open your card and choose **Order of work › Ask another team…**. Pick their board, say what you need, and
  write the Accept line both teams will check.
- **An agent** uses the work MCP's `ask_team` tool. Without a board, it lists the boards it may ask.
- **From a terminal**, `tr-board ask <card> payments-api Expose refund status --accept "GET /refunds/{id} returns its status"`.
- **Over HTTP**, `POST /api/tasks/{id}/ask {board, title, description}`. The description must hold an `**Accept.**` line.

The request belongs to the other team. A person on that team triages it in their inbox:

- **Accept.** It becomes ordinary work on their board, and their agents may take it. Your card is told who accepted it.
- **Decline, with a reason.** The request closes. The reason comes back to your card as a question, so your team decides what
  to do next.

When they finish it, your card is told, and the hand-in note they wrote is in your card's context. The next agent on your card
starts from what they did.

### What each side sees

| | The team that asked | The team that was asked |
|---|---|---|
| The request | read it and comment on it, from the card that waits on it | on their board, to accept or decline |
| Work it, change it, claim it | no | yes, once a person accepts it |
| Their other cards | no | no change |
| Your card | yours | not visible |

### What is refused

- **Waiting on a card you cannot open.** `blocked_by` takes only cards you can read. To wait on another team's work, ask them.
  The refusal says so.
- **Working a request nobody accepted.** No agent picks it up. It cannot be claimed, moved to in progress, handed in or closed,
  and its state changes only through accept or decline. A person on the team decides that it is their work.
- **A request with no Accept line,** to your own board, to an archived board, or from a viewer.
- **A board that closed requests.** Its creator or an admin sets **requests: closed** (`PATCH /boards/<name>` on the board). It
  then leaves the list of boards to ask, and requests to it are refused with a sentence that says to ask its team in person.

A card that waits on a board you cannot open shows that it waits, on which board and with what status, but never the other
card's title.

## The portfolio

`/portfolio` on the board (and `tr-board portfolio`, `GET /api/portfolio`) shows every team and board you see. For each one it
gives the open cards, the cards being worked and to review, the decisions waiting and the age of the oldest, the requests to
triage, the cards waiting on another team, and what closed this week. Below that, **Who waits on whom** lists each pair of
boards with open requests between them.

It shows each person only the boards they see. An admin sees all of them, and a viewer on one team sees that team's boards.

Under **Requests between teams** it lists each request either side can read: those asked of your boards and those your boards
asked. Each shows where it stands (waiting to be accepted, accepted, declined with the reason, or delivered), how long ago it was
asked and by whom. The asking team never learns the receiving team's other cards; the receiving team never learns the asking
card's id.

## Each team's own tools

A team connects its own chat bot, CI job or dashboard to its own boards: **Settings › Webhooks**, for the board's creator, an
admin, or the team's lead. Every change on that board, and only that board, is posted to the team's address, signed with that
hook's own secret. See [Webhooks](WEBHOOKS.md#a-boards-own-webhooks).

## Try it

```bash
scripts/team-rehearsal
```

It starts a Hive in server mode and the board, each as its own process, on a scratch database. Then it runs two teams through
the whole flow over HTTP with each person's own token: making the teams, a refused blocker, a request, triage on the board, the
delivery, a decline, each team's own webhook (delivered by the Hive itself to a real receiver, and checked for its signature and
that it names no other board's card) and the portfolio. It prints one line per check and runs in CI
(`tests/test_team_rehearsal.py`).

## Not built yet

- **A different role per board** (an editor on your own board and a reader on another team's). One role per person is a
  recorded security decision. Changing it is a decision for the owner, not a default.
- **Slack, Teams or Discord per team** in their own message format ([NOTIFY.md](NOTIFY.md) is still one set for the server). A
  team can point a board webhook at its own small relay today.
- **Adding someone to a team from a list.** A lead adds people by login; only an admin sees the whole People page.
