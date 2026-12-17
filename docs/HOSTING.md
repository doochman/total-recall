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

## Sign-in with verified email

People on the board can be known by an email address that Google, GitHub or the board itself has verified, instead of by a
personal link (a link can be forwarded; a verified email cannot). Nothing changes until you set it up: with none of the settings
below, the board works exactly as before.

What people see: a sign-in page with **Continue with Google**, **Continue with GitHub** and **Email me a sign-in link**, each shown
only when it is configured. A verified email that is a login on the People page is that person, with that role and those boards;
an email in `TR_BOARD_OWNERS` is an admin; any other verified email is told "You don't have access yet; ask <admin>" and gets
nothing. Tailscale logins keep working as they do now. Agents and scripts keep using personal tokens (Bearer), which the People page
now calls **agent tokens** for people who sign in with their email.

### 1. The board's public address

```bash
TR_PUBLIC_URL=https://total-recall.<your-tailnet>.ts.net    # or your own https address; TR_BOARD_PUBLIC_URL is used if this is unset
```

Redirect addresses are built from it, never from the request. It must be `https://` (only `http://localhost` is accepted, for a
local trial). Without it no provider is offered.

### 2. Google

1. In the [Google Cloud console](https://console.cloud.google.com/), pick or create a project, then **APIs & Services › OAuth
   consent screen**: choose **External** (or **Internal** for a Google Workspace organisation), give the app a name and a support
   email, and add the scopes `openid`, `.../auth/userinfo.email` and `.../auth/userinfo.profile`. While it is in **Testing**, add
   your people as test users, or publish it (these scopes need no review).
2. **APIs & Services › Credentials › Create credentials › OAuth client ID**, application type **Web application**.
3. Under **Authorized redirect URIs** add exactly `<TR_PUBLIC_URL>/auth/google/callback`, for example
   `https://total-recall.example.ts.net/auth/google/callback`. Leave **Authorized JavaScript origins** empty.
4. Copy the client ID and secret into the server's `.env`:

```bash
TR_AUTH_GOOGLE_CLIENT_ID=1234-abc.apps.googleusercontent.com
TR_AUTH_GOOGLE_CLIENT_SECRET_FILE=/opt/total-recall/secrets/google-client-secret   # or TR_AUTH_GOOGLE_CLIENT_SECRET=...
```

### 3. GitHub

1. **GitHub › Settings › Developer settings › OAuth Apps › New OAuth App** (or the same under your organisation's settings).
2. **Homepage URL**: `<TR_PUBLIC_URL>`. **Authorization callback URL**: exactly `<TR_PUBLIC_URL>/auth/github/callback`. Leave
   **Enable Device Flow** off.
3. **Generate a new client secret**, then:

```bash
TR_AUTH_GITHUB_CLIENT_ID=Ov23li...
TR_AUTH_GITHUB_CLIENT_SECRET_FILE=/opt/total-recall/secrets/github-client-secret
```

The board asks GitHub only for `user:email` and uses only an address GitHub marks **verified**: the primary when it is on the
board, otherwise the one verified address that is (with several, the person picks).

### 4. The emailed link (optional fallback)

```bash
TR_SMTP_HOST=smtp.example.com
TR_SMTP_PORT=587                      # STARTTLS is required; 465 means TLS from the start; a relay on localhost may skip TLS
TR_SMTP_USER=board@example.com
TR_SMTP_PASSWORD_FILE=/opt/total-recall/secrets/smtp-password
TR_SMTP_FROM="Total Recall <board@example.com>"
```

Examples: Google Workspace `smtp.gmail.com:587` with an app password; Amazon SES `email-smtp.<region>.amazonaws.com:587` with SMTP
credentials; Postmark `smtp.postmarkapp.com:587` with the server token as user and password; Mailgun `smtp.mailgun.org:587`.

The link works once, for 15 minutes, and only for an address on the People page (or in `TR_BOARD_OWNERS`). The answer to "email me
a link" is the same whether or not the address is known, and requests are limited per address, per browser and per caller, without locking anyone out (Google and GitHub are never limited). Opening the link
shows a page with a **Sign in** button, so a mail scanner that fetches it uses nothing up, and it works only in the browser that asked
for it. With mail set up, inviting someone by
email sends them a sign-in link that works once, for 24 hours.

Every secret can be given as `<NAME>_FILE` (a file holding it, mode 600) instead of `<NAME>`, so it need not sit in the environment.

### 5. Moving people who have a personal link

1. On the People page, people still known by a link show **link only: ask them to confirm their email**. Open **Edit** and set the
   **Email** they use: this is the safe way, because a leaked link then cannot be confirmed with anyone else's address.
2. The next time they open their link, the board asks them to **confirm it's you**. Signing in with that email moves their row to
   it: the same name, role, boards, boards they created and history, and their old link stops. The People page then shows
   **✓ verified email**.
3. If you set no email, their sign-in only asks: the People page shows "**wants to become** x@y" with **Approve** and **Reject**.
   Nothing changes until you approve. Approve only an address you recognise as theirs.
4. Until they confirm, old links keep working. When everyone has moved, set `TR_AUTH_REQUIRE_VERIFIED=1`: a personal link's cookie
   then signs no one in (agents' Bearer tokens are unaffected). Configure a sign-in method first: it fails closed.

### Sessions

A sign-in makes a server-side session (only a hash of its id is stored) with a cookie that is `HttpOnly` and `SameSite=Lax`; on an
https board it is `__Host-tr_sid` and always `Secure`. It lasts 14 days (`TR_SESSION_DAYS`). **Settings › You** shows the email and
how it was verified, with **Sign out** and **Sign out everywhere**. Removing a person or changing their role takes effect on their
next request. An email the board does not know gets no session: once you add it, they sign in again.

**Tailscale and Google/GitHub.** The board does not need to be on the internet for this: the provider sends the *browser* back to
`<TR_PUBLIC_URL>/auth/.../callback`, and the browser is on your tailnet; the board's code exchange is an outbound call. Keep the board
tailnet-only (no Funnel).

## Company sign-in instead of Tailscale

For Google and GitHub accounts the board can do this itself ([above](#sign-in-with-verified-email)). For other company accounts
(Microsoft, Okta), or to keep the board's port closed to everyone not signed in, put a sign-in proxy in front of the board instead: [oauth2-proxy](https://oauth2-proxy.github.io/oauth2-proxy/), Cloudflare Access or Google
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
