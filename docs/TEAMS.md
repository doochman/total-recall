# Running Total Recall for a team

One page for the person who hosts a squad's board: from nothing to a squad working it, in the order to do it, each step linking
to its own page. A squad is 2 to 30 people, each working the backlog from their own machine with their own agent.

## 1. Put it on a server (about 20 minutes)

The board must answer while your laptop is shut. One free-tier VM behind Tailscale costs about $4 a month:
[HOSTING.md](HOSTING.md). It runs in **server mode**: a caller with no identity is nobody, the Hive refuses to start without a
token, and personal links expire after 90 days (`TR_LINK_DAYS`).

Sign-in is your tailnet by default. If people should sign in with the company's accounts instead (Google, Microsoft, Okta),
put oauth2-proxy, Cloudflare Access or Google IAP in front: [HOSTING.md, Company sign-in](HOSTING.md#company-sign-in-instead-of-tailscale).

## 2. Make sure you cannot lose it

| What | How | Page |
|---|---|---|
| Nightly backups and a daily disk snapshot | done by the deploy | [HOSTING.md](HOSTING.md) |
| A copy off the VM, in a bucket the VM can only add to | `deploy/gcp/deploy.sh bucket` | [HOSTING.md, Backups off the VM](HOSTING.md#backups-off-the-vm) |
| Proof a backup restores, each month | the restore drill, by cron | [HOSTING.md](HOSTING.md) |
| A copy anyone can read, in plain files | `tr export <board> --markdown`, or Settings › Links › Take it with you | [README](../README.md) |

## 3. Check it

```bash
total-recall server-check
```

Green or red for every piece: the token, server mode, an admin, links that expire, the disk, what a stranger sees, last night's
backup and its copy. Run it after every change, and once a week.

## 4. Invite the squad

On the board, **Settings › People**: add each person with a role (viewer, guest, maintainer, admin) and the boards they see, and send
the invitation it writes. Each of them runs one line and is working in minutes, on their own clones, with their own Claude Code:
[JOINING.md](JOINING.md). Their agent's work is signed with their name; their token reaches only their boards and cannot answer
a decision.

## 5. Meet people where they are

| Who | Where | Page |
|---|---|---|
| The squad | a Slack, Teams or Discord channel: each new decision, a morning brief, the server down or its disk filling | [NOTIFY.md](NOTIFY.md) |
| A phone | the board installs as an app; ntfy for push | [NOTIFY.md](NOTIFY.md) |
| A stakeholder who lives in Trello | decisions as Trello cards, answered with a tick, as themselves | [TRELLO.md](TRELLO.md) |
| Your own tools (CI, bots, dashboards) | every change as a signed webhook | [WEBHOOKS.md](WEBHOOKS.md) |

## 6. Know whether it is working

The board's **Pilot report** (and `tr pilot`) gives six numbers for the last two weeks: how long decisions wait, cards closed a
day, first-try passes, cards given back, minutes people spend in the inbox, and the time from an invitation to a first claim.
Each has a target. If decisions wait more than four hours, the squad is waiting on you.

## 7. More than one team

Several teams can share the server. Each sees its own boards, asks the others for work through requests that a person
accepts or declines, and the portfolio shows who waits on whom: [MANY-TEAMS.md](MANY-TEAMS.md).

## The limits

Measured on a VM's share of CPU: 50 agents at a working pace answer in under 100 ms at p95, and the one writer takes about
200 writes a second ([ARCHITECTURE.md, Data and scale](ARCHITECTURE.md#data-and-scale)). Past several squads on one board,
company-wide sign-in with audits, or a database above 5 GB, it is time for Postgres and a second instance: the architecture
says when.
