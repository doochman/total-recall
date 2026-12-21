# Sharing the board

The board (`/board` in the Explorer) starts as one person's board: whoever runs it is the **host**, and until the host adds
someone, everyone who can reach it is treated as the host. This page is how to let other people in, each with a role, in
about ten minutes.

## Roles

| | Viewer | Guest | Maintainer | Admin (the host) |
|---|:-:|:-:|:-:|:-:|
| Read the cards of their projects | ✓ | ✓ | ✓ | every project |
| Comment, attach a screenshot or file | – | ✓ | ✓ | ✓ |
| Answer a decision | – | a **suggestion** on the timeline; the card stays open | ✓ | ✓ |
| Add, edit, move, reorder, shelve cards | – | – | ✓ | ✓ |
| Delete a card | – | – | – | ✓ |
| Send a prompt to the Claude on the host's computer | – | – | – | ✓ |
| Add people, change roles, choose their boards (**Settings › Team & access**) | – | – | – | ✓ |
| Start, stop and pause the loop; back up now (**Settings › Loop**, **Backups**) | – | – | – | ✓ |
| The memory store, the plan pages, the night shift | – | – | plan and night shift | ✓ |

Each person sees only the projects the host ticks for them. The machine itself (no proxy in front) is always the admin, so
agents and scripts on the desk work as before. Everything a person may not do is refused by the server (403, with a sentence
saying so), not only hidden on the page. Comments and decisions are always recorded under the person's own name.

## Add someone (the host)

1. Open the board at the desk, press your name at the top right, and choose **Team & access**.
2. Under **Invite someone**, write their name, pick a role, tick the boards they can open, and press **Invite and make their link**.
3. Send them the link (it is shown once; the board keeps only a hash of it). It starts with the address you opened the
   board at, or with `TR_BOARD_PUBLIC_URL` when that is set: set it to the address other people use (for example
   `https://<machine>.<tailnet>.ts.net:8443`), or a link made at the desk names `127.0.0.1` and works only there. Opening it signs them in on that browser, for a
   year.

**Who can open which board** is a grid: a row per person, a column per board. Tick or untick a box, or change a role, and it
is saved at once. **All boards** gives a person every board, including ones made later. **New link** makes a fresh link and
stops the old one; **Remove** takes them off the board.

From the first person on, the board checks everyone: someone with no link who reaches it through a proxy is a guest of the
projects in `TR_BOARD_GUEST_PROJECTS` (none by default), and sees nothing else.

**Their agent needs the Hive's address too.** Settings › You › Connect your agent gives each person the one line that
connects their own Claude Code, and that line carries the Hive's address. When the Hive serves the board itself
(`total-recall hive start`, the board at `/`), the board uses its own address. When the board runs on its own
(`total-recall explore`), tell it how teammates reach the Hive: `total-recall explore --hive https://<machine>.<tailnet>.ts.net:8000`
(or `TR_HIVE_PUBLIC_URL`). Without it, Connect your agent says so instead of giving a line that would not work.

They still need a way to reach the board. On one machine at home the simplest safe way is a private network, below. Never
publish the Explorer or the Hive on the public internet.

## Reach it over a private network (Tailscale)

1. **Serve the board on your private network** (not the public internet):

   ```bash
   tailscale serve --bg --https=8443 http://127.0.0.1:7331
   tailscale serve status          # shows https://<machine>.<tailnet>.ts.net:8443 (tailnet only)
   ```

2. **Optional: name people by their Tailscale login instead of a link.** Add their login under **Invite someone**, or list owners here. With Docker (`platform/docker-compose.yml`), in `.env`:

   ```bash
   BOARD_OWNERS=you@example.com                  # your Tailscale login; several are comma-separated
   BOARD_GUEST_PROJECTS=project-a,project-b      # empty means a guest sees no cards
   BOARD_DESK_NAME=Your Name                     # the name recorded for actions from this machine
   ```

   Without Docker, the same three as `TR_BOARD_OWNERS`, `TR_BOARD_GUEST_PROJECTS`, `TR_BOARD_DESK_NAME` in the Explorer's
   environment. Restart the Explorer. Until `TR_BOARD_OWNERS` is set or someone is invited, every caller is the admin.

