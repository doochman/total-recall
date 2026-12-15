# Hosting Total Recall on a server

Total Recall runs on your own machine by default. Moving the **backlog and the board** to a small server keeps the board up
when your desk is off, lets your team reach it without your computer, and keeps the record apart from the machine that does
the heavy work. The agents stay where your code is: on your desk, or on each teammate's machine.

```
  you, your team ──(tailnet)──►  server: board :443 · Hive API :8443 (one SQLite file, daily snapshots)
                                     ▲
  agents on any desk ──(tailnet, token)──┘   Claude Code (work MCP), tr, loopd, the night shift
```

## What changes on a server

**Server mode** (`TR_SERVER_MODE=1`) changes three things that are safe on a desk and not on a server:

| On your desk | In server mode |
|---|---|
| A caller with no identity is the host, and the host is admin | A caller with no identity is nobody: no role, sees nothing |
| With no one added, every caller is an admin | Only a personal link, or a login your tailnet names, is anyone |
| The `Tailscale-User-*` headers are trusted | Trusted only with `TR_TRUST_TAILSCALE=1`, set when `tailscale serve` is the only way in |
| The Hive can run without a token | The Hive refuses to start without `HIVE_SECRET` |

`/health` answers everyone, because a container's health check carries no identity. It says only that the board is up.

**The slim image.** `docker build --build-arg EXTRAS=hive` builds the backlog and the board without the memory library's
neural extra: about 380 MB instead of about 9.8 GB, and about 120 MB of RAM in use. Each release also publishes it, for amd64 and
arm64, as `ghcr.io/doochman/total-recall:<version>` and `:latest` (`.github/workflows/image.yml`); `deploy.sh push` with
`TR_IMAGE=ghcr.io/doochman/total-recall:latest` pulls it on the server instead of building on your desk.

## Google Cloud: one free-tier VM behind Tailscale

About $4 a month: one `e2-micro` (free in us-west1, us-central1 and us-east1), its 30 GB standard disk (free), its IPv4
address (about $3.65), and daily snapshots kept for 14 days. No port is open to the internet: the cloud firewall admits SSH
only from Google's IAP range, and the board and the API are served on your tailnet by `tailscale serve`.

