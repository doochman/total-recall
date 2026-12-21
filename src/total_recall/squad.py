"""Joining a squad: from a personal link to a shared board, to the whole backlog working on your own clones.

    total-recall join https://board.example.ts.net/join?t=<token>     ask once, write your squad's settings, connect Claude Code
    total-recall doctor                                               check every piece, and say how to fix what is red

What ``join`` writes lives in ``~/.config/total-recall/squads/`` (``$TR_CONFIG_DIR``), never in a repository:

* ``<squad>.json``: the board, the Hive's API, who you are, and for each of your boards the repositories it works on and where
  your clone of each is;
* ``<squad>.token``: your personal token, readable by you alone (mode 600). It is never passed on a command line: the work MCP
  and ``tr-board`` read it from here.

Then ``tr-board`` and ``total-recall mcp --work`` use the squad by themselves (``$TR_SQUAD`` picks one when you have several;
``$HIVE`` and ``$HIVE_TOKEN`` still win when they are set), and ``tr-board start <card>`` opens a worktree of *your* clone.
Standard library only.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

MCP_NAME = "total-recall-work"
SKILLS = ("tr-harness", "tr-groom")


# ── where things live ──────────────────────────────────────────────────────────────────────────────────────────────────
def config_dir() -> Path:
    return Path(os.environ.get("TR_CONFIG_DIR") or Path.home() / ".config" / "total-recall").expanduser()


def squads_dir() -> Path:
    return config_dir() / "squads"


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "-", name).strip("-.")[:60] or "squad"


def squad_names() -> list[str]:
    d = squads_dir()
    return sorted(p.stem for p in d.glob("*.json")) if d.is_dir() else []


def load(name: str | None = None) -> dict[str, Any] | None:
    """The squad named, or $TR_SQUAD, or the only one there is. None when there is none (or several and none is named)."""
    name = name or os.environ.get("TR_SQUAD")
    names = squad_names()
    if not name:
        if len(names) != 1:
            return None
        name = names[0]
    f = squads_dir() / f"{_safe(name)}.json"
    if not f.is_file():
        return None
    doc = json.loads(f.read_text())
    tok = squads_dir() / f"{_safe(name)}.token"
    doc["token"] = tok.read_text().strip() if tok.is_file() else ""
    return doc


def apply_env(name: str | None = None) -> dict[str, Any] | None:
    """Set HIVE and HIVE_TOKEN from the squad unless they are set already. Returns the squad used, if any."""
    sq = load(name)
    if sq and not os.environ.get("HIVE"):
        os.environ["HIVE"] = sq["hive"]
        if sq.get("token"):
            os.environ["HIVE_TOKEN"] = sq["token"]
    return sq


def repo_for(project: str | None, repo: str | None = None, squad: dict[str, Any] | None = None) -> tuple[str, str] | None:
    """(path, base ref) of your clone for a board, and for a card's ``metadata.repo`` when its board works on several."""
    sq = squad if squad is not None else load()
    board = (sq or {}).get("boards", {}).get(project or "")
    if not board:
        return None
    repos = board.get("repos") or {}
    pick = repos.get(repo or "") or repos.get(board.get("default") or "") or (next(iter(repos.values())) if len(repos) == 1 else None)
    if not pick or not pick.get("path"):
        return None
    return os.path.expanduser(pick["path"]), pick.get("base") or "origin/main"


def repos_json_path() -> Path:
    return Path(os.environ.get("TR_REPOS_FILE", "~/.config/total-recall/repos.json")).expanduser()


