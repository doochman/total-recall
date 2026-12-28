# The security model

What Total Recall defends, how, and what it does not. Written for people deciding whether to run it for a team, and for
contributors changing anything that touches identity, tokens or the network. To report a problem, see [SECURITY.md](../SECURITY.md).

Every control below names the code that enforces it, so you can check the claim. Status words:

- **built**: in the code and covered by tests;
- **not yet**: planned (see [ARCHITECTURE.md](ARCHITECTURE.md#roadmap)), not in the code.

## What there is to protect

Total Recall is a backlog that coding agents work and people decide on. Its record is one SQLite file (plus attachments): cards,
decisions, leases, evidence, the ledger of every state change, and the People table. Two processes read and write it:

- **the Hive** (`src/total_recall/hive_server.py`): the REST and MCP API that agents and scripts use;
- **the board** (`tools/memory_explorer.py` serving `tools/board.html`): the web page people use.

What matters most, in order: that no one outside the squad can read or change the record; that an agent cannot do more than the
person it works for; that a decision is only ever a person's; that the record is not lost.

The server never runs an agent and never holds the code. Agents run on each person's own machine, with that person's credentials
and clones; the server only stores what they report.

## Trust boundaries

```
 THE INTERNET          nothing of Total Recall listens here
      |
 THE TAILNET           tailscale serve terminates TLS and names the caller (later: a company sign-in proxy)
 (or a proxy)          :443 -> board, :8443 -> Hive
      |
 THE SERVER            board and Hive bound to 127.0.0.1 only; server mode on; every request needs a credential
      |
 THE STORE             one SQLite file + attachments on the server's disk; link tokens stored only as hashes
```

| Boundary | What crosses it | What guards it | Status |
|---|---|---|---|
| Internet to server | nothing | No public port. `deploy/gcp/deploy.sh` creates a network whose only inbound rule is SSH from Google's IAP range; `deploy/gcp/vm-setup.sh` sets a host firewall (ufw) that admits only SSH, and only from the same IAP range. The tailnet needs no open port. | built (deploy/gcp) |
| Tailnet to server | HTTPS from people's browsers and agents | `tailscale serve` forwards :443 and :8443 to the loopback ports (`deploy/gcp/start-on-vm.sh`). Only devices on the host's tailnet reach it. | built (deploy/gcp) |
| Loopback to board and Hive | every request | Both containers publish on `127.0.0.1` only (`deploy/gcp/compose.yaml`). Server mode refuses requests with no identity (below). | built |
| Process to store | SQL | Only the two processes open the file. Link tokens are kept as SHA-256 hashes (`people.py`). Anyone with the disk can read everything else. | built |

On a single desk (no server), the board and Hive bind to `127.0.0.1` by default (`total-recall hive start`, `total-recall explore`),
and the desk itself is the host. The Hive's lower-level `serve()` function and the `hive-server --host 0.0.0.0` example in the CLI
help can bind to every interface: only do that behind a firewall or a proxy, and with `HIVE_SECRET` set.

## Credentials, and what each may do

| Credential | Who holds it | Where it lives | What it may do |
|---|---|---|---|
| **Verified-email session** (off until configured) | a person who signed in with Google, GitHub or an emailed link | a random id in an `HttpOnly`, `SameSite=Lax` (`Secure` on https) cookie, 14 days; the server keeps only its SHA-256 hash (`board_sessions`, `signin.py`) | Exactly the role and boards of the People row whose login is that email; an owner's email is admin; any other verified email is **nobody**. Never a Bearer credential: the Hive does not accept it. |
| **Emailed sign-in link** | whoever reads that mailbox | the email; the server keeps only a hash (`board_signin_pending`) | One sign-in as that address, within 15 minutes (24 hours for an invitation), used up by a POST, not by opening it |
| **OAuth client secrets, SMTP password** | the host | the server's environment, or a file named by `<NAME>_FILE` | Exchanging a sign-in code with Google or GitHub; sending sign-in emails. Never logged, never sent to a browser |
| **Personal link token** (an **agent token** once people sign in with email) | one invited person | the person's browser (an `HttpOnly`, `SameSite=Lax` cookie set by `/join`), and on their machine in `~/.config/total-recall/squads/<squad>.token`, mode 600, written by `total-recall join` (`squad.py`) | Exactly that person's **role** on exactly their **boards**. See below. |
| **The same token, used by their agent** | the person's own Claude Code or other agent | read from the squad file by the work MCP or `tr-board`; never on a command line, never in a repository | The same as the person: their agent cannot do more than they can. Everything it writes is signed `<agent> (<name>)`. |
| **`HIVE_SECRET`** | the host (operator) | the server's environment (`deploy/gcp/.env`, made on the VM by `start-on-vm.sh`) | Full read-write access to the Hive, every board. For the host's own tools: the loop service, the night shift, bridges. |
| **`HIVE_READ_TOKEN`** (optional) | the host | the server's environment | Read-only Hive routes. |
| **`HIVE_ADMIN_TOKEN`** (optional) | the host | the server's environment | Everything, including admin-only routes (the memory library's tiers). |
| **Bridges** (`pr_sync`, `notify`, `trello`; Slack later) | run by the host | the host's machine or the server | The operator's token. A bridge acting for a person maps the outside account to a person and acts with that person's role: `trello` does (`TR_TRELLO_MEMBERS`, the role read from `GET /api/people/{login}`, which a person's own token cannot call). |
| **Tailscale identity** | a person on the host's tailnet | Tailscale | With `TR_TRUST_TAILSCALE=1`, the `Tailscale-User-Login` header set by `tailscale serve` names the caller on the board; a login on the People page gets that person's role, a login in `TR_BOARD_OWNERS` is an admin. |
| **The prompt key** | the board's server and the host's loop service | `~/.config/total-recall/prompt.key`, mode 600 (`prompt_sign.py`) | Signs prompt cards the board accepted from an admin, so the loop service on the host's desk runs only those, never a card that merely claims to be a prompt. |
| **A person's model key** | the person | their browser (`localStorage`, or `sessionStorage` if they do not tick "remember") | Sent with the one board request that drafts or grooms a card (`X-TR-AI-Key`), used for that call to the chosen provider, not stored or logged by the server (`tools/memory_explorer.py`). |

