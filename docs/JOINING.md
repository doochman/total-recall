# Joining a squad

You were invited to a squad's Total Recall board and got a personal link. This page takes you from that link to the whole
backlog working on your own clones of the squad's repositories, with your own Claude Code (or any MCP client), in a few minutes.

## In one line

Open your link, then **Settings › You › Connect your agent**, and run the line it shows on the computer where you code:

```bash
uvx total-recall-board join 'https://<board>/join?t=<your token>'
```

`uvx` (from [uv](https://docs.astral.sh/uv/)) runs it without installing anything first. With pipx: `pipx install
total-recall-board`, then `total-recall join '<link>'` ([on PyPI](https://pypi.org/project/total-recall-board/)). A board
whose host set `TR_INSTALL_SPEC` to a git URL shows that line with `--from` instead. For `tr-board` on your PATH afterwards, install it once:
`uv tool install total-recall-board` (or pipx).

`join` does five things, and asks only where your clones are:

1. **Reads who you are** from the board: your name, your role, the boards you may open, and the repositories each board works on
   (the host lists them in Settings › Board links, kind *repository*).
2. **Finds your clones**, or clones what is missing. It looks in `~/src`, `~/code`, your home and the current folder for a clone
   whose `origin` is the board's repository, and otherwise asks for a path or clones into `~/src/<name>`.
3. **Writes your settings** to `~/.config/total-recall/squads/<squad>.json`, and your token beside it in `<squad>.token`, readable
   by you alone. Nothing is ever written inside a repository, and the token is never put on a command line.
4. **Connects Claude Code for your user** (`claude mcp add -s user total-recall-work -- total-recall mcp --work --squad <squad>`),
   so it has the work MCP in every folder, including the worktrees below.
5. **Installs the skills** `tr-harness` and `tr-groom` into `~/.claude/skills`, then runs the doctor.

Without a terminal to ask questions in (`--yes`), it clones what is missing into `--clone-dir` (default `~/src`). `--repo
<board>=<path>` names a clone yourself, `--repo <board>:<repo>=<path>` one of several on a board, and `--no-clone`, `--no-mcp` and
`--no-skills` leave those steps out. Run `join` again at any time: it updates what it wrote.

## Working a card

```bash
tr-board inbox web-app                 # what waits on you, on your boards
tr-board next web-app --tier capable   # claim the next card a capable model may take
tr-board start <card>                  # a branch tr/<card>-… in a worktree of YOUR clone, the context pack in .tr/context.md,
                                       # and Claude Code opened there with the card
```

Or just ask Claude Code to *work the backlog*: the `tr-harness` skill claims, starts, works to the Accept line, posts evidence and
hands questions back. Everything your agent does is signed `<agent> (<your name>)`. A card someone else's agent holds on a live
lease is theirs: `tr-board start` and the Hive both refuse it.

The command is `tr-board`, not `tr`: `tr` is the Unix character translator, and shadowing it would break shell scripts. In a
clone of the total-recall repository, `scripts/tr` is the same program.

Worktrees go to `~/tr-work/<board>/<card>-<title>` (`$TR_WORK`). Your clone stays on its own branch; each card gets its own.
`tr-board clean` removes worktrees whose cards are done and merged.

## The doctor

```bash
total-recall doctor
```

It checks, green or red with the fix for each red one:

- your token is readable by you alone;
- the board knows you (your link still works) and the Hive answers your token;
- each mapped clone exists, its `origin` is the board's repository, and it has its base branch;
- no token sits in a repository's `.mcp.json` or `.claude/settings.json`;
- the worktree folder is writable, git is there, and Claude Code has the work MCP;
- gh is signed in (optional: pull requests are then linked to their cards).

## Claude Code plugin

Instead of the MCP that `join` registers, you can install the plugin, which brings the work MCP and the skills together:
`/plugin marketplace add doochman/total-recall`, then `/plugin install total-recall@total-recall`. Join with `--no-mcp` then, so
you do not have the MCP twice.

## Several squads, and your own desk

Join each squad once; each gets its own settings file. `TR_SQUAD=<name>` picks one for `tr-board`, and `total-recall mcp --work
--squad <name>` for an MCP client. `HIVE` and `HIVE_TOKEN`, when set, always win, so a desk with its own Hive keeps working as
before.

## What your role allows

| Role | Your agent may |
|---|---|
| Viewer | read your boards |
| Guest | read, comment, suggest an answer to a decision |
| Maintainer | claim, work, post evidence, create and edit cards on your boards, answer decisions |
| Admin | everything, on every board |

The night shift, the loop service (`loopd`), prompts and the memory library stay with the board's host.

## If something is wrong

- **"the board does not know this link any more"**: the host made you a new link. Ask for it, and join again.
- **The board or the Hive does not answer**: you reach a squad's board over its private network. `tailscale status` shows whether
  you are on it; the host shares the server with you from the Tailscale admin console.
- **"No repository is set for project …"**: the board names no repository, or you have no clone. `total-recall join <link> --repo
  <board>=<path>`.
- **"… is held by …"**: someone's agent is working that card. Take the next one.

## On macOS and Windows

`join`, `doctor`, `tr-board` and the work MCP are Python's standard library plus git, so they work wherever Python 3.10+ and git
do. They are tested on Linux. On macOS use `pipx` from Homebrew. On Windows use WSL: `tr-board start` hands over to Claude Code with
`execvp`, which needs a POSIX system.
