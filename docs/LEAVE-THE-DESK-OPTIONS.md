# Leave the desk: the research round (2026-12-08)

The owner's answers to the first round: **Tailscale** for the road in; the loop may push **branches and pull requests, never merge**; messages
**ntfy**, "research Discord and more". New requirement: **host websites from this computer too**, so a Google-hosted proxy "might make sense".
This note is the research for those two follow-ups. Facts marked (checked) were read from the vendor's own documentation or measured on this
computer on 2026-12-08; (reported) come from blogs and should be checked before you pay for anything.

## 1. Two different jobs, so two different roads

| | Control: the board, the loop page, `tailscale ssh` | Publishing: websites other people open |
|---|---|---|
| Who uses it | The owner, from a phone | The public, or invited people |
| What it must be | Private, authenticated, small | Public, fast, always up, safe to be wrong about |
| Road | **Tailscale** (decided) | An edge, below |
| What happens if it is attacked | The agent loop's shell is at stake | A website is defaced; must never reach the loop |

Keep them apart: **nothing that publishes may share a road, a port or a user with the control plane.** The loop starts agents with a shell;
a public website with a bug must not be one hop from it.

## 2. Publishing websites from this computer: the options

Whatever you pick, home upload speed, your provider's terms for running servers at home (check them; not looked up), and this computer being
on 24/7 apply to all of them. An edge in front can cache static content so the home line is touched less.

| Option | How it works | Domain | Cost | Good | Watch |
|---|---|---|---|---|---|
| **A. Cloudflare Tunnel** (+ Access for private pages) | A small agent here dials out to Cloudflare; Cloudflare serves your hostnames | You need a domain on Cloudflare DNS (about 10 pounds a year) | Tunnel free; Access free under 50 people (reported) | Quickest: an afternoon, no server to run, hides the home address, free TLS and DDoS shield | Cloudflare terminates TLS and can see traffic; its terms restrict serving video through the CDN (reported, contested); non-HTTP is a paid feature (reported); an account you do not control |
| **B. Tailscale Funnel** | `tailscale funnel` publishes a local port on a `*.ts.net` name | None: only `<name>.<tailnet>.ts.net`, no custom domain (checked) | Free | Zero setup for a demo or a webhook | Ports 443, 8443, 10000 only; non-configurable, unpublished bandwidth limits; beta (checked). Not a real site |
| **C. An edge VM you own: Google Cloud (your idea), or any VPS**, running Caddy | The VM has the fixed public address and holds the certificates. It **joins your tailnet** and proxies each hostname to a port here. Nothing is opened at home; no dynamic-DNS | Any domain, any registrar | Google's free e2-micro is **US regions only** (us-west1, us-central1, us-east1) (checked); in Europe it is billed, and a static address is about 3.65 dollars a month (reported). A European VPS (Hetzner and similar) is typically a few euros a month (not looked up) | You hold the certificates and the logs; any protocol (TCP, mail, game servers); can also host the notification server and the heartbeat watcher; home address never published; reuses the road you chose | You run and patch a server; a US free-tier VM adds about 100 ms between a European visitor and the site, so pay for a European region; one more bill |
| **D. Pangolin on that VM** | C, packaged: an open-source tunnelled reverse proxy (Pangolin hub on the VM, a `newt` client here, Traefik for TLS) with a dashboard, per-site login and roles | Any domain | VM cost only | C without hand-writing Caddy and a WireGuard config; identity-aware access built in; active project (releases 1.25 to 1.27 in November 2026) (reported) | Younger than Caddy; AGPL with a commercial licence; was beta in 2025 (reported). More moving parts to trust on a public edge |
| **E. Do not publish yet** | Everything stays private on the tailnet; share by inviting people to the tailnet | None | Free | The smallest attack surface there is | Not a website anyone can just open |

### Recommendation

**Do C on a European VM, and keep Cloudflare Tunnel (A) as the one-afternoon stopgap.** Reasons:

- You said Google; the free VM is a trap for Europe (US only), so pick a Google **europe** region and accept a few pounds a month, or a European VPS at the same design for less. The design is the same either way.
- Because the VM **joins the tailnet**, there is no second VPN to build: Caddy proxies to `http://<this computer's tailnet name>:<port>`. The home line stays closed.
- It is the same machine that becomes the **rendezvous for hive-mind** features, the **heartbeat watcher** (the thing outside this computer that notices silence), and a **self-hosted ntfy**. One small server, four jobs.
- Try D (Pangolin) on it later if hand-written Caddy rules become a chore; it is a drop-in on the same VM.

**The safety rules for publishing, whichever you choose:**
1. Public sites run in their own containers under their own user, not as the user that runs the loop; no mount of the home folder.
2. The edge forwards only named hostnames to named ports. The board (7331), the loop page (7340), the Hive (8000) and the vision site are never in that list.
3. The agent loop is not allowed to edit the edge's configuration or the public sites' containers.
4. Public sites get logs and an alert on error rate, and a one-command "take it all down".

