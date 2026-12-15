# Notifications

`total-recall notify` tells your squad what needs a person, where the squad already is: Slack, Microsoft Teams, Discord or ntfy
(a phone app). It sends four things:

| What | When | What it says |
|---|---|---|
| **A new decision** | once, when it reaches the inbox | the question, the recommended option, how many cards an answer frees, a link to the card |
| **The morning brief** | once a day at `TR_NOTIFY_BRIEF_AT` (local time) | what waits on a person, the top three, and two numbers from the pilot report |
| **Down and back** | after two failed looks in a row, and when it answers again | which address stopped answering |
| **Disk filling up** | when free space in a `TR_NOTIFY_DISK` folder falls under `TR_NOTIFY_DISK_MIN` (default 10%, or e.g. `2GB`), and when there is room again | the folder and how much is free, before writes start to fail |

## Set it up

1. Make an incoming webhook in your chat:
   - **Slack:** *Incoming Webhooks*.
   - **Teams:** a *Workflows* webhook that posts a card.
   - **Discord:** *Server Settings › Integrations › Webhooks*.
   - **ntfy:** a topic URL.
2. Put the URLs in the environment. All of them are optional, and each one set gets every message:

   ```bash
   export TR_NOTIFY_SLACK=https://hooks.slack.com/services/...
   export TR_NOTIFY_BRIEF_AT=07:00
   total-recall notify --test      # one test message to every channel
   total-recall notify             # the loop: a look a minute
   ```
3. On a squad server, run it next to the board: set `NOTIFY_SLACK` (and the others) in `/opt/total-recall/.env`, then
   `docker compose --profile notify up -d`. It reads the Hive with the operator token, and remembers what it sent in the data
   volume, so a restart sends nothing twice. There it watches the data volume's free space (`/data`) by itself.

## Watching the server from outside

A server cannot say that it is down, so run a second notifier on your desk that only watches:

```bash
TR_NOTIFY_WATCH=https://total-recall.<tailnet>.ts.net/health TR_NOTIFY_NTFY=https://ntfy.sh/<your topic> total-recall notify
```

## Privacy

Messages carry card titles and links, which is right for a squad's own channel. `TR_NOTIFY_DETAIL=counts` sends numbers only and
never a card's title: use it for a channel that people outside the squad can read. The board link only opens for someone who is on
the board.