3. **Limit what a shared person can reach on your machine.** Sharing a machine in Tailscale shares every port on it unless
   your access rules say otherwise, and the Hive API on `:8000` has no notion of a guest. Apply the rule in
   [`edge/tailscale/policy.json`](../edge/tailscale/policy.json) (Tailscale admin console, *Access controls*): people you
   share with (`autogroup:shared`) reach the board's port and nothing else: no rule opens the Hive port to them, and
   Tailscale refuses what no rule allows.

4. **Invite the person.** In the Tailscale admin console: *Machines*, your machine, *Share…*, enter their email (or copy the
   invite link). They do not join your network; they only see this one machine.

5. **Optional: make your local links work for everyone.** Cards written on your desk (by you, or by agents running there) link to
   `http://localhost:<port>`. If you serve those ports on your tailnet too (`tailscale serve --bg --https=9443 http://127.0.0.1:3000`),
   say so once, for the Explorer and the Hive:

   ```bash
   TR_BOARD_SERVED='{"3000": 9443, "5173": 9444}'          # local port -> served port
   TR_BOARD_PUBLIC_URL=https://<machine>.<tailnet>.ts.net:8443  # its host name is used
   ```

   Every viewer's board then points those links at the served ports (a browser's own `tr-served` still wins), and the context
   pack a partner's agent reads before it starts a card does the same. Nothing stored changes.

6. **Check it** from the board itself: `GET /whoami` answers with your name and `"role": "admin"`. Ask your guest to open
   the same address: theirs says `"role": "guest"` and lists the projects they can see.

## For a guest: get in

1. Install Tailscale (https://tailscale.com/download) and sign in with the email the invitation was sent to.
2. Open the invitation link and accept the shared machine.
3. Open the board address you were given, for example `https://<machine>.<tailnet>.ts.net:8443/board`.
   The top of the page shows your name and "guest: read, comment, suggest". When anything is addressed to you (a card's `for`,
   or `@yourname` in its title or in an agent's question), the inbox offers **For you**: just those items.
4. Click a card to read it. Write in **Add to the timeline** to comment; paste or drop a screenshot to attach it.
   On a decision card, pick an option and press **Decide**: your pick is recorded as a suggestion for the owner. Whoever decides
   sees it in their inbox, on the option you picked ("Suggested by …"), and the decision records what had been suggested.

If the page does not load: Tailscale must be running and signed in on the device you are using. If you see a card list but
not the project you expected, ask the owner to add it to the shared projects.

## How it works, and its limits

- A personal link carries a random token. `/join?t=…` checks it against the hash in the `board_people` table and keeps it
  in an HttpOnly, SameSite=Lax cookie; scripts can send it as `Authorization: Bearer …`. A write from a page on another site
  is refused (the Origin must be the board's own), so a web page cannot act as the host's browser.
- `tailscale serve` adds `Tailscale-User-Login` and `Tailscale-User-Name` to each request it forwards. `total_recall.people`
  turns those into a person and a role; the Explorer's `BoardAccess` middleware refuses what a guest may not do, and the list
  and project routes filter by the guest's projects. Tests: `tests/test_board_sharing.py`, `tests/test_people.py`.
- A caller the proxy forwards but does not name (Tailscale does not name tagged devices) is a guest who is asked for a name once.
  A typed name is a label, never a permission.
- Identity comes from request headers, so it is only as good as the proxy in front. Keep the Explorer published on loopback
  only (the default), so nothing but the proxy and the machine itself can reach it. Anyone with a shell on the machine is an owner.
- A person's personal link is also their agent's token for the Hive API (Settings › You › Connect your agent): the agent gets
  their role and their boards, and signs what it does with their name. The Hive's own secret stays with the operator.