### Next steps for the edge (owned by cards on the board)

1. You: pick the domain and the provider (decision card on the board).
2. Build: a VM with Caddy that joins the tailnet (a tagged, expiring key; ACL: the VM may reach only the published ports).
3. Build: the first site as a rehearsal (a static page), then your first real one.
4. Build: the heartbeat watcher and the ntfy server on the same VM.

## 3. Getting the phone's attention: the options

What must reach you: **a decision is waiting**; **the loop stopped** (finished, time limit, breaker, failed); **this computer went quiet**. The third
can only be noticed by something that is not this computer. Every message is written to be generic: no card titles, repositories or names.

| Channel | One-way | Two-way (reply "stop") | Cost | Sees the message | Notes |
|---|---|---|---|---|---|
| **Discord webhook** | Yes: paste a URL | With a bot: slash commands such as `/stop`. A bot connects out (a gateway websocket) so it needs no open port; an "interactions endpoint" instead needs a public HTTPS address, which the edge VM would provide | Free | Discord | Lovely formatting, threads, history you can scroll; the webhook URL is a secret (treat it like a password). Rate limits are generous for this use (about 5 requests per 2 seconds is what a guide quotes; Discord says to read the headers) (reported). The Python default user agent is refused: loopd sets its own |
| **ntfy** | Yes: one HTTP POST | Via action buttons that call a URL | Free on ntfy.sh; or self-host on the edge VM | ntfy.sh unless self-hosted | A topic is public by name, so the name is the secret (long and random). **Priority "high"** is what gets past silent mode on a phone |
| **Telegram bot** | Yes | **Yes, simplest**: the bot long-polls Telegram, so it works behind any router; inline buttons "Stop" and "Pause" | Free | Telegram | The best two-way channel with no server of your own |
| **Pushover** | Yes | No | About 5 dollars once per platform | Pushover | The most reliable for "wake me up": an emergency priority repeats until acknowledged. Worth it for the one message that matters |
| **Email** | Yes | Reply parsing is a project | Free | Your mail provider | Universal, slow, easy to ignore |
| **SMS** (a provider such as Twilio) | Yes | Replies need a webhook | Pennies per message | The carrier and the provider | The only one that works with no data on the phone |
| **Slack / Matrix** | Yes | Bots, like Discord | Free | The workspace / your server | Worth it only if you already live there |
| **The Claude app itself** | | A Remote Control session (the `desk` session) is a chat you can start from the phone | Included | Anthropic | Not a notifier; it is how you ask "what happened?" |

### Recommendation

- **Discord for the stream** (decisions waiting, run finished): one channel, one webhook, already built in loopd (`LOOPD_DISCORD_WEBHOOK`).
- **ntfy at priority "high" for the three that matter** (breaker, failed, time limit), already built (`LOOPD_NOTIFY_URL`). Both fire together; urgent ones are marked.
- **A heartbeat service for "the computer went quiet"** (healthchecks.io style, or your own on the edge VM): loopd pings it every minute (`LOOPD_HEARTBEAT_URL`); it alerts you through Discord, ntfy or email when pings stop. This is the only part that cannot be done from this computer.
- **Two-way later**: a Telegram bot, or a Discord bot once the edge exists, with `/status /pause /stop`. The loop page already does the same through a browser; a bot just puts the buttons in the chat you already have open.

### Next steps (about 10 minutes, all yours; none needs a password in chat)

1. Discord: make a private server, a channel `#loop`, then Channel settings, Integrations, Webhooks, New Webhook, Copy URL. Put it in `~/.config/total-recall/loopd.env` as `LOOPD_DISCORD_WEBHOOK=...` (never paste it into chat or a repo).
2. ntfy: install the app, subscribe to a topic named by 30 random characters (for example the output of `openssl rand -hex 15` prefixed with `tr-`), then `LOOPD_NOTIFY_URL=https://ntfy.sh/<topic>`. On the phone, give the topic "high" priority permission to bypass Do Not Disturb.
3. Heartbeat: create a check with a 3-minute period and a 5-minute grace, connect Discord and email to it, put its ping URL in `LOOPD_HEARTBEAT_URL`.
4. `systemctl --user restart total-recall-loopd`; `scripts/leave-desk doctor` should show messages and heartbeat green; press "Run now" for a 5-minute loop and watch Discord.
5. Register all three values in the Dev Vault (skill `dev-credentials`), by reference to the env file.

## 4. What was built in this round

- loopd sends to Discord and ntfy together, one message per kind per ten minutes, urgent kinds marked, plus "N decisions waiting" when the count rises and "loop finished: x closed, y given back" (tested against stub servers).
- The autonomy you chose (b) is enforced by the permission file: a push is allowed only to a `tr/` branch, and `main`, `master`, `--force`, `--delete` and any refspec are refused. Checked against real `claude` with `--dry-run`: the `tr/` push ran; `main`, `--force` and `HEAD:main` were refused.
- The doctor checks GitHub sign-in and reads which channels are configured.