### A personal token, in detail

Roles (`people.py`), each with the rights of the one before:

| Role | May |
|---|---|
| viewer | read their boards |
| guest | also comment, attach, and *suggest* an answer to a decision (kept as a comment) |
| maintainer | also create and edit cards, claim and release, answer decisions, groom |
| admin | also delete, manage people, send prompts to the host's desk, open the memory library and the loop |

On the Hive, `PersonScope` (`src/total_recall/hive_scope.py`) applies to any request whose Bearer token is a personal link:

- it reaches only the backlog's routes (cards, attachments, links, schema, lint, inbox, groom, insights, PRs, events, the ladder,
  the clock, the pilot report); the memory library, the night shift and everything else answer 403, unless the person is an admin of every board;
- a card, attachment or link on another board answers **404**, as if it did not exist; a list must name one of their boards (with
  exactly one board it is filled in); a card created or moved must land on one of their boards (403 otherwise);
- the leaderboard counts only cards on their boards, shows names and never a login or an email, and answers 403 to everyone while
  an admin has it switched off;
- reordering and shelving many cards at once are refused to anyone limited to some boards;
- `agent` on a claim or heartbeat, a comment's author and a claim's holder are rewritten to `<agent> (<name>)`;
- a claim over someone else's live lease answers **409**.

On the board, `BoardAccess` (`tools/memory_explorer.py`) does the same for people: role checks per route, 404 for a card on
another board, and a same-origin check on every write so a page on another site cannot post to the board in your name. A write
that carries a cookie (a session or a link) must show where it came from: an `Origin` naming the board (or `TR_PUBLIC_URL`), or with
no `Origin`, `Sec-Fetch-Site: same-origin` or a same-board `Referer`; a request with none of them passes only without cookies (a
script, an agent with its Bearer token).

### Sign-in with a verified email (`signin.py`, `signin_web.py`)