def repos_json_disagreements(sq: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """board -> (path in repos.json, path in the squad) where the two name different clones. The loop uses the squad's."""
    try:
        raw = json.loads(repos_json_path().read_text())
    except (OSError, ValueError):
        return {}
    out = {}
    for b in sq.get("boards") or {}:
        mine = repo_for(b, None, sq)
        v = raw.get(b) if isinstance(raw, dict) else None
        theirs = v.get("path") if isinstance(v, dict) else v
        if mine and isinstance(theirs, str) and theirs:
            if os.path.realpath(os.path.expanduser(theirs)) != os.path.realpath(mine[0]):
                out[b] = (os.path.expanduser(theirs), mine[0])
    return out


# ── talking to the board and the Hive ──────────────────────────────────────────────────────────────────────────────────
Fetch = Callable[[str, str], Any]


def http_fetch(url: str, token: str) -> Any:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def parse_link(link: str) -> tuple[str, str]:
    """(board base URL, token) from a personal link such as https://host/join?t=TOKEN."""
    u = urllib.parse.urlsplit(link.strip())
    token = (urllib.parse.parse_qs(u.query).get("t") or [""])[0]
    if u.scheme not in ("http", "https") or not u.netloc or not token:
        raise ValueError("that is not a personal link: it looks like https://<board>/join?t=<token> (Settings › Team & access makes one)")
    return f"{u.scheme}://{u.netloc}", token


def repo_name(url: str) -> str:
    """web-app from https://github.com/acme/web-app.git or git@github.com:acme/web-app.git."""
    tail = re.split(r"[/:]", url.rstrip("/"))[-1]
    return re.sub(r"\.git$", "", tail) or "repo"


def _norm_remote(url: str) -> str:
    u = url.strip().lower().rstrip("/")
    u = re.sub(r"\.git$", "", u)
    u = re.sub(r"^git@([^:]+):", r"\1/", u)
    return re.sub(r"^[a-z+]+://(?:[^@/]+@)?", "", u)


def discover(link: str, fetch: Fetch = http_fetch, hive: str | None = None) -> dict[str, Any]:
    """Who you are, the Hive's address, and each of your boards with the repositories it works on, all read from the board."""
    board, token = parse_link(link)
    me = fetch(board + "/whoami", token)
    if not me.get("role"):
        raise ValueError("the board does not know this link any more: ask the person who runs it for a new one")
    agent = fetch(board + "/whoami/agent", token)
    hive = (hive or agent.get("hive") or "").rstrip("/")
    if not hive:
        raise ValueError("the board has no Hive address to give (its host starts it with `explore --hive <url>` or sets TR_HIVE_PUBLIC_URL); pass --hive <url>")
    links = fetch(hive + "/api/links", token).get("boards", {})
    mine = me.get("projects")
    boards = sorted(set(mine) if mine is not None else set(links))
    out = {}
    for b in boards:
        repos = [lk for lk in links.get(b, []) if lk.get("kind") == "repo"]
        out[b] = {"links": links.get(b, []), "repos": [{"name": repo_name(lk["url"]), "url": lk["url"], "label": lk.get("label", "")} for lk in repos]}
    return {"board": board, "token": token, "hive": hive, "person": {k: me.get(k) for k in ("name", "role", "projects", "login")},
            "can_claim": bool(agent.get("can_claim")), "boards": out}


# ── join ─────────────────────────────────────────────────────────────────────────────────────────────────────────────────
def _git(*args: str, cwd: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def _remote_of(path: Path) -> str:
    r = _git("-C", str(path), "remote", "get-url", "origin")
    return r.stdout.strip() if r.returncode == 0 else ""


def _guess_clone(name: str, url: str, roots: list[Path]) -> Path | None:
    for root in roots:
        p = (root / name).expanduser()
        if (p / ".git").exists() and (not _remote_of(p) or _norm_remote(_remote_of(p)) == _norm_remote(url)):
            return p
    return None


def _inside_a_repo(path: Path) -> bool:
    probe = path
    while not probe.exists():
        probe = probe.parent
    r = _git("-C", str(probe), "rev-parse", "--is-inside-work-tree")
    return r.returncode == 0 and r.stdout.strip() == "true"


def write(name: str, doc: dict[str, Any], token: str) -> Path:
    """The squad's settings and its token, outside any repository; the token readable by you alone."""
    d = squads_dir()
    if _inside_a_repo(d):
        raise ValueError(f"{d} is inside a git repository: a token must never be written there (set TR_CONFIG_DIR elsewhere)")
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    f = d / f"{_safe(name)}.json"
    f.write_text(json.dumps(doc, indent=2) + "\n")
    tok = d / f"{_safe(name)}.token"
    fd = os.open(tok, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(token + "\n")
    os.chmod(tok, 0o600)
    return f


def _packaged(sub: str) -> Path | None:
    here = Path(__file__).resolve().parent
    for p in (here / sub, here.parents[1] / sub.lstrip("_")):
        if p.exists():
            return p
    return None


def install_skills(dest: Path | None = None) -> list[str]:
    """Copy the squad skills into ~/.claude/skills (a skill of the same name that is not ours is left alone)."""
    src = _packaged("_skills") or _packaged("skills")
    dest = (dest or Path.home() / ".claude" / "skills").expanduser()
    done = []
    if not src:
        return done
    for s in SKILLS:
        if not (src / s / "SKILL.md").is_file():
            continue
        target = dest / s
        if target.exists() and "total-recall" not in (target / "SKILL.md").read_text(errors="replace"):
            continue
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / s / "SKILL.md", target / "SKILL.md")
        done.append(s)
    return done


DIST = "total-recall-board"


def self_spec() -> str:
    """Where this copy of Total Recall came from, as an install spec: the PyPI name, a git URL, or a local path (PEP 610)."""
    try:
        from importlib import metadata
        raw = metadata.distribution(DIST).read_text("direct_url.json")
    except Exception:
        raw = None
    if not raw:
        return DIST
    try:
        d = json.loads(raw)
    except ValueError:
        return DIST
    url = d.get("url", "")
    if d.get("vcs_info", {}).get("vcs") == "git":
        return f"git+{url}"
    if url.startswith("file://") and not d.get("dir_info", {}).get("editable"):
        return url[len("file://"):]
    return DIST


def is_one_off() -> bool:
    """Running from a throwaway environment (uvx, pipx run): nothing it registers would still be there afterwards."""
    prefix = os.path.realpath(sys.prefix)
    return any(part in prefix for part in (f"{os.sep}.cache{os.sep}", f"{os.sep}archive-v0{os.sep}", f"{os.sep}pipx{os.sep}.cache"))


def install_for_good(spec: str | None = None) -> tuple[bool, str]:
    """Install total-recall-board as a tool (uv, else pipx), so total-recall and tr-board stay on your PATH."""
    spec = spec or self_spec()
    if shutil.which("uv"):
        cmd = ["uv", "tool", "install", "--force", spec]
    elif shutil.which("pipx"):
        cmd = ["pipx", "install", "--force", spec]
    else:
        return False, f"install it once so tr-board stays on your PATH: uv tool install {spec}   (or: pipx install {spec})"
    r = subprocess.run(cmd, capture_output=True, text=True)
    return r.returncode == 0, " ".join(cmd) if r.returncode == 0 else (r.stderr or r.stdout).strip()[-300:]


def mcp_command(name: str) -> list[str]:
    """How Claude Code starts the work MCP: the installed command, or uvx from the same source when there is none."""
    # An installed command that is not this throwaway environment's own (join may have just installed it for good). uvx puts
    # its environment first on PATH, so that folder is left out of the search.
    mine = os.path.realpath(sys.prefix)
    path = os.pathsep.join(d for d in os.environ.get("PATH", "").split(os.pathsep) if d and not (is_one_off() and os.path.realpath(d).startswith(mine)))
    if shutil.which("total-recall", path=path):
        return ["total-recall", "mcp", "--work", "--squad", name]
    spec = self_spec()
    return (["uvx", "total-recall-board"] if spec == DIST else ["uvx", "--from", spec, "total-recall"]) + ["mcp", "--work", "--squad", name]


def connect_claude(name: str, only_print: bool = False) -> tuple[bool, str]:
    """Register the work MCP for this user (every folder, the worktrees included), reading the token from the squad's file."""
    cmd = ["claude", "mcp", "add", "-s", "user", MCP_NAME, "--", *mcp_command(name)]
    line = " ".join(cmd)
    if only_print or not shutil.which("claude"):
        return False, line
    subprocess.run(["claude", "mcp", "remove", "-s", "user", MCP_NAME], capture_output=True, text=True)
    r = subprocess.run(cmd, capture_output=True, text=True)
    return r.returncode == 0, line if r.returncode == 0 else (r.stderr or r.stdout).strip()[:300]


def join(link: str, *, name: str | None = None, hive: str | None = None, repos: dict[str, str] | None = None, clone_dir: str = "~/src",
         clone: bool | None = None, ask: Callable[[str, str], str] | None = None, fetch: Fetch = http_fetch,
         mcp: bool = True, skills: bool = True, install: bool = True, out: Callable[[str], None] = print) -> dict[str, Any]:
    """Everything ``total-recall join`` does. ``repos`` maps "board" or "board:repo" to a clone path; ``clone`` True clones what is
    missing without asking, False never clones; ``ask`` (prompt, default) -> answer, None when there is no one to ask."""
    info = discover(link, fetch=fetch, hive=hive)
    parts = urllib.parse.urlsplit(info["board"])
    host = parts.hostname or "squad"
    # total-recall.tailnet.ts.net -> total-recall; an address (127.0.0.1:7331) names no squad -> board-7331
    auto = f"board-{parts.port or 443}" if re.fullmatch(r"[\d.]+|\[?[0-9a-f:]+\]?", host) else host.split(".")[0]
    name = _safe(name or auto)
    out(f"Joining {info['board']} as {info['person']['name']} ({info['person']['role']}), squad '{name}'.")
    roots = [Path(clone_dir).expanduser(), Path.home() / "src", Path.home() / "code", Path.home(), Path.cwd()]
    boards: dict[str, Any] = {}
    for b, about in info["boards"].items():
        entry: dict[str, Any] = {"repos": {}}
        for r in about["repos"]:
            given = (repos or {}).get(f"{b}:{r['name']}") or (repos or {}).get(b)
            path = Path(given).expanduser() if given else _guess_clone(r["name"], r["url"], roots)
            if path is None:
                target = Path(clone_dir).expanduser() / r["name"]
                answer = ""
                if clone is None and ask:
                    answer = ask(f"  {b}: where is your clone of {r['url']}? Enter a path, or press Enter to clone it into {target}: ", "")
                if answer:
                    path = Path(answer).expanduser()
                elif clone is not False and (clone or ask):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    res = _git("clone", "-q", r["url"], str(target))
                    if res.returncode != 0:
                        out(f"  ✗ could not clone {r['url']}: {res.stderr.strip()[:200]}")
                        continue
                    path = target
                    out(f"  cloned {r['url']} into {target}")
            if path is None:
                out(f"  – {b}: no clone of {r['url']} (run join again with --repo {b}={'<path>'}, or --clone)")
                continue
            entry["repos"][r["name"]] = {"path": str(path), "url": r["url"], "base": "origin/main"}
            out(f"  ✓ {b}: {r['name']} → {path}")
        if not about["repos"]:
            given = (repos or {}).get(b)
            if given:
                entry["repos"][Path(given).name] = {"path": str(Path(given).expanduser()), "url": "", "base": "origin/main"}
            else:
                out(f"  – {b}: the board names no repository (its host adds one in Settings › Board links); tr-board start needs one")
        if entry["repos"]:
            entry["default"] = next(iter(entry["repos"]))
        boards[b] = entry
    doc = {"name": name, "board": info["board"], "hive": info["hive"], "person": info["person"], "boards": boards,
           "joined_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    f = write(name, doc, info["token"])
    out(f"Settings written to {f} (the token beside it, readable by you alone).")
    if is_one_off() and install:
        ok, line = install_for_good()
        out(f"Installed for good: {line}" if ok else f"Not installed for good: {line}")
    if skills:
        got = install_skills()
        out(f"Skills installed: {', '.join(got)}" if got else "Skills: none installed (none packaged here, or yours already have those names)")
    if mcp:
        ok, line = connect_claude(name)
        out(f"Claude Code connected for this user: {line}" if ok else f"Connect Claude Code yourself when it is installed:\n    {line}")
    return doc


# ── doctor ───────────────────────────────────────────────────────────────────────────────────────────────────────────────
def doctor(name: str | None = None, fetch: Fetch = http_fetch, out: Callable[[str], None] = print) -> int:
    """Every piece a teammate needs, green or red, with the fix for each red one. Returns the number of red checks."""
    red = 0

    def check(ok: bool | None, what: str, fix: str = "") -> None:
        nonlocal red
        mark = "✓" if ok else ("!" if ok is None else "✗")
        red += 0 if ok in (True, None) else 1
        out(f"  {mark} {what}" + (f"\n      → {fix}" if fix and not ok else ""))

    names = squad_names()
    sq = load(name)
    if not sq:
        out("No squad joined." if not names else f"Several squads ({', '.join(names)}): name one, or set TR_SQUAD.")
        out("  → total-recall join <your personal link>   (the link is in the invitation, or Settings › Team & access)")
        return 1
    out(f"Squad '{sq['name']}': {sq['board']}")
    tok = squads_dir() / f"{_safe(sq['name'])}.token"
    check(tok.is_file() and (tok.stat().st_mode & 0o077) == 0, "the token is readable by you alone", f"chmod 600 {tok}")
    try:
        me = fetch(sq["board"] + "/whoami", sq["token"])
        check(bool(me.get("role")), f"the board knows you: {me.get('name')} ({me.get('role')}), boards: {', '.join(me.get('projects') or ['all'])}",
              "your link no longer works: ask the person who runs the board for a new one, then join again")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        check(False, f"the board answers ({sq['board']})", f"{exc}. Are you on the squad's private network (tailscale status)?")
    try:
        fetch(sq["hive"] + "/api/schema", sq["token"])
        check(True, f"the Hive answers your token ({sq['hive']})")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        check(False, f"the Hive answers your token ({sq['hive']})", str(exc))
    for b, entry in sq.get("boards", {}).items():
        if not entry.get("repos"):
            check(None, f"{b}: no repository mapped", f"total-recall join <link> --repo {b}=<path to your clone>")
        for rn, r in entry.get("repos", {}).items():
            p = Path(r["path"]).expanduser()
            if not (p / ".git").exists():
                check(False, f"{b}: your clone of {rn} at {p}", f"git clone {r.get('url') or '<url>'} {p}")
                continue
            remote = _remote_of(p)
            same = not r.get("url") or (remote and _norm_remote(remote) == _norm_remote(r["url"]))
            check(bool(same), f"{b}: {rn} at {p} (origin {remote or 'none'})", f"its origin should be {r.get('url')}: git -C {p} remote set-url origin {r.get('url')}")
            base = r.get("base") or "origin/main"
            has = _git("-C", str(p), "rev-parse", "--verify", "-q", base).returncode == 0
            check(has, f"{b}: {rn} has {base}", f"git -C {p} fetch origin")
            leak = [m for m in (p / ".mcp.json", p / ".claude" / "settings.json") if m.is_file() and sq["token"] and sq["token"] in m.read_text(errors="replace")]
            check(not leak, f"{b}: no token in {rn}'s files", f"remove it from {', '.join(map(str, leak))} and ask for a new link: it may be shared")
    for b, (stale, mine) in repos_json_disagreements(sq).items():
        check(False, f"{b}: repos.json says {stale} but the squad says {mine}", f"the loop uses the squad's; correct or remove {b} in {repos_json_path()}")
    work = Path(os.environ.get("TR_WORK", "~/tr-work")).expanduser()
    try:
        work.mkdir(parents=True, exist_ok=True)
        check(os.access(work, os.W_OK), f"worktrees go to {work}", "set TR_WORK to a folder you can write")
    except OSError as exc:
        check(False, f"worktrees go to {work}", str(exc))
    check(bool(shutil.which("git")), "git is installed", "install git")
    has_claude = bool(shutil.which("claude"))
    check(True if has_claude else None, "Claude Code is installed" if has_claude else "Claude Code is not installed (optional: any MCP client works)",
          "https://claude.com/claude-code")
    if has_claude:
        r = subprocess.run(["claude", "mcp", "get", MCP_NAME], capture_output=True, text=True, cwd=str(work))
        check(r.returncode == 0, "Claude Code has the work MCP in your worktrees", " ".join(connect_claude(sq["name"], only_print=True)[1:]))
    if shutil.which("gh"):
        r = subprocess.run(["gh", "auth", "status"], capture_output=True, text=True)
        check(True if r.returncode == 0 else None, "gh is signed in" if r.returncode == 0 else "gh is not signed in (pull requests will not link to cards)",
              "gh auth login")
    else:
        check(None, "gh is not installed (optional: pull requests will not link to cards)", "https://cli.github.com")
    out("All green." if not red else f"{red} to fix.")
    return red


def main_join(args: Any) -> int:
    repos: dict[str, str] = {}
    for spec in args.repo or []:
        k, _, v = spec.partition("=")
        if not v:
            print(f"--repo wants board=path or board:repo=path, not {spec!r}", file=sys.stderr)
            return 2
        repos[k] = v
    interactive = sys.stdin.isatty() and not args.yes

    def ask(prompt: str, default: str) -> str:
        try:
            return input(prompt).strip() or default
        except EOFError:
            return default
    try:
        join(args.link, name=args.name, hive=args.hive, repos=repos, clone_dir=args.clone_dir,
             clone=True if args.yes and not args.no_clone else (False if args.no_clone else None), ask=ask if interactive else None,
             mcp=not args.no_mcp, skills=not args.no_skills, install=not args.no_install)
    except (ValueError, urllib.error.URLError, OSError) as exc:
        print(f"Could not join: {exc}", file=sys.stderr)
        return 1
    print()
    return 1 if doctor(args.name) else 0
