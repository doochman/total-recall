# Leave the desk

Run the delivery loop from a phone: read the board, answer decisions, start and stop the loop, be told when something needs you or the
computer goes quiet. Written 2026-12-08 for a trip from Friday 2026-12-11. The plan card on the board is `5274353a`. Decided so far: **Tailscale** is the road in; the loop may push **branches and pull requests, never merge**; messages by **ntfy** plus Discord (research and the choices: `docs/LEAVE-THE-DESK-OPTIONS.md`, which also covers hosting websites from this computer).

## The shape

```
 phone ──(Tailscale, private)──► this computer
   │                                 ├─ board       127.0.0.1:7331   (decide, read, attach)
   │                                 ├─ loop page   127.0.0.1:7340   (loopd: start / pause / stop / away)
   │                                 ├─ vision      127.0.0.1:5210
   │                                 └─ Hive        :8000            (open on the home network by decision; never forwarded)
   └──(Claude app)──► Anthropic ◄──(outbound only)── claude remote-control on this computer
```

Nothing listens on the internet. The router is not touched. Two independent ways in, so one failing does not strand you:

| Way | What it gives you | Needs |
|---|---|---|
| **Tailscale** to the board, loop page and vision (decision card `fd37efd9`; this document assumes the recommended option) | Everything with a screen: the board, the loop page, screenshots | The home internet line is up and the computer is awake |
| **Claude remote control** (`total-recall-remote` service) | Talk to a Claude session on this computer: "why did the last run fail?", "start an hour on tower-products". Prompts it cannot allow by itself come to your phone to approve | A Claude subscription login on the computer; outbound internet |