Off until `TR_PUBLIC_URL` and a provider (Google, GitHub) or SMTP are configured ([HOSTING.md](HOSTING.md#sign-in-with-verified-email)).
Decisions, each tested in `tests/test_signin.py` and, for the findings of the security review of 17 Dec 2026,
`tests/test_signin_security.py`:

- **Who.** A session names an email that a provider verified, or that received the emailed link. That email is a People row's login,
  an owner, or nobody. Nobody is never a guest, never joins by itself, and gets **no session**: the no-access page is shown and
  nothing is stored, so adding that email later needs a fresh sign-in. The page names no one on the board ("ask the board's owner").
  An email from the browser is never believed. Tailscale logins and a trusted sign-in proxy keep working as before.
- **One form per address.** Emails are trimmed and lower-cased and must then be plain ASCII. Nothing is folded or dropped (the
  Kelvin sign is not "k", "ß" is not "ss", a zero-width joiner or soft hyphen is refused, never removed), because each would let two
  mailboxes compare equal. An internationalised domain is accepted in its ASCII `xn--` form.
- **The round trip.** Authorization code flow. `state` is random, kept server-side (hashed, ten minutes, single use) and bound to an
  `HttpOnly` cookie; the callback must present both (compared as ASCII bytes), so a forged, missing, mismatched or replayed callback is
  refused before any code is exchanged. PKCE (S256) for Google and GitHub, and a `nonce` for Google. The redirect URI comes from
  `TR_PUBLIC_URL` only, never the `Host` header, and is the same in the request and the exchange. `next` is an ASCII path on the
  board only (`//`, `\`, a scheme, control characters, non-ASCII and `/auth/` become `/board`).
- **Google.** The ID token is read from the token endpoint's answer, received over TLS in direct exchange for the code with the client
  secret; per OpenID Connect Core 3.1.3.7 its issuer, audience (`aud`, `azp`), expiry and nonce are checked instead of its signature,
  which keeps a JWT library out of the dependencies. `email_verified` must be true. An `iss` on the callback must be Google's.
- **GitHub.** Only addresses `/user/emails` marks verified are used: the primary when it is on the board, else the one verified
  address that is, else the person picks among those on the board (the choice is kept server-side and checked against the list).
- **The emailed link.** 32 random bytes, stored as a hash, bound to the address, single use (deleted in the same transaction that
  reads it), 15 minutes. It works only in the browser that asked for it: asking sets an `HttpOnly` nonce cookie whose hash the link
  keeps; elsewhere it signs nobody in, is not used up, and says "open it in the browser you asked from". (An invitation, which no
  browser asked for, opens anywhere, for 24 hours.) Opening it shows a page with a POST button, so a mail scanner that prefetches it
  uses nothing. "Email me a link" answers the same page, in the same time (the email goes out after the answer), whether or not the
  address is known.
- **Limits that lock no one out.** Sign-in emails: 3 per address per requester (browser and caller address) per 15 minutes, 10 per
  caller address per 15 minutes, and 30 per address per hour from everyone (three times one caller's limit, so one caller cannot fill it). A refused try is not counted, the page says how many
  minutes are left (`Retry-After` agrees), and Google and GitHub, which are never limited, are offered instead.
- **Sessions.** 32 random bytes in the cookie, a hash in `board_sessions`, 14 days (`TR_SESSION_DAYS`), "last seen" noted at most
  every five minutes. On an https board every sign-in cookie is `__Host-` prefixed (`Secure`, `Path=/`, no `Domain`), so no sibling
  host can plant one. A new sign-in ends the browser's previous session. Each request reads the person's row, so a role change
  applies at once; removing a person deletes their sessions. Sign out ends this session; sign out everywhere ends all of theirs.
- **The CSRF rule follows the credential that won.** A valid Bearer token (an agent) needs no origin proof; a write authenticated by a
  cookie needs one, even when an invalid `Authorization: Bearer` header came with it.
- **Moving link-only people.** A person known by `link:<hex>` who opens their link sees a confirmation page. Every button on it is a
  same-origin POST (`/auth/claim`) carrying a value derived from the link, so another site cannot start one; a plain sign-in
  (`GET /auth/{provider}/start`) never moves anyone. A leaked link must not become someone else's account, so:
  - with an email an admin set on the row, signing in with that address moves the row; another address is refused. The emailed
    link is offered only to that address, so a link holder cannot make the board mail anyone else;
  - with no email set, the sign-in records a **pending claim** and changes nothing: no session, no move, the link keeps working. An
    admin sees "wants to become x@y" (and when) on the People page and approves (the row moves) or rejects
    (`POST /people/{login}/claim`). A waiting claim is never replaced by a claim for another address, and approving names the address
    the admin saw (`{approve: true, email}`), compared with the waiting claim inside the move's transaction: a mismatch is a 409 and
    nothing moves;
  - the claim keeps the hash of the link that made it, and the move checks inside its transaction that the row still has that link:
    a new link or a removal stops a move in flight (a provider round trip, an email link, an approval).

  A move changes the row's login to the email and clears the link token, and every place that keeps a login follows in one
  transaction (boards they created, inbox time, sessions); comments and decisions keep names, so history still shows theirs;
  `board_people_moves` records old to new, and `people.by_login` follows it (a bridge configured with the old login keeps working).
  An email already on the board is simply that person: nothing moves.
- **`TR_AUTH_REQUIRE_VERIFIED=1`** refuses a personal link's cookie for people; Bearer tokens (agents, scripts) are unaffected. It
  fails closed: with no sign-in method configured, nobody can sign in with a link either, so configure a method first.
- **Off means off.** With nothing configured, `/signin` and `/auth/*` answer 404, a stray session cookie is ignored, and no sign-in
  table is created.
- **Never logged:** codes, tokens, session ids, link tokens, client secrets, the SMTP password; failures log only an exception's type.

Removing a person, or making them a new link, changes the stored hash: their old token, and therefore their agent, stops at once.

### Board access, from the board

Who sees a board is one fact: the person's board list (`projects`, `null` for every board; answers also say `scope: "all" | "some"`).
`boards.access` reads it from the board's side; `boards.set_access` changes it, for a board's **managers** only: its creator while
they may edit (maintainer or admin), and admins. The rules (`src/total_recall/boards.py`, tested in `tests/test_board_access.py`):

- only people already on the People page can be added; inviting someone new, roles and *every board* stay with admins;
- a manager never removes an every-board person from one board (409: change it on the People page), and a non-admin never removes
  themselves (they would lose the board); a full list (`PUT`) never drops its creator by omission;
- logins (often e-mail addresses) and the people who could be added are shown only to the board's managers; everyone who sees the
  board sees the names, roles and the reason each person sees it;
- a board's links are set by admins and its managers (`may_set_links`), no one else;
- an archived board keeps its people and can still be shared; a demoted creator stops managing at once;
- a maintainer cannot create a board whose name an admin already gave other people (or `TR_BOARD_GUEST_PROJECTS` names): it would
  appear to them unasked (409). An admin, who gave the name, may.

**No per-board roles (a decision).** A role is per person, the same on every board they see. Per-board roles would make every check
(the board's middleware, the Hive's `PersonScope`, the token's tier, every list route) depend on the card's board before deciding
*what* someone may do, which is where a forgotten path widens access. If it is ever needed, it is a separate map (board to a lower
role, the person's role the ceiling), never a change to `projects`.

**Teams and requests (MANY-TEAMS.md).** A team changes only `projects`: joining gives a person the team's boards, leaving takes
away those no other team of theirs gives, and a person who sees every board is never changed. Roles are untouched, so the decision
above stands. Only an admin makes a team or changes its boards; a lead changes its members. One thing reaches across boards, a
**request**: a card filed on another team's board that names the asking board in `metadata.shared_with`. People on the asking
board may read it and comment on it, on the Hive (`PersonScope`) and on the board (`BoardAccess`); any other method on it is 403, and
they still see nothing else on that board. A request nobody accepted is not offered to agents, cannot be claimed, worked or closed,
and its `request` state changes only through accept or decline (`teams.update_problem`), so a token cannot skip the person who
triages. `blocked_by` set with a personal token takes only cards that person can read; a card that waits on one they cannot read
shows its board and status, never its title, in the card and in the context pack. The directory of boards to ask
(`/api/request-boards`) lists board names and team titles, not cards; a board that closes requests leaves it.

**A board's own webhooks (board_hooks.py).** Its creator, an admin or a lead of a team that owns it adds them; anyone else gets 403,
and a person who cannot see the board gets 404. Each hook gets its own secret, shown once and never listed again. Only events of
cards on that board are sent, and they carry the card's title and status, nothing from other boards. Because people who do not run
the server choose these addresses, the Hive refuses a loopback, private, link-local, reserved or multicast address when a hook is
added and again before each delivery (the name is looked up each time), and does not follow redirects; the host allows private
addresses with `TR_WEBHOOK_ALLOW_PRIVATE=1`. Secrets are kept in plain text in `board_settings` (they sign, so they cannot be
hashed): anyone with the database or a backup has them.

**Fixed in the access review (17 Dec 2026).** An invite without boards used to see every board (now refused unless it says
`scope: "all"` or `projects: null`); a list mixing `"*"` with names is refused; an admin limited to some boards could open single
cards of other boards on the board (now 404, as on the Hive); in server mode with no `TR_BOARD_OWNERS`, the last admin can no
longer be demoted or removed (409), so the People page always has someone to manage it.

## Server mode

`TR_SERVER_MODE=1` (set in `deploy/gcp/compose.yaml`) is for a board that does not run on its owner's desk. It changes four things:

1. **No identity is nobody.** On a desk, a request that came through no proxy is the host, who is always admin. In server mode that
   rule is gone: a caller is known only by a personal link or by a login the private network names; anyone else gets no role and
   sees nothing (`people.who`).
2. **Sharing off is never "everyone is admin".** On a desk with no one on the People page, every caller is the owner. In server mode
   that shortcut is off.
3. **Proxy headers are trusted only when you say so.** The `Tailscale-User-*` headers are believed only with `TR_TRUST_TAILSCALE=1`,
   which you set when `tailscale serve` is the only way in (it sets those headers itself). Behind any other proxy, a client could pass them through.
4. **The Hive will not start open.** With no `HIVE_SECRET` (or other token) the Hive refuses to start (`make_hive_app`), because an
   open Hive would answer anyone who reaches it.

Also tied to server mode: personal links **expire**, after 90 days by default (`TR_LINK_DAYS`; `0` or `never` for no limit). On a
desk they do not expire unless you set it. An expired link is refused, by the board and the Hive alike; New link renews it. The
last use of each link is noted (at most every five minutes) and shown in Settings › People (`people.py`).

## Threats and controls

| Threat | Control | Status |
|---|---|---|
| Someone on the internet reaches the board or the API | No public port; loopback binds; the cloud firewall admits SSH only from IAP | built (deploy/gcp) |
| A request with no identity is treated as the host | Server mode: no identity is nobody; sharing-off is never "everyone is admin" | built |
| A spoofed identity header | Tailscale headers trusted only with `TR_TRUST_TAILSCALE=1`, behind `tailscale serve` | built · a sign-in proxy's header (`TR_TRUST_PROXY_HEADER`), trusted only from `TR_TRUSTED_PROXIES` · verifying the proxy's signed JWT: not yet |
| A teammate's agent reaches other boards or the memory library | `PersonScope`: role and boards on every Hive route; memory, night shift and bulk routes for admins only | built |
| Two agents on one card; a card taken from someone | Exclusive leases; a claim over a live lease is refused (409) by the Hive and by `tr-board` | built |
| A cross-site page posts to the board as the host or a person | Same-origin check on every board write; the Hive's CORS admits only `localhost` unless `HIVE_CORS_ORIGINS` names others | built |
| A forwarded or leaked personal link used by someone else in a browser | Sign-in with a verified email; link-only people move over on their next visit; `TR_AUTH_REQUIRE_VERIFIED=1` then refuses link cookies (`signin.py`) | built, off until configured |
| A caller who signs work as another person | The person on a card, comment or event comes from the token on the server; `by`, `author` and `created_by` from a personal token are signed over, `X-TR-Person` counts only on the shared operator token and is shown as "stated", and a name on the People page cannot be taken twice (`who.py`) | built (tests/test_who.py). Whoever has the operator token can still state any name |
| A forged or replayed sign-in, an open redirect after sign-in, a cross-site sign-in or sign-out | `state` cookie + server-side single use, PKCE, Google nonce, exact redirect URI, `next` limited to board paths, same-origin check on every POST | built (tests/test_signin.py) |
| Finding out who is on the board through "email me a link" | The same answer and timing for every address; per-address and per-caller limits | built |
| A leaked personal token | Stored hashed; `join` refuses to write it inside a git repository and writes it mode 600; `doctor` flags it in a clone's `.mcp.json` or `.claude/settings.json`; a new link revokes the old one | built (expiry 90 days in server mode, "last used" shown) · automatic rotation: not yet |
| An agent runs an arbitrary command from a card | A card's check (`accept_cmd`) runs only after a person on that machine trusted its exact text (`tr trust`); one changed character asks again (`tools/backlog_runner.py`) | built |
| A card makes the host's desk run Claude | The loop service runs only prompt cards signed with the prompt key, which only the board holds and signs for admins (`prompt_sign.py`) | built |
| An agent decides, merges, deploys or spends | The work MCP has no decide tool, and the Hive refuses a decision made with a person's token (`hive_scope.py`), and refuses closing a decision by moving its status to done or rejected for every token (an agent once closed one with `done`); an agent's `done` lands in needs-review: people decide on the board, bridges decide with the operator's token on a person's behalf; agents work on branches and open pull requests; merging stays a person's; unattended runs have caps | built |
| A prompt injected through a card's text | Context packs fence card text as information, not instructions; outward actions must be named by the card; a person reviews before merge | built, as a **mitigation, not a guarantee** |
| A secret pasted into a card, or echoed into an agent's evidence | Before a title, description, comment or a decision's words is saved, known key shapes (GitHub, AWS, Slack, Anthropic, OpenAI, Google, Stripe, Databricks, JWTs, private keys), a password inside a URL and a secret-looking value assigned to a name that ends in password, secret, token or key are replaced by `[redacted: <kind>]`; the ledger records the field and the kind, never the value (`redact.py`) | built, as a **safety net, not a scanner**: other shapes get through, records from before are not rewritten, attachments are not scanned, and a leaked secret still has to be rotated |
| Model keys leaking through the server | A person's key stays in their browser and is sent only with the request that needs it; the server does not store or log it | built |
| A compromised dependency or release | PyPI Trusted Publishing (no stored PyPI token); the image built and pushed to GHCR by CI; every action pinned to a commit hash (Dependabot keeps them current); CodeQL; pip-audit in CI; OpenSSF Scorecard | built · secret scanning: a repository setting |
| A Trello or Slack account misused to decide | Each outside member mapped to a person, their role applied, unknown members ignored and reported | built for Trello: a maintainer decides, a guest suggests, anyone else is refused, the tick undone and `trello.refused` written to the ledger (tests/test_trello.py); Slack: not yet |
| Losing the record | Online SQLite backups (`scripts/tr-backup`, a daily timer with `tr-backup install`, keeps the newest five and weekly copies); daily disk snapshots kept 14 days (deploy/gcp); on the server `tr-backup` each night and `scripts/restore-drill` each month (cron, deploy/gcp/vm-setup.sh); `deploy/gcp/restore.sh` | built · a copy outside the machine: `TR_BACKUP_COPY_TO`, and `deploy.sh bucket` makes a bucket (another project if you choose) that the VM may only add to, never read, overwrite or delete; `server-check` fails until last night's copy is there |

## Data that leaves the machine

None by default. There is no telemetry, no install ping and no crash reporting ([telemetry.md](telemetry.md)). Network calls happen
only where you point them:

- **GitHub**, through your own `gh`: pull request and CI state (`pr_sync`), dispatching a card to a cloud agent.
- **A model provider**: the board's drafting and grooming send the card's text to the model the host set up (Ollama by default,
  local) or to the provider a person chose with their own key. Agents send whatever their own host sends; that is between the person
  and their agent's provider.
- **Notifications you configure.** The loop service's messages (ntfy, Discord) carry no card title, repository or name. `total-recall notify`
  (Slack, Teams, Discord, ntfy) sends a new decision's question, its recommended option and a link, and the morning brief's top three:
  `TR_NOTIFY_DETAIL=counts` sends numbers only, for a channel people outside the squad can read ([NOTIFY.md](NOTIFY.md)).
- **OpenTelemetry**, only to an endpoint you set.
- **The Trello bridge** is per board and off by default: only the decisions of the projects named in `TR_TRELLO_BOARDS` reach
  Trello (their title, description and options), and nothing else on the board does. The key and token travel in a header, never
  in a URL. A Slack bridge, when built, follows the same rules.
- **Webhooks** (`total-recall webhooks`) send ledger events (kind, card id, title, board, who) to the URLs the host sets, and
  only those; each post is signed with `TR_WEBHOOK_SECRET` so a receiver can refuse a forgery, and the loop will not run
  unsigned unless told to. Filter by board (`TR_WEBHOOK_PROJECTS`) to keep a client's board out.
- **Export** (`/api/export`, `/export`) gives a board's whole record to whoever may read that board, and no more: a person's
  token or link exports only their own boards.

## What is not defended

Be clear about these before you put sensitive work on a board.

- **Prompt injection is mitigated, not prevented.** Card text, comments, evidence and linked documents are written by people and
  agents and are read by other agents. Fencing and review lower the risk; a model can still be talked into something. The controls
  that hold regardless are structural: agents work on branches, a person merges, and a check runs only after a person trusted it.
- **A person's agent can still do anything a maintainer may do except decide.** It can edit cards, claim, comment and close on
  that person's boards. That is the point of an agent; the controls are the board scoping, the leases, the signed ledger, and that a
  person merges.
- **A leaked link works until it expires or is replaced**, unless people sign in with a verified email and
  `TR_AUTH_REQUIRE_VERIFIED=1` is set (then only as an agent's Bearer token). Links last 90 days in server mode and do not expire on a desk unless
  `TR_LINK_DAYS` is set; there is no automatic rotation. The link travels in a URL (`/join?t=...`), so it can sit in chat and
  browser histories. The board's cookie holds the token itself, with a one-year cookie lifetime (the link's expiry still applies).
- **The SQLite file is readable by whoever has the disk.** Link tokens are hashed, but cards, decisions, evidence and names are not
  encrypted by Total Recall. Disk encryption is the cloud provider's (Google encrypts persistent disks by default) or yours on a desk.
  Backups and snapshots contain the same data.
- **The operator tokens are all-powerful and long-lived.** `HIVE_SECRET` and the admin token have full access to every board and do
  not expire. Keep them on the server and the host's own machine.
- **The board's own model key, if the host sets one**, lives in the server's environment (`ANTHROPIC_API_KEY` and similar). The
  deploy files set none; the board then uses a local model or a person's own key.
- **No outside audit yet.** The design and code have been reviewed by the maintainers only. An outside security review is on the
  roadmap for the organisation stage.
- **On a desk, the Tailscale headers are trusted from any client** (pre-existing, unchanged). Without `TR_SERVER_MODE`,
  `Tailscale-User-Login` names the caller whoever sends it; it is not limited to `TR_TRUSTED_PROXIES` as the sign-in proxy's header
  is, and a session whose person is gone falls through to it. That is safe only while the board listens on 127.0.0.1 behind
  `tailscale serve`. Google and GitHub sign-in does not need the board on the internet: the provider redirects the browser, and the
  code exchange is outbound, so a tailnet-only `https://<host>.ts.net` redirect URI works. If the board is ever exposed (Funnel, a
  tunnel), `TR_SERVER_MODE=1` is mandatory.
- **Desk mode trusts the desk.** On a desk with sharing off, every caller is the owner. That is safe only because the board and Hive
  listen on `127.0.0.1`; do not publish a desk board on a network without server mode, people, or a proxy that names callers.
- **A mailbox is the key for the emailed link.** Whoever reads a person's email can sign in as them for 15 minutes per link.
  Google and GitHub sign-ins inherit those accounts' own protections (2-step verification); the emailed link has none beyond the mailbox.
- **Rate limits trust the proxy's forwarded address.** Behind a proxy in `TR_TRUSTED_PROXIES` (by default this machine, as with
  `tailscale serve`) the caller is the last `X-Forwarded-For` hop; reached any other way, the connection's own address.
- **Out of scope**: a compromised machine (yours, the server, or a teammate's), a compromised tailnet or identity provider, and the
  security of the agents and models themselves.

## Automated checks on this repository

| Check | Where | What it does |
|---|---|---|
| CodeQL | `.github/workflows/codeql.yml` | Static analysis of the Python and the board's JavaScript, on every pull request, on main and weekly |
| OpenSSF Scorecard | `.github/workflows/scorecard.yml` | Supply-chain practices of the repository, published weekly |
| pip-audit | `.github/workflows/ci.yml` | Known vulnerabilities in the installed dependencies; fails when a fixed version exists |
| Dependabot | `.github/dependabot.yml` | Weekly updates for Python packages, GitHub Actions and the Docker base image |
| Secret scanning | repository setting | GitHub's scan for committed credentials, with push protection |

## Reporting

Please report privately, not in a public issue: [SECURITY.md](../SECURITY.md).