You need: the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install) signed in (`gcloud auth login`), a project with
billing on, Docker on your desk, and a [Tailscale](https://tailscale.com) account. Then, from the repository:

```bash
export PROJECT=my-project-id
deploy/gcp/deploy.sh create          # network, firewall rule (SSH from IAP only), the VM, the daily snapshot schedule
deploy/gcp/deploy.sh push            # the slim image, the deploy files and a fresh backup of your local board
gcloud compute ssh total-recall --zone us-central1-a --tunnel-through-iap -- sudo tailscale up --ssh --hostname=total-recall
                                     # open the link it prints, and approve the machine on your tailnet
BOARD_OWNERS=you@example.com deploy/gcp/deploy.sh start    # .env with a new HIVE_SECRET, the restore, tailscale serve
```

**Teammates reach it** when you share the machine with them from the Tailscale admin console (they need no account on your
tailnet), or tag it `tag:tr-server` and add the rule in [`edge/tailscale/policy.json`](../edge/tailscale/policy.json), which lets
your members and shared users reach ports 443 and 8443 only. Then each of them joins with their own link ([JOINING.md](JOINING.md)).

**Check it** at any time, on the server or from your desk over the tailnet. It changes nothing and says what to fix:

```bash
HIVE=https://total-recall.<tailnet>.ts.net:8443 HIVE_TOKEN=<HIVE_SECRET> TR_BOARD_URL=https://total-recall.<tailnet>.ts.net \
  total-recall server-check
```

It checks that the Hive refuses a caller without a token, server mode, that someone is an admin, that every personal link
expires and none is about to stop, the disk's free space, that the board shows nothing to a stranger, and, on the server with
`TR_BACKUP_DIR=/opt/total-recall/backups`, that last night's backup exists and was copied off the machine.

`push` takes a backup with `scripts/tr-backup` unless you name a backup folder. `start` prints the board's address,
`https://total-recall.<your-tailnet>.ts.net`. `deploy.sh status` shows the stack, and `deploy.sh destroy` removes the VM
(its snapshots are kept).

## Pointing your agents at it

Every agent tool reads two settings: `HIVE` (the API's address, port 8443 on the server; on a desk the Hive is :8000 and 8443 is
the board) and `HIVE_TOKEN`.

**A teammate's own agent** uses their own token. They open their personal link, then **Settings › You › Connect your agent**,
and run the install-and-join line it shows ([JOINING.md](JOINING.md)). By hand, the Claude Code part alone is:

```bash
claude mcp add -s user total-recall-work -e HIVE=https://total-recall.<your-tailnet>.ts.net:8443 -e HIVE_TOKEN=<their token> -e TR_AGENT=claude -- total-recall mcp --work
```

`-s user` makes it available in every folder, including the worktrees `tr start` makes. Never register it with `-s project`:
that writes the token into the repository's `.mcp.json`. With their token, the agent acts as them: their role decides what it
may do, it sees only their boards, its claims and comments are signed `claude (<their name>)`, and a card another agent holds
on a live lease is refused. Removing the person, or giving them a new link, stops it.

**The operator's tools on your desk** (`loopd`, `pr_sync`, the night shift, `dispatch`) use the server's `HIVE_SECRET` from
`/opt/total-recall/.env`: they act across every board.

## Backups off the VM

The VM takes a backup each night (`tr-backup`, newest five plus weekly copies) and a disk snapshot each day. Both live in the same
project. To keep a copy that survives losing the VM or the project:

```bash
PROJECT=my-project BACKUP_PROJECT=my-backups deploy/gcp/deploy.sh bucket
```

It makes a bucket in `BACKUP_PROJECT` (another project is best; default: the same one) with public access blocked and objects
deleted after `BACKUP_DAYS` (90). It gives the VM a service account that may only **create** objects in that bucket, so a
compromised VM cannot read, overwrite or delete a backup. It restarts the VM once to attach the account, writes
`TR_BACKUP_COPY_TO=gs://<bucket>/<vm>` to `/opt/total-recall/backup.env`, and takes and copies a backup to prove it. From then on
`tr-backup check` fails until the newest backup is copied. Not yet run against a real project: run `tr-backup check` on the VM
after the first night.

Elsewhere, set `TR_BACKUP_COPY_TO` yourself: `gs://...` uses gcloud, `s3://...` the aws CLI, anything else rclone (`b2:bucket/tr`).

## Company sign-in instead of Tailscale

When people should sign in with the company's accounts (Google Workspace, Microsoft, GitHub, Okta), put a sign-in proxy in
front of the board instead of Tailscale: [oauth2-proxy](https://oauth2-proxy.github.io/oauth2-proxy/), Cloudflare Access or Google
Cloud IAP. The proxy signs people in and names them in a header; the board looks that login up on its People page, exactly as it
does with a tailnet login.

| Setting | What it is | oauth2-proxy | Cloudflare Access | Google IAP |
|---|---|---|---|---|
| `TR_TRUST_PROXY_HEADER` | the header with the person's email | `X-Forwarded-Email` | `Cf-Access-Authenticated-User-Email` | `X-Goog-Authenticated-User-Email` |
| `TR_TRUST_PROXY_NAME_HEADER` | optional: their display name | `X-Forwarded-User` | - | - |
| `TR_TRUSTED_PROXIES` | the addresses the proxy calls the board from (default `127.0.0.1/32,::1/128`) | the proxy container's network, e.g. `172.18.0.0/16` | `cloudflared`'s address | `35.191.0.0/16,130.211.0.0/22` |

The header is believed **only** when the request comes from one of `TR_TRUSTED_PROXIES`, so a caller who reaches the board another
way cannot name themselves. Keep the board's own port closed to everything but the proxy. Someone the proxy signs in who is not on
the People page is a guest of `TR_BOARD_GUEST_PROJECTS` (nobody, when that is empty); `TR_BOARD_OWNERS` lists the admins. Agents
still use personal tokens with the Hive, which does not read the header. Google IAP and Cloudflare also send a signed JWT; the
board does not verify it yet, which is why the address check matters.

## Moving back

The server's data is one SQLite file and an attachments folder in the Docker volume `total-recall_data`. Copy it back with
`scripts/tr-backup` on the server (or restore a snapshot), start the stack on your desk, and point `HIVE` home.

## Not built yet

- **Loop status from the server.** Settings › Loop needs `TR_LOOPD_URL` to reach your desk's loop service over the tailnet.