`tailscale ssh` is a third, for repair: a terminal on the computer from the phone (Termius, Blink, or the Tailscale app's own).

## What the loop may do by itself

Decided on the board (card `324f1861`; strictest until answered). The service writes a permission file per run from the answer and starts
`claude -p` with a fixed recipe: you choose the project, the model and the minutes, never the words. Every run has a time limit, a spend
limit, and a stop that gives back the card it held. **A permission list is a guardrail, not a wall**: with `python3` and `make` allowed, a
determined model can still do what you can. The wall is card `ec23afe0` (run it in a sandbox). Until that is done, keep the autonomy at
"local only" or "branches and pull requests" and keep credentials out of reach (the deny list already blocks the obvious ones).

## Before you leave

The by-hand steps are now cards in **Waiting on you** on the board, in order, each with exact steps and a test: **YOU 1** linger and the BIOS, **YOU 2** Tailscale and the phone on mobile data, **YOU 3** Discord, ntfy and the heartbeat, **YOU 4** Claude remote control, **YOU 5** the rehearsal on mobile data. These five are for Friday (about 90 minutes in all). **YOU 6 to 8** build the public front door (domain, provider, the Tailscale policy, the server) and can wait until after you travel. **YOU 9 to 12** are the disk, the control tools on the network, the off-site backups and the power. Run `scripts/leave-desk doctor` between steps: it shows what is still red.

The router: change nothing. Public wifi is safe to use: nothing here is reachable except through your Tailscale login.

## While you are away

- The loop page shows state, minutes left, what the agent is doing, and **Waiting on you**. The count is decisions only; it opens the board.
- **Away mode** runs one window after another (default 45 minutes, a project at a time, only if it has a workable card), up to the daily limit (default 360 minutes) and the hours you set. Three windows in a row that close nothing pause it and (once messages are configured) tell you. Resume from the loop page.
- **The Claude allowance is yours first.** The loop uses this computer's Claude subscription, so an unattended sprint could use up your own week (it did on 2026-12-15). Every run's stream carries the plan's usage (`rate_limit_event`: the share of the five-hour and weekly windows used, and when each resets); loopd reads it as the run goes. A run stops, and gives back its card with the reason "the Claude allowance reached its limit", when the plan refuses it or when the week reaches the reserve kept for you: `LOOPD_RESERVE` percent (default 40, so runs stop at 60% of the week; 0 turns the reserve off). Then no run, prompt or away window starts until the reset time the stream reported. The loop page and `/api/status` (`allowance`) show the week's use and, while it waits, until when and why; each stop is in the run's `meta.json` and the audit. loopd only learns the usage from its own runs (the CLI has no usage command), so the first run after you have used the allowance yourself stops at its first event.
- **The loop from the board.** Admins drive the same loop from the board: press your name, then **Loop**. It shows what runs now and today's minutes, and has **One run now**, **Pause everything**, and **Keep working** (one window after another; for 4, 8 or 24 hours, or **until I stop it**, always within the daily minutes). The board's server reaches loopd at `TR_LOOPD_URL` with its token `TR_LOOPD_TOKEN`; in Docker, loopd answers the container on the docker0 address too (`LOOPD_BIND_EXTRA=172.17.0.1` in `~/.config/total-recall/loopd.env`). Put the token in the platform's `.env` as `TR_LOOPD_TOKEN` (it is in `~/.local/state/total-recall/loopd/token`).
- **Ask this computer** (loop page): your own words, run by a Claude here under the loop's limits; the answer shows on the page and as a card. The board's **Prompt** button sends them in one step (when loopd has made its key and the board can read it). How it is kept safe: `docs/HARNESS.md`, "Prompts".
- The board on a phone: **For you** (every decision that waits, answered with one button), **Now** (in progress, your prompts, next up), **Backlog**, **Prompt**; everything else is under the menu.
- Everything the phone asked for is in `~/.local/state/total-recall/loopd/audit.jsonl`; each run's full output is in its folder under `runs/`.
- The agent's work arrives as branches `tr/<card>`, with the diff attached to the card, and as pull requests only if the autonomy decision allows pushing.

## When something breaks

| You see | Probably | From the phone |
|---|---|---|
| The loop page will not open | The computer or its internet is down, or Tailscale on the phone is off | Check the heartbeat alert; open the Tailscale app: is the computer "connected"? If it is, `tailscale ssh` in and `systemctl --user restart total-recall-loopd` |
| Page opens, board does not | The board container stopped | `tailscale ssh`, then `docker start <board container>` (`total-recall-board-1` from deploy/gcp) |
| A run fails at once with "not logged in" | The Claude login ran out (the doctor shows when) | `tailscale ssh`, then `claude auth login` (it prints a link to open on the phone) |
| The loop does nothing | No card is workable for that model, or all remaining cards need a decision | The board: answer the waiting decisions; the loop page's "Waiting on you" count says how many |
| "Waiting for the Claude allowance" | A run hit the plan's limit or the reserve kept for you | Nothing: it starts again after the reset it shows. To give the loop more of your week, lower `LOOPD_RESERVE` in `loopd.env` and restart loopd |
| It keeps stopping | The circuit breaker: three runs closed nothing | Read the last run's log; resume only after you know why |
| Power cut | Docker comes back; user services come back only with linger and a login-less boot | The heartbeat alarm tells you; nothing to do until you are home if the BIOS option is set, because it returns by itself |

## What this does not do

- It does not make the computer safe to expose: nothing is exposed. That is the point of choosing a private network over a port-forward.
- It does not wake a computer that is off, or fix a home line that is down. If you want that, a second always-on device (a small relay on Google Cloud, card `ab93f4b2`) is the next step.
- It does not let the loop act on shared cloud environments. Those cards stay with a person.
- The permission rules are not a sandbox (card `ec23afe0`).

## Reference

`tools/loopd.py` (service, tests in `tests/test_loopd.py`), `tools/loopd_page.html` (the phone page), `scripts/leave-desk` (doctor, install),
`~/.config/systemd/user/total-recall-{loopd,remote}.service`, state in `~/.local/state/total-recall/loopd/` (token, runs, audit, away).
