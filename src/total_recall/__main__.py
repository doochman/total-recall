"""
total_recall.__main__ — CLI entry point for total-recall.

Usage
-----
  python -m total_recall                    Start the MCP stdio server
  python -m total_recall serve              Start the MCP stdio server
  python -m total_recall stats  [--db PATH]
  python -m total_recall search QUERY  [--k N] [--tier T] [--db PATH]
  python -m total_recall clear  [--tier T] [--db PATH] [--yes]
  python -m total_recall explore [--db PATH] [--port N] [--force]
  total-recall                              Shortcut (when installed)

Environment
-----------
  TOTAL_RECALL_DB   Override the default database path
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

# ── ANSI helpers (stripped when not a TTY) ────────────────────────────────────

def _c(code: str) -> str:
    return code if sys.stdout.isatty() else ""

def _R() -> str: return _c("\033[0m")   # reset
def _B() -> str: return _c("\033[1m")   # bold
def _C() -> str: return _c("\033[36m")  # cyan
def _M() -> str: return _c("\033[95m")  # magenta
def _G() -> str: return _c("\033[32m")  # green
def _Y() -> str: return _c("\033[33m")  # yellow
def _D() -> str: return _c("\033[90m")  # dim
def _HL() -> str: return _c("\033[93m\033[1m")  # bright yellow bold — highlight


def _highlight(text: str, query: str, max_len: int = 300) -> str:
    """Return *text* with query terms highlighted in bright yellow.

    Splits the query into individual tokens (≥3 chars), does a
    case-insensitive replacement in the snippet, and wraps matches with the
    highlight ANSI code.  Falls back to plain text if no TTY.
    """
    if not sys.stdout.isatty():
        snippet = text.replace("\n", " ")
        return snippet[:max_len] + ("…" if len(snippet) > max_len else "")

    import re as _re
    snippet = text.replace("\n", " ")[:max_len * 2]
    tokens  = [t for t in _re.split(r"\W+", query) if len(t) >= 3]
    if not tokens:
        s = snippet[:max_len]
        return s + ("…" if len(snippet) > max_len else "")

    pattern = "(" + "|".join(_re.escape(t) for t in tokens) + ")"
    parts   = _re.split(pattern, snippet, flags=_re.IGNORECASE)
    out     = ""
    for part in parts:
        if _re.fullmatch(pattern, part, flags=_re.IGNORECASE):
            out += f"{_HL()}{part}{_R()}"
        else:
            out += part
    # Trim to max_len (rough — ANSI codes inflate char count)
    visible = _re.sub(r"\033\[[^m]*m", "", out)
    if len(visible) > max_len:
        out = out[:max_len + (len(out) - len(visible))] + f"{_D()}…{_R()}"
    return out


# ── Custom help formatter ────────────────────────────────────────────────────────────────────
class _Fmt(argparse.RawDescriptionHelpFormatter):
    """Hides the argparse subcommand listing — commands live in the banner box."""
    def _format_action(self, action):
        if getattr(action, "nargs", None) == argparse.PARSER:
            return ""
        return super()._format_action(action)

    def format_help(self) -> str:
        return re.sub(r"\npositional arguments:\n\n", "\n", super().format_help())


# Chunking strategies boot/live-sync used to offer that live_sync never accepted (its child died on a usage error).
_STRATEGY_ALIASES = {"fixed": "lines", "sentences": "lines"}


def _live_sync_strategy(strategy: str) -> str:
    if strategy in _STRATEGY_ALIASES:
        print(f"  --strategy {strategy} is not a live-sync strategy; using {_STRATEGY_ALIASES[strategy]}", file=sys.stderr)
    return _STRATEGY_ALIASES.get(strategy, strategy)


def _default_db() -> str:
    return os.environ.get(
        "TOTAL_RECALL_DB",
        os.environ.get("RFC_MEMORY_DB", str(Path.home() / ".total_recall.db")),
    )


def _short_help() -> str:
    """What `total-recall --help` shows: the backlog a newcomer needs. Everything else is under `total-recall memory --help`."""
    B, C, D, R, Y = _B(), _C(), _D(), _R(), _Y()

    def row(cmd: str, what: str, star: bool = False) -> str:
        mark = f"{Y}{B}★{R} " if star else "  "
        return f"  {mark}{C}{cmd:<30}{R} {D}{what}{R}"

    return "\n".join([
        "usage: total-recall <command> [options]",
        "",
        f"  {B}Total Recall{R}: you decide, agents do the work, the record proves it.",
        "",
        f"  {B}Start here{R}",
        row("demo", "a made-up backlog on the board, in one command", star=True),
        row("hive start --db ~/team.db", "your backlog and its API, on :8000"),
        row("explore --db ~/team.db", "the board and the inbox, on :7331 (open /board)"),
        row("join '<your link>'", "join a squad's board from your personal link"),
        row("doctor", "check your setup, with a fix for each red"),
        row("server-check", "the host's check: is the squad server set up safely?"),
        row("mcp --work", "ten tools for any agent: claim, find, done, ..."),
        "",
        f"  {B}The backlog from a shell{R}",
        row("tr-board --help", "next, claim, done, inbox, block, ... (a separate command)"),
        "",
        f"  {B}More{R}",
        row("total-recall <command> --help", "one command's options"),
        row("total-recall memory --help", "every other command: notify, trello, webhooks, the memory library"),
        row("total-recall --version", "the version"),
        "",
    ])


def main() -> None:
    # `total-recall --help` is short: the backlog. `total-recall memory --help` is the whole tree, and `total-recall memory <command>`
    # runs any command by its old name too (the names themselves still work as before, so scripts do not break).
    argv = sys.argv[1:]
    if argv in (["--help"], ["-h"], ["help"]):
        print(_short_help())
        return
    full_help = argv[:1] == ["memory"] and argv[1:] in ([], ["--help"], ["-h"])
    if argv[:1] == ["memory"] and not full_help:
        sys.argv = [sys.argv[0], *argv[1:]]

    W = 70  # box interior width

    # ── layout helpers (TTY-aware) ─────────────────────────────────────────────
    def _box(plain: str, color: str = "") -> str:
        """One interior line, content CENTERED to W chars."""
        padded = f"{plain:^{W}}"
        inner = f"{color}{padded}{_R()}" if color else padded
        return f"  {_C()}║{_R()}{inner}{_C()}║{_R()}"

    def _bl(plain: str, colored: str = "") -> str:
        """One interior line, LEFT-ALIGNED, padded to W chars."""
        pad = " " * max(0, W - len(plain))
        content = (colored or plain) + pad
        return f"  {_C()}║{_R()}{content}{_C()}║{_R()}"

    def _h(label: str, sub: str = "") -> str:
        """Epilog section header."""
        body = f"──  {label}  ──" + (f"  {sub}  " if sub else "")
        fill = max(0, 74 - len(body))
        return f"\n  {_C()}{_B()}{body}{'─' * fill}{_R()}"

    description = "\n".join([
        "",
        f"  {_C()}╔{'═' * W}╗{_R()}",
        _box(""),
        _box("◈  T O T A L   R E C A L L", f"{_B()}{_C()}"),
        _box("You decide. Agents do the work. The record proves it.", f"{_D()}"),
        _box(""),
        f"  {_C()}╠{'═' * W}╣{_R()}",
        _box(""),
        _bl(
            "  ── START HERE ──────────────────────────────────────────────────",
            f"  {_D()}── START HERE ──────────────────────────────────────────────────{_R()}",
        ),
        _box(""),
        _bl(
            "   ★  demo         a made-up backlog on the board, in one command",
            f"   {_Y()}{_B()}★  demo{_R()}         {_D()}a made-up backlog on the board, in one command{_R()}",
        ),
        _bl(
            "      hive start   your backlog and its API, on :8000",
            f"      {_C()}hive start{_R()}   {_D()}your backlog and its API, on :8000{_R()}",
        ),
        _bl(
            "      explore      the board and the inbox, on :7331",
            f"      {_C()}explore{_R()}      {_D()}the board and the inbox, on :7331{_R()}",
        ),
        _bl(
            "      join         join a squad's board from your personal link",
            f"      {_C()}join{_R()}         {_D()}join a squad's board from your personal link{_R()}",
        ),
        _bl(
            "      doctor       check your squad setup, with a fix for each red",
            f"      {_C()}doctor{_R()}       {_D()}check your squad setup, with a fix for each red{_R()}",
        ),
        _bl(
            "      mcp --work   ten tools for any agent: claim, find, done",
            f"      {_C()}mcp --work{_R()}   {_D()}ten tools for any agent: claim, find, done{_R()}",
        ),
        _box(""),
        _bl(
            "  ── MEMORY LIBRARY (optional) ───────────────────────────────────",
            f"  {_D()}── MEMORY LIBRARY (optional) ───────────────────────────────────{_R()}",
        ),
        _box(""),
        _bl(
            "      boot      index + explore + [dream]",
            f"      {_C()}boot{_R()}      {_D()}index + explore + [dream]{_R()}",
        ),
        _bl(
            "      live-sync  watch a folder, live-index changes (used by boot)",
            f"      {_C()}live-sync{_R()}  {_D()}watch a folder, live-index changes (used by boot){_R()}",
        ),
        _bl(
            "      search    hybrid cosine + BM25 semantic search  ·  FTS5",
            f"      {_C()}search{_R()}    {_D()}hybrid cosine + BM25 semantic search  ·  FTS5{_R()}",
        ),
        _bl(
            "      store     store a single memory from the command line",
            f"      {_C()}store{_R()}     {_D()}store a single memory from the command line{_R()}",
        ),
        _bl(
            "      ask       natural-language Q&A against your memory",
            f"      {_C()}ask{_R()}       {_D()}natural-language Q\u0026A against your memory{_R()}",
        ),
        _bl(
            "      store-file  ingest a file or directory into memory",
            f"      {_C()}store-file{_R()}  {_D()}ingest a file or directory into memory{_R()}",
        ),
        _bl(
            "      stats     memory tier breakdown  —  count / capacity / fill",
            f"      {_C()}stats{_R()}     {_D()}memory tier breakdown  —  count / capacity / fill{_R()}",
        ),
        _bl(
            "      status    environment check  —  DB / sync / explorer / MCP",
            f"      {_C()}status{_R()}    {_D()}environment check  —  DB / sync / explorer / MCP{_R()}",
        ),
        _bl(
            "      serve     MCP stdio server  ·  Claude Desktop  ·  VS Code",
            f"      {_C()}serve{_R()}     {_D()}MCP stdio server  ·  Claude Desktop  ·  VS Code{_R()}",
        ),
        _box(""),
        _bl(
            "  ── MEMORY OPS ──────────────────────────────────────────────────",
            f"  {_D()}── MEMORY OPS ──────────────────────────────────────────────────{_R()}",
        ),
        _box(""),
        _bl(
            "      warmup    surface hot memories at session start",
            f"      {_C()}warmup{_R()}    {_D()}surface hot memories at session start{_R()}",
        ),
        _bl(
            "      recent    newest memories  —  see what was just indexed",
            f"      {_C()}recent{_R()}    {_D()}newest memories  —  see what was just indexed{_R()}",
        ),
        _bl(
            "      recall    fetch a specific memory by ID  —  full detail",
            f"      {_C()}recall{_R()}    {_D()}fetch a specific memory by ID  —  full detail{_R()}",
        ),
        _bl(
            "      update    rewrite a memory's text and re-embed it",
            f"      {_C()}update{_R()}    {_D()}rewrite a memory's text and re-embed it{_R()}",
        ),
        _bl(
            "      delete    remove one memory by ID or fuzzy search",
            f"      {_C()}delete{_R()}    {_D()}remove one memory by ID or fuzzy search{_R()}",
        ),
        _bl(
            "      pin       protect a memory from decay/eviction  ★",
            f"      {_C()}pin{_R()}       {_D()}protect a memory from decay/eviction  ★{_R()}",
        ),
        _bl(
            "      unpin     remove decay protection from a memory",
            f"      {_C()}unpin{_R()}     {_D()}remove decay protection from a memory{_R()}",
        ),
        _bl(
            "      tags      list all tags and their memory counts",
            f"      {_C()}tags{_R()}      {_D()}list all tags and their memory counts{_R()}",
        ),
        _bl(
            "      forget    target-delete memories by topic  —  stale info pruning",
            f"      {_C()}forget{_R()}    {_D()}target-delete memories by topic  —  stale info pruning{_R()}",
        ),
        _bl(
            "      export    dump memories to JSON  —  backup / portability",
            f"      {_C()}export{_R()}    {_D()}dump memories to JSON  —  backup / portability{_R()}",
        ),
        _bl(
            "      import    ingest memories from a JSON export file",
            f"      {_C()}import{_R()}    {_D()}ingest memories from a JSON export file{_R()}",
        ),
        _bl(
            "      clear     wipe all memories in a tier  —  IRREVERSIBLE",
            f"      {_C()}clear{_R()}     {_D()}wipe all memories in a tier  —  IRREVERSIBLE{_R()}",
        ),
        _box(""),
        _bl(
            "  ── PRUNE  (memory hygiene) ─────────────────────────────────────",
            f"  {_D()}── PRUNE  (memory hygiene) ─────────────────────────────────────{_R()}",
        ),
        _box(""),
        _bl(
            "      prune     full maintenance: sleep → consolidate → decay",
            f"      {_Y()}{_B()}prune{_R()}     {_D()}full maintenance: sleep → consolidate → decay{_R()}",
        ),
        _bl(
            "      prune sleep       episodic → semantic promotion  (no LLM)",
            f"      {_C()}prune sleep{_R()}       {_D()}episodic → semantic promotion  (no LLM){_R()}",
        ),
        _bl(
            "      prune consolidate  dedup + optional LLM synthesis",
            f"      {_C()}prune consolidate{_R()}  {_D()}dedup + optional LLM synthesis{_R()}",
        ),
        _bl(
            "      prune decay       Ebbinghaus eviction  —  cold memories",
            f"      {_C()}prune decay{_R()}       {_D()}Ebbinghaus eviction  —  cold memories{_R()}",
        ),
        _bl(
            "      prune clear       wipe a tier   prune reset  zero counts",
            f"      {_C()}prune clear{_R()}       {_D()}wipe a tier   prune reset  zero counts{_R()}",
        ),
        _box(""),
        _bl(
            "  ── AUTONOMOUS ──────────────────────────────────────────────────",
            f"  {_D()}── AUTONOMOUS ──────────────────────────────────────────────────{_R()}",
        ),
        _box(""),
        _bl(
            "      task      backlog CRUD  —  add/list/done/reject/update/rm",
            f"      {_C()}task{_R()}      {_D()}backlog CRUD  —  add/list/done/reject/update/rm{_R()}",
        ),
        _bl(
            "      dream     idle daemon: backlog, approve, reject, report, log",
            f"      {_C()}dream{_R()}     {_D()}idle daemon: backlog, approve, reject, report, log{_R()}",
        ),
        _bl(
            "      vision    set/show/check/tasks/dream  —  vision-driven backlog",
            f"      {_C()}vision{_R()}    {_D()}set/show/check/tasks/dream  —  vision-driven backlog{_R()}",
        ),
        _bl(
            "      intent    show/update/diff  —  behavioral fingerprint",
            f"      {_C()}intent{_R()}    {_D()}show/update/diff  —  behavioral fingerprint{_R()}",
        ),
        _box(""),
        _bl(
            "  ── HIVE MIND  ──  shared memory for teams  ─────────────────────",
            f"  {_D()}── HIVE MIND  ──  shared memory for teams  ─────────────────────{_R()}",
        ),
        _box(""),
        _bl(
            "   ★  hive start   start REST + SSE + MCP server  ·  port 8000",
            f"   {_G()}★  hive start{_R()}   {_D()}start REST + SSE + MCP server  ·  port 8000{_R()}",
        ),
        _bl(
            "      hive status  ping running server  —  health + stats",
            f"      {_C()}hive status{_R()}  {_D()}ping running server  —  health + stats{_R()}",
        ),
        _box(""),
        f"  {_C()}╚{'═' * W}╝{_R()}",
        "",
    ])

    epilog = "\n".join([
        _h("START HERE", "a backlog where agents work and you decide"),
        "",
        f"    {_B()}total-recall demo{_R()}                   {_D()}# a made-up backlog; open http://localhost:7331/board{_R()}",
        f"    {_B()}total-recall hive start --db ~/team.db{_R()} {_D()}# your backlog and its API on :8000{_R()}",
        f"    {_B()}total-recall explore --db ~/team.db{_R()}    {_D()}# the board and the inbox on :7331{_R()}",
        f"    {_B()}claude mcp add total-recall-work -- total-recall mcp --work{_R()}",
        "",
        _h("MEMORY LIBRARY (optional)", "search and store for agents"),
        "",
        f"    {_B()}total-recall boot ./src{_R()}              {_D()}# index project + open explorer{_R()}",
        f"    {_B()}total-recall boot .{_R()}  {_D()}--db ~/.myproject.db  --force{_R()}",
        f"    {_B()}total-recall boot . --dream{_R()}          {_D()}# index + explore + REM daemon{_R()}",
        f"    {_B()}total-recall boot . --dream --backlog{_R()} {_D()}# full autonomous stack{_R()}",
        "",
        f"    {_B()}total-recall search{_R()} {_C()}'auth logic'{_R()}  {_D()}--k 10 --tier semantic{_R()}",
        f"    {_B()}total-recall store{_R()} {_C()}'Decided to use Postgres'{_R()}",
        f"    {_B()}total-recall stats{_R()}",
        "",
        _h("AUTONOMOUS AGENT LOOP", "Claude works through your backlog while you sleep"),
        "",
        f"    {_D()}# Full autonomous stack — index + explore + dream + backlog:{_R()}",
        f"    {_C()}export ANTHROPIC_API_KEY=sk-ant-…{_R()}",
        f"    {_B()}total-recall boot . --dream --backlog{_R()}",
        "",
        f"    {_D()}# Or run each piece independently:{_R()}",
        f"    {_B()}total-recall live-sync ./src{_R()}         {_D()}# headless indexer only{_R()}",
        f"    {_B()}total-recall dream{_R()}                   {_D()}# REM daemon (idle-triggered){_R()}",
        f"    {_B()}total-recall dream --once{_R()}            {_D()}# single REM pass then exit{_R()}",
        f"    {_B()}total-recall dream backlog --dry-run{_R()} {_D()}# preview backlog items{_R()}",
        f"    {_B()}total-recall dream backlog{_R()}           {_D()}# Claude works through backlog{_R()}",
        f"    {_B()}total-recall dream report{_R()}            {_D()}# what happened overnight{_R()}",
        "",
        _h("HIVE MIND", "shared server for multi-agent / team workflows"),
        "",
        f"    {_B()}total-recall hive start{_R()}             {_D()}# starts on http://127.0.0.1:8000{_R()}",
        f"    {_B()}total-recall hive start{_R()} {_D()}--port 9000 --secret mytoken{_R()}",
        f"    {_B()}total-recall hive status{_R()}            {_D()}# ping the running server{_R()}",
        f"    {_B()}total-recall boot .{_R()} {_D()}--no-explore  # index-only, no dashboard{_R()}",
        "",
        _h("MCP CONFIG", "claude_desktop_config.json  ·  VS Code settings"),
        "",
        '  {"mcpServers": {"total-recall": {',
        '      "command": "python",  "args": ["-m", "total_recall"],',
        '      "env":    {"TOTAL_RECALL_DB": "~/.total_recall.db"}}}}',
        "",
        _h("ENVIRONMENT"),
        "",
        f"    {_C()}TOTAL_RECALL_DB{_R()}              {_D()}override default database path  (~/.total_recall.db){_R()}",
        f"    {_C()}ANTHROPIC_API_KEY{_R()}            {_D()}Claude — Anthropic direct{_R()}",
        f"    {_C()}GITHUB_TOKEN{_R()}                 {_D()}GitHub Copilot / GitHub Models (models.inference.ai.azure.com){_R()}",
        f"    {_C()}HIVE_SECRET{_R()}                  {_D()}bearer token for the hive server  (auth disabled if unset){_R()}",
        f"    {_C()}HIVE_READ_TOKEN{_R()}              {_D()}read-only token for consumers{_R()}",
        f"    {_C()}HIVE_ADMIN_TOKEN{_R()}             {_D()}admin token (full access + tier management){_R()}",
        f"    {_C()}HIVE_URL{_R()}                     {_D()}default hive URL for live-sync thin-client mode{_R()}",
        "",
        f"  {_D()}── Kill switches ────────────────────────────────────────────────{_R()}",
        "",
        f"    {_C()}TOTAL_RECALL_TEMPORAL=off{_R()}    {_D()}disable FrecencyScorer (search uses raw cosine){_R()}",
        f"    {_C()}TOTAL_RECALL_INDEX=bruteforce{_R()} {_D()}force exact brute-force index (skip HNSW){_R()}",
        f"    {_C()}TOTAL_RECALL_REPO_MAP=off{_R()}    {_D()}skip auto-map in boot{_R()}",
        f"    {_C()}TOTAL_RECALL_REPO_MAP_PAGERANK=on{_R()} {_D()}sort repo map entries by PageRank{_R()}",
        "",
    ])

    parser = argparse.ArgumentParser(
        prog="total-recall",
        description=description,
        formatter_class=_Fmt,
        epilog=epilog,
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {_get_version()}"
    )
    sub = parser.add_subparsers(dest="cmd", metavar="COMMAND")

    # ── init ──────────────────────────────────────────────────────────────────
    sub.add_parser(
        "init",
        help="★  Zero-friction onboarding wizard  —  set up total-recall in 30 s",
        description=(
            "Interactive onboarding wizard.\n\n"
            "Asks 3 questions, writes ~/.total_recall_config.json,\n"
            "wires up the MCP stanza in VS Code or Claude Desktop,\n"
            "runs `boot .` to index the current directory, then\n"
            "prints a suggested first query.\n\n"
            "Examples:\n"
            "  total-recall init\n"
            "  python -m total_recall init"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # ── boot ──────────────────────────────────────────────────────────────────
    p_boot = sub.add_parser(
        "boot",
        help="★  Index your code + open Explorer  —  ONE command",
        description=(
            "Start the live-sync indexer AND the Memory Explorer in one shot.\n\n"
            "Watches PATH for file changes, indexes them into the memory database,\n"
            "and opens the force-graph Memory Explorer simultaneously.\n"
            "Press Ctrl+C to stop both.\n\n"
            "Add --dream to also run the background REM scheduler (idle-triggered\n"
            "consolidation).  Add --backlog to have Claude work through your task\n"
            "backlog during each dream cycle (requires ANTHROPIC_API_KEY).\n\n"
            "Examples:\n"
            "  total-recall boot .\n"
            "  total-recall boot ./src\n"
            "  total-recall boot ./src --db ~/.myproject.db --force\n"
            "  total-recall boot . --exts .py .md --tier semantic\n"
            "  total-recall boot . --dream                  # index + explore + dream\n"
            "  total-recall boot . --dream --backlog        # full autonomous stack\n"
            "  total-recall boot . --no-explore --dream     # headless index + dream"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_boot.add_argument(
        "path", nargs="?", default=".",
        help="Directory to watch and index  (default: '.' current directory)",
    )
    p_boot.add_argument(
        "--db", default=None, metavar="PATH",
        help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)",
    )
    p_boot.add_argument(
        "--port", type=int, default=7331,
        help="Explorer HTTP port  (default: 7331)",
    )
    p_boot.add_argument(
        "--host", default="127.0.0.1",
        help="Bind address  (default: 127.0.0.1)",
    )
    p_boot.add_argument(
        "--force", action="store_true",
        help="Kill any existing process on the port before starting",
    )
    p_boot.add_argument(
        "--tier", default="semantic",
        choices=["working", "episodic", "semantic"],
        help="Memory tier to index into  (default: semantic)",
    )
    p_boot.add_argument(
        "--exts", nargs="+", default=[".py", ".md", ".toml", ".sql", ".tex"],
        metavar="EXT",
        help="File extensions to watch  (default: .py .md .toml .sql .tex)",
    )
    p_boot.add_argument(
        "--strategy", default="functions",
        choices=["functions", "lines", "file", *_STRATEGY_ALIASES],
        help="Chunking strategy  (default: functions)",
    )
    p_boot.add_argument(
        "--no-explore", action="store_true", dest="no_explore",
        help="Index only — do not launch the Memory Explorer server",
    )
    p_boot.add_argument(
        "--no-map", action="store_true", dest="no_map",
        help="Skip the automatic repo-map build on startup (or set TOTAL_RECALL_REPO_MAP=off)",
    )
    p_boot.add_argument(
        "--pagerank", action="store_true", dest="pagerank",
        help="Sort repo-map entries by PageRank (most-imported files first; or set TOTAL_RECALL_REPO_MAP_PAGERANK=on)",
    )
    p_boot.add_argument(
        "--verbose-sync", action="store_true", dest="verbose_sync",
        help="Print a progress line for every file during initial index scan (noisy; off by default)",
    )
    p_boot.add_argument(
        "--dream", action="store_true", dest="dream",
        help=(
            "Also launch the background dream daemon (idle-triggered REM consolidation). "
            "Auto-enables --backlog when ANTHROPIC_API_KEY is set."
        ),
    )
    p_boot.add_argument(
        "--backlog", action="store_true", dest="backlog",
        help=(
            "During each dream cycle, call Claude to analyse each backlog task. "
            "Requires ANTHROPIC_API_KEY. Implied when --dream is set and the key is available."
        ),
    )
    p_boot.add_argument(
        "--idle", type=float, default=20.0, dest="dream_idle",
        metavar="MINUTES",
        help="Minutes of inactivity before triggering a dream cycle  (default: 20, requires --dream)",
    )

    # ── live-sync ─────────────────────────────────────────────────────────────
    p_livesync = sub.add_parser(
        "live-sync",
        help="Watch a directory and live-index changes into memory",
        description=(
            "Watch PATH for file changes (create/modify/delete) and keep the\n"
            "memory database in sync automatically.  Runs until Ctrl+C.\n\n"
            "This is the indexing engine behind 'boot'.  Use it directly when\n"
            "you don't want the Memory Explorer (e.g. in a headless environment\n"
            "or when running multiple watchers for different directories).\n\n"
            "Examples:\n"
            "  total-recall live-sync .\n"
            "  total-recall live-sync ./src --db ~/.myproject.db\n"
            "  total-recall live-sync ./src --exts .py --strategy functions\n"
            "  total-recall live-sync ./docs --exts .md --tier semantic --quiet"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_livesync.add_argument(
        "path", nargs="?", default=".",
        help="Directory to watch  (default: '.')",
    )
    p_livesync.add_argument(
        "--db", default=None, metavar="PATH",
        help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)",
    )
    p_livesync.add_argument(
        "--tier", default="semantic",
        choices=["working", "episodic", "semantic"],
        help="Memory tier  (default: semantic)",
    )
    p_livesync.add_argument(
        "--exts", nargs="+", default=[".py", ".md", ".toml", ".sql", ".tex"],
        metavar="EXT",
        help="File extensions to watch  (default: .py .md .toml .sql .tex)",
    )
    p_livesync.add_argument(
        "--strategy", default="functions",
        choices=["functions", "lines", "file", *_STRATEGY_ALIASES],
        help="Chunking strategy  (default: functions)",
    )
    p_livesync.add_argument(
        "--quiet", action="store_true",
        help="Suppress per-file progress output",
    )
    p_livesync.add_argument(
        "--no-initial", action="store_true", dest="no_initial",
        help="Skip the initial full-directory scan (only watch new changes)",
    )

    # ── serve ─────────────────────────────────────────────────────────────────
    sub.add_parser(
        "serve",
        help="Start the MCP stdio server  (default when no command given)",
        description=(
            "Start the MCP stdio server.\n\n"
            "Reads JSON-RPC messages from stdin and writes responses to stdout.\n"
            "This is the default command — running `python -m total_recall` without\n"
            "any subcommand is equivalent to `python -m total_recall serve`.\n\n"
            "Plug it into Claude Desktop or VS Code Copilot via mcpServers config."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # mcp
    p_mcp = sub.add_parser(
        "mcp",
        help="Start an MCP server over the Hive  (--work: the six-tool work loop)",
        description=(
            "total-recall mcp --work starts the work MCP (stdio): inbox, claim, context, evidence, release, done.\n"
            "It talks to the Hive at $HIVE (default http://127.0.0.1:8000), with $HIVE_TOKEN as a Bearer token and $TR_AGENT as the agent name.\n"
            "See https://doochman.github.io/total-recall/docs/work-mcp.html."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_mcp.add_argument("--work", action="store_true", help="The work MCP: ten tools over the Hive API")
    p_mcp.add_argument("--list", action="store_true", dest="list_tools", help="Print the tool names and exit")
    p_mcp.add_argument("--squad", default=None, help="Use a joined squad's Hive and token (total-recall join), unless HIVE is set")

    # join / doctor: from a personal link to the backlog on your own clones
    p_join = sub.add_parser("join", help="★  Join a squad's board from your personal link: settings, clones, Claude Code",
                            description="Join a shared board from the personal link you were sent. Reads who you are, your boards and\n"
                                        "their repositories from the board, finds or clones each repository, writes your settings to\n"
                                        "~/.config/total-recall/squads/ (the token readable by you alone, never in a repository), connects\n"
                                        "Claude Code for this user, installs the skills, and runs the doctor.  See https://doochman.github.io/total-recall/docs/joining.html.",
                            formatter_class=argparse.RawDescriptionHelpFormatter)
    p_join.add_argument("link", help="your personal link: https://<board>/join?t=<token>")
    p_join.add_argument("--name", default=None, help="a short name for this squad (default: the board's host name)")
    p_join.add_argument("--hive", default=None, help="the Hive's API address, if the board does not give one")
    p_join.add_argument("--repo", action="append", metavar="BOARD[:REPO]=PATH", help="your clone for a board (repeat for each)")
    p_join.add_argument("--clone-dir", default="~/src", dest="clone_dir", help="where missing repositories are cloned")
    p_join.add_argument("--yes", action="store_true", help="ask nothing: clone what is missing into --clone-dir")
    p_join.add_argument("--no-clone", action="store_true", dest="no_clone", help="never clone")
    p_join.add_argument("--no-mcp", action="store_true", dest="no_mcp", help="do not register the work MCP with Claude Code")
    p_join.add_argument("--no-skills", action="store_true", dest="no_skills", help="do not install the skills")
    p_join.add_argument("--no-install", action="store_true", dest="no_install",
                        help="run from uvx and do not install total-recall-board as a tool (tr-board will not be on your PATH)")
    p_ntf = sub.add_parser("notify", help="New decisions, a morning brief and an uptime watch to Slack, Teams, Discord or ntfy",
                           description="Send new decisions (once each), a morning brief (TR_NOTIFY_BRIEF_AT) and down/up notices for\n"
                                       "TR_NOTIFY_WATCH to the channels in TR_NOTIFY_SLACK, TR_NOTIFY_TEAMS, TR_NOTIFY_DISCORD, TR_NOTIFY_NTFY.\n"
                                       "Reads the Hive with HIVE and HIVE_TOKEN, or the squad you joined. See https://doochman.github.io/total-recall/docs/notify.html.",
                           formatter_class=argparse.RawDescriptionHelpFormatter)
    p_ntf.add_argument("--once", action="store_true", help="look once and stop")
    p_ntf.add_argument("--test", action="store_true", help="send one test message to every channel")
    p_ntf.add_argument("--squad", default=None, help="a joined squad's Hive and token")
    p_tre = sub.add_parser("trello", help="Decisions as Trello cards; ticks and comments there answered as the person, by their role",
                           description="A board's decisions in a Trello list, and the answers people give there sent back as theirs.\n"
                                       "Off until TR_TRELLO_BOARDS maps a project to a Trello board. Needs TRELLO_KEY, TRELLO_TOKEN and\n"
                                       "TR_TRELLO_MEMBERS (trello-username=board-login). See https://doochman.github.io/total-recall/docs/trello.html.",
                           formatter_class=argparse.RawDescriptionHelpFormatter)
    p_tre.add_argument("--once", action="store_true", help="look once and stop")
    p_tre.add_argument("--check", action="store_true", help="check the key, the token, the boards and the members; change nothing")
    p_tre.add_argument("--squad", default=None, help="a joined squad's Hive and token")
    p_sc = sub.add_parser("server-check", help="The host's doctor: is the squad server set up safely and healthy? Changes nothing",
                          description="Reads HIVE and HIVE_TOKEN (the operator token), TR_BOARD_URL, TR_BACKUP_DIR and TR_BACKUP_COPY_TO.")
    p_sc.add_argument("--board", default=None, help="the board's address (default: $TR_BOARD_URL)")
    p_wh = sub.add_parser("webhooks", help="Every change on the board as a signed POST to your own tools (TR_WEBHOOKS)",
                          description="Reads the ledger from a cursor and POSTs each event to every URL in TR_WEBHOOKS, signed with\n"
                                      "TR_WEBHOOK_SECRET (X-TR-Signature: sha256=...). See https://doochman.github.io/total-recall/docs/webhooks.html.",
                          formatter_class=argparse.RawDescriptionHelpFormatter)
    p_wh.add_argument("--once", action="store_true", help="deliver what is new and stop")
    p_wh.add_argument("--test", action="store_true", help="send one test event to every URL")
    p_wh.add_argument("--squad", default=None, help="a joined squad's Hive and token")
    p_doc = sub.add_parser("doctor", help="Check your squad setup: the board, the Hive, your clones, Claude Code, gh",
                           description="Every piece a teammate needs, green or red, with the fix for each red one.")
    p_doc.add_argument("squad", nargs="?", default=None, help="which squad (default: $TR_SQUAD, or the only one)")

    # stats
    p_stats = sub.add_parser(
        "stats",
        help="Print memory tier statistics",
        description=(
            "Print a breakdown of stored memories by tier.\n\n"
            "Shows count, capacity, and fill % for working, episodic, and semantic\n"
            "tiers.  Useful for checking whether a tier is near capacity before\n"
            "running a large indexing job."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_stats.add_argument(
        "--db", default=None, metavar="PATH",
        help="Database path  (default: TOTAL_RECALL_DB env or ~/.total_recall.db)",
    )
    p_stats.add_argument(
        "--agent", default=None, metavar="ID",
        help="Filter stats to a specific agent_id  (default: show all agents)",
    )
    p_stats.add_argument(
        "--health", action="store_true",
        help="Also show live environment health check (DB path, sync, MCP, hive)",
    )

    # status
    p_status = sub.add_parser(
        "status",
        help="Live environment check — DB / sync / explorer / MCP",
        description=(
            "Show a live dashboard of the Total Recall environment.\n\n"
            "Checks:\n"
            "  ●  DATABASE     — path, existence, memory count\n"
            "  ●  LIVE SYNC    — is the indexing daemon running?\n"
            "  ●  EXPLORER     — is the memory graph server live?\n"
            "  ●  MCP SERVER   — is the stdio server running?\n"
            "  ●  VS Code MCP  — total-recall wired into settings.json?\n"
            "  ●  Claude       — total-recall in claude_desktop_config.json?\n\n"
            "Prints the exact config snippets to wire up MCP when not yet done.\n\n"
            "Examples:\n"
            "  python -m total_recall status\n"
            "  python -m total_recall status --db ~/.myproject.db"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_status.add_argument(
        "--db", default=None, metavar="PATH",
        help="Database path to check  (default: TOTAL_RECALL_DB or ~/.total_recall.db)",
    )

    # search
    p_search = sub.add_parser(
        "search",
        help="Hybrid cosine + BM25 semantic search",
        description=(
            "Hybrid semantic + keyword search against stored memories.\n\n"
            "Pipeline: float16 cosine (all-MiniLM-L6-v2) + FTS5 BM25 union.\n"
            "Fusion modes:\n"
            "  default  — FTS5 keyword-hit candidates get a +15% cosine lift\n"
            "  --rrf    — Reciprocal Rank Fusion (Cormack et al. 2009, k=60)\n"
            "  --expand — PRF query expansion: blends top-3 hits into query emb\n\n"
            "Examples:\n"
            "  python -m total_recall search 'JWT token validation'\n"
            "  python -m total_recall search 'auth logic' --k 10 --tier semantic\n"
            "  python -m total_recall search 'timeout bug' --rrf\n"
            "  python -m total_recall search 'auth logic' --db ~/.myproject.db"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_search.add_argument("query", help="Natural-language search query")
    p_search.add_argument(
        "--k", type=int, default=5, metavar="N",
        help="Number of results to return  (default: 5)",
    )
    p_search.add_argument(
        "--tier", default=None,
        choices=["working", "episodic", "semantic"],
        help="Restrict results to one tier  (default: all tiers)",
    )
    p_search.add_argument("--db", default=None, metavar="PATH",
                          help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_search.add_argument(
        "--expand", action="store_true",
        help="Enable PRF query expansion — blends top-3 hits into the query embedding before re-searching.  Helps generic queries at ~3× embed cost.",
    )
    p_search.add_argument(
        "--rrf", action="store_true",
        help="Use Reciprocal Rank Fusion to fuse cosine and BM25 lanes (instead of the default +15%% cosine lift).  Stronger for keyword-heavy queries.",
    )
    p_search.add_argument(
        "--tag", default=None, metavar="TAG",
        help="Filter to memories whose metadata 'tag' field equals TAG (e.g. decision, bug, note).",
    )

    # ask
    p_ask = sub.add_parser(
        "ask",
        help="Natural-language question — returns a formatted briefing",
        description=(
            "Semantic Q&A: search memory for the best answers to a question and\n"
            "print them as a readable briefing.  Alias for 'search' with nicer\n"
            "output formatting and a higher default k.\n\n"
            "Examples:\n"
            "  total-recall ask 'what did we decide about auth?'\n"
            "  total-recall ask 'how does the pool work?' --k 8\n"
            "  total-recall ask 'open bugs' --tag bug\n"
            "  total-recall ask 'key decisions this week' --tier semantic"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_ask.add_argument("question", help="Natural-language question to ask your memory")
    p_ask.add_argument("--k", type=int, default=8, metavar="N",
                       help="Number of memories to consult  (default: 8)")
    p_ask.add_argument("--tier", default=None,
                       choices=["working", "episodic", "semantic"],
                       help="Restrict to one tier  (default: all tiers)")
    p_ask.add_argument("--tag", default=None, metavar="TAG",
                       help="Filter to memories with this tag")
    p_ask.add_argument("--dreams", action="store_true", default=False,
                       help="Show only dream-engine analysis entries  (shortcut for --tag __backlog_run__)")
    p_ask.add_argument("--db", default=None, metavar="PATH",
                       help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")

    # clear
    p_clear = sub.add_parser(
        "clear",
        help="Delete stored memories by tier or all",
        description=(
            "Delete memories from the database.\n\n"
            "Without --tier, deletes everything.  With --tier, deletes only\n"
            "working, episodic, or semantic memories.  Asks for confirmation\n"
            "unless --yes is passed.\n\n"
            "Examples:\n"
            "  python -m total_recall clear --tier working        # clear scratchpad\n"
            "  python -m total_recall clear --yes                 # nuke everything"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_clear.add_argument(
        "--tier", default=None,
        choices=["working", "episodic", "semantic"],
        help="Clear only this tier  (omit to clear everything)",
    )
    p_clear.add_argument("--db", default=None, metavar="PATH")
    p_clear.add_argument(
        "--yes", action="store_true",
        help="Skip the confirmation prompt",
    )

    # consolidate
    p_consolidate = sub.add_parser(
        "consolidate",
        help="Deduplicate near-identical memories  —  boost retrieval quality",
        description=(
            "Scan the memory store for near-duplicate entries and remove\n"
            "the lower-quality copies.  Comparisons use the stored float-16\n"
            "embeddings — no model re-loading, completes in seconds.\n\n"
            "Keeps the most-accessed version of each near-duplicate cluster.\n\n"
            "WHEN TO USE (pick one):\n"
            "  consolidate      — fast, no LLM, pure cosine dedup.\n"
            "                     Run after large indexing or when search feels noisy.\n"
            "  sleep            — promote valuable episodics to semantic.\n"
            "                     Run regularly; no LLM required.\n"
            "  consolidate-llm  — LLM-synthesised cluster summaries.\n"
            "                     Higher quality but requires Ollama or OpenAI.\n"
            "  decay            — evict cold, low-access memories by time score.\n"
            "                     Run to reclaim space; use --dry-run first.\n\n"
            "Examples:\n"
            "  python -m total_recall consolidate\n"
            "  python -m total_recall consolidate --threshold 0.97   # aggressive\n"
            "  python -m total_recall consolidate --db ~/.myproject.db"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_consolidate.add_argument(
        "--db", default=None, metavar="PATH",
        help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)",
    )
    p_consolidate.add_argument(
        "--threshold", type=float, default=0.92, metavar="FLOAT",
        help="Cosine similarity cutoff  (default: 0.92 — safe; 0.97 = aggressive)",
    )

    # forget
    p_forget = sub.add_parser(
        "forget",
        help="Semantic targeted deletion  —  erase memories about a stale topic",
        description=(
            "Find and delete memories semantically similar to a topic.\n\n"
            "Useful for pruning stale information: 'old auth logic', 'v1 API',\n"
            "or anything that is no longer accurate about your codebase.\n\n"
            "Shows a preview and asks for confirmation unless --yes is passed.\n\n"
            "Examples:\n"
            "  python -m total_recall forget 'old authentication logic'\n"
            "  python -m total_recall forget 'deprecated v1 endpoints' --threshold 0.75\n"
            "  python -m total_recall forget 'test fixtures' --yes"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_forget.add_argument("query", help="Topic or phrase to find and remove")
    p_forget.add_argument(
        "--db", default=None, metavar="PATH",
        help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)",
    )
    p_forget.add_argument(
        "--threshold", type=float, default=0.80, metavar="FLOAT",
        help="Minimum cosine similarity to include in deletion  (default: 0.80)",
    )
    p_forget.add_argument(
        "--yes", action="store_true",
        help="Skip the confirmation prompt",
    )

    # store-file
    p_storefile = sub.add_parser(
        "store-file",
        help="Ingest a file (or directory) into memory as searchable chunks",
        description=(
            "Read one file or an entire directory tree and store the contents\n"
            "as overlapping text chunks in the memory database.  Each chunk\n"
            "is embedded and indexed for semantic + keyword search.\n\n"
            "Examples:\n"
            "  total-recall store-file README.md\n"
            "  total-recall store-file src/auth.py --tier episodic\n"
            "  total-recall store-file ./src --ext .py .md --tier semantic\n"
            "  total-recall store-file ./docs --chunk-size 800 --overlap 120"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_storefile.add_argument("path", metavar="PATH",
                             help="File or directory to ingest")
    p_storefile.add_argument("--db", default=None, metavar="PATH",
                             help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_storefile.add_argument("--tier", default="semantic",
                             choices=["working", "episodic", "semantic"],
                             help="Memory tier  (default: semantic)")
    p_storefile.add_argument("--chunk-size", type=int, default=400, dest="chunk_size",
                             metavar="N", help="Characters per chunk  (default: 400)")
    p_storefile.add_argument("--overlap", type=int, default=80,
                             metavar="N", help="Overlap between chunks  (default: 80)")
    p_storefile.add_argument("--ext", nargs="+", dest="extensions", default=None,
                             metavar="EXT",
                             help="Only ingest files with these extensions, e.g. .py .md")
    p_storefile.add_argument("--max-file-bytes", type=int, default=1_000_000,
                             dest="max_file_bytes",
                             help="Skip files larger than this  (default: 1 MB)")

    # store (remember)
    p_store = sub.add_parser(
        "store",
        help="Store a single memory from the command line",
        description=(
            "Store a single piece of text directly into memory.\n\n"
            "Useful for capturing decisions, notes, and observations from the CLI\n"
            "without needing to go through the MCP interface.  The memory is\n"
            "immediately embedded and searchable.\n\n"
            "Stdin piping is supported:\n"
            "  echo 'text' | total-recall store\n"
            "  pbpaste | total-recall store --tier semantic\n\n"
            "Examples:\n"
            "  total-recall store 'Decided to use Postgres instead of SQLite'\n"
            "  total-recall store 'Auth uses JWT, refresh tokens expire after 7 days' --tier episodic\n"
            "  total-recall store 'Bug: race condition in pool.acquire()' --tier working\n"
            "  total-recall store 'See ARCHITECTURE.md §3 for RPC design' --tag decision\n"
            "  echo 'Note from script' | total-recall store\n"
            "  cat README.md | head -20 | total-recall store --tier semantic"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_store.add_argument(
        "text",
        nargs="?",
        default=None,
        help="Text to store as a memory.  Use '-' or omit to read from stdin.",
    )
    p_store.add_argument("--db", default=None, metavar="PATH",
                         help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_store.add_argument("--tier", default="episodic",
                         choices=["working", "episodic", "semantic"],
                         help="Memory tier  (default: episodic)")
    p_store.add_argument("--tag", default=None, metavar="TAG",
                         help="Optional tag stored in metadata, e.g. 'decision', 'bug', 'note'")

    # export
    p_export = sub.add_parser(
        "export",
        help="Dump all memories to a JSON file  —  backup / portability",
        description=(
            "Export every memory in the database to a portable JSON file.\n\n"
            "The output is a JSON array of objects with keys: id, tier, text,\n"
            "metadata, created_at, access_count.  Re-import with the 'import'\n"
            "command or load with json.load() for custom processing.\n\n"
            "Examples:\n"
            "  python -m total_recall export                          # print to stdout\n"
            "  python -m total_recall export --output backup.json\n"
            "  python -m total_recall export --db ~/.myproject.db --output backup.json"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_export.add_argument("--db", default=None, metavar="PATH",
                          help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_export.add_argument("--output", "-o", default=None, metavar="FILE",
                          help="Write JSON to FILE instead of stdout")

    # import
    p_import = sub.add_parser(
        "import",
        help="Ingest memories from a JSON export file",
        description=(
            "Bulk-load memories from a JSON file produced by 'export'.\n\n"
            "Near-duplicates (cosine similarity > 0.90) are silently skipped\n"
            "so re-importing an export is always safe.\n\n"
            "Examples:\n"
            "  python -m total_recall import backup.json\n"
            "  python -m total_recall import backup.json --db ~/.newproject.db\n"
            "  python -m total_recall import backup.json --tier semantic"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_import.add_argument("file", metavar="FILE", help="Path to the JSON export file")
    p_import.add_argument("--db", default=None, metavar="PATH",
                          help="Target database  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_import.add_argument("--tier", default=None,
                          choices=["working", "episodic", "semantic"],
                          help="Override tier for all imported memories  (default: preserve original)")

    # warmup
    p_warmup = sub.add_parser(
        "warmup",
        help="Surface frequently-accessed memories  —  inject context at session start",
        description=(
            "Return the top-k most-accessed memories without embedding.\n\n"
            "This is the fix for cold-start context blindness: call warmup once\n"
            "at the beginning of a session to orient the agent before it knows\n"
            "what to search for.  Results are ranked by access_count DESC,\n"
            "created_at DESC — no model load required.\n\n"
            "Examples:\n"
            "  python -m total_recall warmup\n"
            "  python -m total_recall warmup --k 30 --db ~/.myproject.db\n"
            "  python -m total_recall warmup --tier semantic --min-accessed 3"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_warmup.add_argument("--db", default=None, metavar="PATH",
                          help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_warmup.add_argument("--k", type=int, default=20, metavar="N",
                          help="Number of memories to return  (default: 20)")
    p_warmup.add_argument("--tier", default=None,
                          choices=["working", "episodic", "semantic"],
                          help="Filter to a specific tier  (default: all tiers)")
    p_warmup.add_argument("--min-accessed", type=int, default=0, metavar="N",
                          dest="min_accessed",
                          help="Skip memories accessed fewer than N times  (default: 0 — show all including fresh backlog items)")
    p_warmup.add_argument("--include-system", action="store_true", dest="include_system",
                          help="Include dream-log and auto-indexed FILE: entries  "
                               "(hidden by default to keep warmup signal clean)")

    # recent
    p_recent = sub.add_parser(
        "recent",
        help="Show the most recently stored memories  —  audit after boot",
        description=(
            "List the N most recently stored memories, newest first.\n\n"
            "No embedding required — pure created_at DESC SQL.  Run immediately\n"
            "after 'boot' to confirm what was indexed, or during a session to see\n"
            "what an agent has stored recently.\n\n"
            "Examples:\n"
            "  python -m total_recall recent\n"
            "  python -m total_recall recent --k 50\n"
            "  python -m total_recall recent --tier working"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_recent.add_argument("--db", default=None, metavar="PATH",
                          help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_recent.add_argument("--k", "--limit", "-n", dest="k", type=int, default=20, metavar="N",
                          help="Number of memories to show  (default: 20)")
    p_recent.add_argument("--tier", default=None,
                          choices=["working", "episodic", "semantic"],
                          help="Filter to a specific tier  (default: all tiers)")
    p_recent.add_argument("--since", default=None, metavar="SPEC",
                          help="Show only memories from the last N hours/days, e.g. '2h', '1d', '30m'.")
    p_recent.add_argument("--tag", default=None, metavar="TAG",
                          help="Filter to memories carrying this tag (user or auto_context).")
    p_recent.add_argument("--all", dest="show_all", action="store_true", default=False,
                          help="Show all memories including auto-indexed code files (FILE: entries).")

    # recall
    p_recall = sub.add_parser(
        "recall",
        help="Fetch a specific memory by ID  —  full detail",
        description=(
            "Look up a single memory by its UUID and display full detail:\n"
            "text, tier, score metadata, access_count, timestamps.\n\n"
            "This increments access_count (intentional recall signal).\n\n"
            "Examples:\n"
            "  python -m total_recall recall <memory-id>\n"
            "  python -m total_recall recall abc123 --db ~/.myproject.db"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_recall.add_argument("id", metavar="MEMORY_ID",
                          help="UUID of the memory to fetch")
    p_recall.add_argument("--db", default=None, metavar="PATH",
                          help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")

    # update
    p_update = sub.add_parser(
        "update",
        help="Rewrite a memory's text and re-embed it",
        description=(
            "Replace the text of an existing memory and regenerate its embedding.\n\n"
            "Useful for correcting wrong indexing, updating stale documentation,\n"
            "or adding context to a stored fact.\n\n"
            "Examples:\n"
            "  python -m total_recall update <memory-id> 'corrected text here'\n"
            "  python -m total_recall update abc123 'new text' --db ~/.myproject.db"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_update.add_argument("id", metavar="MEMORY_ID",
                          help="UUID of the memory to update")
    p_update.add_argument("text", metavar="NEW_TEXT",
                          help="Replacement text for the memory")
    p_update.add_argument("--db", default=None, metavar="PATH",
                          help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")

    # delete
    p_delete = sub.add_parser(
        "delete",
        help="Delete a memory by ID or by fuzzy search",
        description=(
            "Permanently remove one memory from the database.\n\n"
            "You can identify the memory by its UUID (from 'recall' or 'search')\n"
            "or by a search query — total-recall will find the best match and\n"
            "prompt for confirmation before deleting.\n\n"
            "Use 'forget' to delete *all* memories above a similarity threshold.\n"
            "Use 'decay' to evict cold memories by Ebbinghaus score.\n\n"
            "Examples:\n"
            "  total-recall delete abc123\n"
            "  total-recall delete abc123 --yes\n"
            "  total-recall delete --query 'JWT refresh token decision'\n"
            "  total-recall delete --query 'old postgres note' --yes"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _grp_del = p_delete.add_mutually_exclusive_group(required=True)
    _grp_del.add_argument("id", nargs="?", default=None, metavar="MEMORY_ID",
                          help="UUID of the memory to delete")
    _grp_del.add_argument("--query", default=None, metavar="TEXT",
                          help="Find and delete the top-matching memory for this query")
    p_delete.add_argument("--yes", action="store_true",
                          help="Skip confirmation prompt")
    p_delete.add_argument("--db", default=None, metavar="PATH",
                          help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")

    # pin / unpin
    for _pcmd, _phelp in (
        ("pin",   "Protect a memory from decay/eviction"),
        ("unpin", "Remove decay protection from a memory"),
    ):
        _pp = sub.add_parser(
            _pcmd,
            help=_phelp,
            description=(
                f"{_phelp}.\n\n"
                "A pinned memory is skipped by 'decay' and 'forget' — useful for\n"
                "anchoring key decisions, reference notes, or project constants.\n\n"
                "Examples:\n"
                f"  total-recall {_pcmd} <memory-id>\n"
                f"  total-recall search 'JWT secret' | head  # to find an ID\n"
                f"  total-recall {_pcmd} abc123ef..."
            ),
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        _pp.add_argument("id", metavar="MEMORY_ID", help="UUID of the memory")
        _pp.add_argument("--db", default=None, metavar="PATH",
                         help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")

    # tags
    p_tags = sub.add_parser(
        "tags",
        help="List all tags and their memory counts",
        description=(
            "Show every distinct tag stored in the database along with how many\n"
            "memories carry that tag.  Covers both user-supplied --tag values and\n"
            "auto_context labels assigned by the live-sync chunker.\n\n"
            "Use this before 'search --tag <TAG>' to discover what tags exist.\n\n"
            "Examples:\n"
            "  total-recall tags\n"
            "  total-recall tags --db ~/.myproject.db\n"
            "  total-recall tags --tier semantic"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_tags.add_argument("--db", default=None, metavar="PATH",
                        help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_tags.add_argument("--tier", default=None,
                        choices=["working", "episodic", "semantic"],
                        help="Filter to a specific tier")
    p_tags.add_argument("--user-only", action="store_true", default=False,
                        help="Show only explicit --tag values; hide auto_context labels")

    # find-dupes
    p_dupes = sub.add_parser(
        "find-dupes",
        help="Find near-duplicate memory clusters",
        description=(
            "Scan for memories with cosine similarity above a threshold and\n"
            "group them into duplicate clusters.  Useful before running\n"
            "'consolidate' or 'sleep' to understand what will be merged.\n\n"
            "The scan checks the N most-recent memories (--limit) rather than\n"
            "all memories to stay fast.  Increase --limit for a thorough sweep.\n\n"
            "Examples:\n"
            "  total-recall find-dupes\n"
            "  total-recall find-dupes --threshold 0.88\n"
            "  total-recall find-dupes --limit 500 --tier episodic\n"
            "  total-recall find-dupes --delete --yes    # auto-delete duplicates"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_dupes.add_argument("--threshold", type=float, default=0.92, metavar="FLOAT",
                         help="Cosine similarity floor for duplicate detection  (default: 0.92)")
    p_dupes.add_argument("--limit", type=int, default=200, metavar="N",
                         help="Number of recent memories to scan  (default: 200)")
    p_dupes.add_argument("--tier", default=None,
                         choices=["working", "episodic", "semantic"],
                         help="Restrict scan to one tier  (default: all)")
    p_dupes.add_argument("--delete", action="store_true",
                         help="Auto-delete all but the highest-access duplicate in each cluster")
    p_dupes.add_argument("--yes", action="store_true",
                         help="Skip confirmation when --delete is set")
    p_dupes.add_argument("--db", default=None, metavar="PATH",
                         help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")

    # reset-counts
    p_reset = sub.add_parser(
        "reset-counts",
        help="Zero access counts  —  repair search-touch inflation",
        description=(
            "Reset access_count and last_accessed_at for all memories (or a list\n"
            "of specific IDs).  Use this to repair inflated access counts caused\n"
            "by the legacy behavior where every search result bumped the count.\n\n"
            "After reset, 'warmup' will surface memories by recency instead of\n"
            "the inflated search-artifact counts.\n\n"
            "Examples:\n"
            "  python -m total_recall reset-counts\n"
            "  python -m total_recall reset-counts --yes\n"
            "  python -m total_recall reset-counts --ids abc123 def456"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_reset.add_argument("--db", default=None, metavar="PATH",
                         help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_reset.add_argument("--ids", nargs="+", default=None, metavar="ID",
                         help="Specific memory IDs to reset  (default: all memories)")
    p_reset.add_argument("--yes", action="store_true",
                         help="Skip confirmation prompt")

    # sleep
    p_sleep = sub.add_parser(
        "sleep",
        help="Episodic consolidation — promote best memories to semantic",
        description=(
            "Run the heuristic sleep cycle on the episodic tier.\n\n"
            "Pass 1  Graduated promotion: episodic memories accessed >= --min-accessed\n"
            "         times are promoted directly to semantic.\n"
            "Pass 2  Cluster compaction: near-duplicate episodic memories are clustered\n"
            "         by cosine similarity (threshold = --threshold).  The highest-access\n"
            "         survivor is promoted to semantic; the rest are deleted with their\n"
            "         IDs logged in the survivor's metadata.\n\n"
            "No LLM required.  Safe to run at any time — idempotent on subsequent runs.\n\n"
            "WHEN TO USE vs alternatives:\n"
            "  sleep            — you have many episodic memories and want the\n"
            "                     most-accessed ones promoted.  No LLM needed.\n"
            "  consolidate      — removes strict near-duplicates (cosine >= 0.92).\n"
            "                     Complementary: run consolidate first, then sleep.\n"
            "  consolidate-llm  — like sleep but uses an LLM to synthesise clusters\n"
            "                     into richer semantic summaries.\n"
            "  decay            — removes cold memories by time/access score.\n"
            "                     Different goal: frees space rather than promoting.\n\n"
            "Examples:\n"
            "  python -m total_recall sleep\n"
            "  python -m total_recall sleep --db ~/.myproject.db\n"
            "  python -m total_recall sleep --threshold 0.92 --min-accessed 5"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_sleep.add_argument("--db", default=None, metavar="PATH",
                         help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_sleep.add_argument("--threshold", type=float, default=0.88, metavar="FLOAT",
                         help="Cosine similarity for duplicate detection  (default: 0.88)")
    p_sleep.add_argument("--min-accessed", type=int, default=3, metavar="N",
                         dest="min_accessed",
                         help="Promote episodic memories accessed >= N times  (default: 3)")

    # forget
    p_forget_stale = sub.add_parser(
        "decay",
        help="Ebbinghaus decay — evict stale working/episodic memories",
        description=(
            "Score memories by importance = tanh(access_count/5) × exp(-idle_days/half_life).\n\n"
            "Memories whose score falls below --threshold are evicted.  Semantic tier is\n"
            "excluded by default — it is the long-term store.\n\n"
            "WHEN TO USE vs alternatives:\n"
            "  decay            — you want to evict cold, low-access memories to\n"
            "                     reclaim space.  Always --dry-run first.\n"
            "  forget 'topic'   — you know the specific stale topic to remove.\n"
            "  sleep            — you want to keep valuable memories but promote\n"
            "                     episodics to semantic (opposite goal to decay).\n"
            "  clear --tier     — nuclear option: wipe an entire tier at once.\n\n"
            "Use --dry-run to preview what would be evicted without deleting anything.\n\n"
            "Examples:\n"
            "  python -m total_recall decay --dry-run\n"
            "  python -m total_recall decay --half-life 14\n"
            "  python -m total_recall decay --tiers working episodic --threshold 0.1"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_forget_stale.add_argument("--db", default=None, metavar="PATH",
                                help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_forget_stale.add_argument("--half-life", type=float, default=30.0, metavar="DAYS",
                                dest="half_life",
                                help="Recency half-life in days  (default: 30)")
    p_forget_stale.add_argument("--threshold", type=float, default=0.05, metavar="FLOAT",
                                help="Importance threshold — evict below this  (default: 0.05)")
    p_forget_stale.add_argument("--tiers", nargs="+", default=None,
                                metavar="TIER",
                                help="Tiers to scan  (default: working episodic)")
    p_forget_stale.add_argument("--dry-run", action="store_true",
                                dest="dry_run",
                                help="Preview candidates without deleting")

    # consolidate-llm
    p_llm_cons = sub.add_parser(
        "consolidate-llm",
        help="LLM-powered consolidation — summarise episodic clusters with an LLM",
        description=(
            "Cluster episodic memories by cosine similarity, call an LLM to\n"
            "synthesise each cluster into one canonical semantic memory, then\n"
            "delete the originals.\n\n"
            "WHEN TO USE vs alternatives:\n"
            "  consolidate-llm  — best quality dedup; needs Ollama or OpenAI.\n"
            "                     Use when sleep output feels too fragmented.\n"
            "  sleep            — no LLM required; heuristic promotion only.\n"
            "                     Use for daily maintenance without API calls.\n"
            "  consolidate      — cosine-only dedup, no synthesis, fastest.\n"
            "                     Use after bulk indexing to drop exact duplicates.\n\n"
            "The LLM is specified via --model (Ollama) or --openai (OpenAI).  Use\n"
            "--dry-run to see the cluster plan without making any changes.\n\n"
            "Examples:\n"
            "  python -m total_recall consolidate-llm --dry-run\n"
            "  python -m total_recall consolidate-llm --model llama3\n"
            "  python -m total_recall consolidate-llm --openai gpt-4o-mini\n"
            "  python -m total_recall consolidate-llm --model mistral --threshold 0.85"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_llm_cons.add_argument("--db", default=None, metavar="PATH",
                            help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_llm_cons.add_argument("--threshold", type=float, default=0.88, metavar="FLOAT",
                            help="Cosine similarity threshold for clustering  (default: 0.88)")
    p_llm_cons.add_argument("--min-cluster", type=int, default=2, metavar="N",
                            dest="min_cluster",
                            help="Minimum cluster size to consolidate  (default: 2)")
    p_llm_cons.add_argument("--tier", default="episodic", metavar="TIER",
                            help="Tier to consolidate  (default: episodic)")
    p_llm_cons.add_argument("--model", default=None, metavar="MODEL",
                            help="Ollama model name, e.g. llama3, mistral")
    p_llm_cons.add_argument("--openai", default=None, metavar="MODEL",
                            dest="openai_model",
                            help="OpenAI model name, e.g. gpt-4o-mini")
    p_llm_cons.add_argument("--dry-run", action="store_true", dest="dry_run",
                            help="Show cluster plan without making any changes")

    # demo
    p_demo = sub.add_parser("demo", help="★  Try it: a made-up startup backlog, and the board opened on it",
                            description="Create a demo backlog (two products, agents at work, decisions waiting) and open the board on it.\n"
                                        "Nothing of yours is read or written. Example: total-recall demo  (then http://localhost:7331/board)",
                            formatter_class=argparse.RawDescriptionHelpFormatter)
    p_demo.add_argument("--db", default=str(Path.home() / ".local" / "share" / "total-recall" / "demo.db"), help="where the demo backlog lives")
    p_demo.add_argument("--port", type=int, default=7331)
    p_demo.add_argument("--host", default="127.0.0.1")
    p_demo.add_argument("--fresh", action="store_true", help="start the demo backlog over")
    p_demo.add_argument("--no-browser", action="store_true", dest="no_browser")

    # explore
    p_explore = sub.add_parser(
        "explore",
        help="★  Open the board (the inbox, the backlog, the vision page) on a Total Recall database",
        description=(
            "Open the board and the inbox on a Total Recall database: http://localhost:7331/board.\n\n"
            "The inbox (what needs you, ranked by what an answer frees) opens first; the board shows every card,\n"
            "Settings invites your team. / goes to the board. The optional memory library's explorer is at /memory.\n\n"
            "Point it at the same file as the Hive. Started right after `hive start`, it waits up to 10 s for the\n"
            "Hive to create the database, then creates an empty one itself.\n\n"
            "Examples:\n"
            "  total-recall explore --db ~/team.db\n"
            "  total-recall explore --db ~/team.db --port 8080 --host 0.0.0.0\n"
            "  total-recall explore --force   # restart if already running"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_explore.add_argument(
        "--db", default=None, metavar="PATH",
        help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)",
    )
    p_explore.add_argument(
        "--port", type=int, default=7331,
        help="HTTP port  (default: 7331)",
    )
    p_explore.add_argument(
        "--host", default="127.0.0.1",
        help="Bind address  (default: 127.0.0.1; use 0.0.0.0 to expose on LAN)",
    )
    p_explore.add_argument(
        "--force", action="store_true",
        help="Kill any process already using the port and restart",
    )
    p_explore.add_argument(
        "--no-browser", action="store_true", dest="no_browser",
        help="Do not auto-open the dashboard in the default browser",
    )
    p_explore.add_argument(
        "--hive", default=None, metavar="URL",
        help="The Hive's address as your teammates reach it, for their join line and agent settings (default: $TR_HIVE_PUBLIC_URL)",
    )

    # ── hive-server ───────────────────────────────────────────────────────────
    p_hive = sub.add_parser(
        "hive-server",
        help="★  Start the Hive Mind server  —  shared memory for teams",
        description=(
            "Start the Total Recall Hive Mind — a centralised memory server\n"
            "that any number of developers can connect to from their IDEs.\n\n"
            "Features:\n"
            "  · REST API  (store, search, stats)\n"
            "  · SSE live-update feed  (/api/stream)\n"
            "  · MCP over SSE  (/mcp/sse) — plug straight into VS Code / Cursor\n"
            "  · Bearer-token auth  (HIVE_SECRET env var)\n"
            "  · Async write queue  — handles 50+ concurrent thin-client syncs\n\n"
            "Examples:\n"
            "  total-recall hive-server --db ~/.total_recall_self.db\n"
            "  total-recall hive-server --db /data/team.db --port 8000 --host 0.0.0.0\n"
            "  HIVE_SECRET=s3cr3t total-recall hive-server\n\n"
            "Thin client (on each developer's machine):\n"
            "  total-recall live-sync ./src --hive-url http://hive.local:8000\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_hive.add_argument(
        "--db", default=None, metavar="PATH",
        help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)",
    )
    p_hive.add_argument(
        "--port", type=int, default=8000,
        help="HTTP port  (default: 8000)",
    )
    p_hive.add_argument(
        "--host", default="127.0.0.1",
        help="Bind address  (default: 127.0.0.1; use 0.0.0.0 to serve a team)",
    )
    p_hive.add_argument(
        "--secret", default="",
        help="Bearer token for auth. Overrides HIVE_SECRET env var.",
    )
    p_hive.add_argument(
        "--no-browser", action="store_true", dest="no_browser",
        help="Do not auto-open the API docs in a browser on startup",
    )
    p_hive.add_argument(
        "--log-level", default="info",
        choices=["debug", "info", "warning", "error"],
        help="Uvicorn log level  (default: info)",
    )

    # ── hive-status ───────────────────────────────────────────────────────────
    p_hive_status = sub.add_parser(
        "hive-status",
        help="Check connectivity to a running Hive Mind server",
        description=(
            "Ping a Hive Mind server and display its memory statistics.\n\n"
            "Examples:\n"
            "  total-recall hive-status\n"
            "  total-recall hive-status --url http://hive.corp.local:8000\n"
            "  HIVE_TOKEN=s3cr3t total-recall hive-status\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_hive_status.add_argument(
        "--url", default="",
        metavar="URL",
        help="Hive Mind server URL (default: HIVE_URL env or http://127.0.0.1:8000)",
    )

    # ── task ──────────────────────────────────────────────────────────────────
    p_task = sub.add_parser(
        "task",
        help="Manage the autonomous task backlog",
        description=(
            "Add, list, update, and remove tasks from the dream-cycle backlog.\n\n"
            "Tasks progress through:  todo → in-progress → needs-review → done\n"
            "                                            ↘ rejected\n\n"
            "The DreamSandbox picks 'todo' tasks during idle cycles, drafts the\n"
            "code on a git branch, and moves the task to 'needs-review'.\n\n"
            "Examples:\n"
            "  python -m total_recall task add \"Draft connection pool\"\n"
            "  python -m total_recall task add \"Refactor auth\" --priority 1 --description \"Use v2 API\"\n"
            "  python -m total_recall task list\n"
            "  python -m total_recall task list --status needs-review\n"
            "  python -m total_recall task done  <id>\n"
            "  python -m total_recall task reject <id> --reason \"out of scope\"\n"
            "  python -m total_recall task update <id> --priority 3\n"
            "  python -m total_recall task rm <id>\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_task.add_argument("--db", default=None, metavar="PATH")
    task_sub = p_task.add_subparsers(dest="task_cmd", metavar="SUBCOMMAND")

    # task add
    p_task_add = task_sub.add_parser("add", help="Add a new task to the backlog")
    p_task_add.add_argument("title", help="Short task title")
    p_task_add.add_argument("--description", "-d", default="", help="Full task spec")
    p_task_add.add_argument("--priority", "-p", type=int, default=10,
                            help="Priority (lower = sooner, default 10)")

    # task list
    p_task_list = task_sub.add_parser("list", help="List tasks")
    p_task_list.add_argument("--status", default=None, metavar="STATUS",
                             choices=["todo", "in-progress", "needs-review", "done", "rejected"],
                             help="Filter by status")

    # task done
    p_task_done = task_sub.add_parser("done", help="Mark a task as done")
    p_task_done.add_argument("id", help="Task ID")

    # task reject
    p_task_reject = task_sub.add_parser("reject", help="Mark a task as rejected")
    p_task_reject.add_argument("id", help="Task ID")
    p_task_reject.add_argument("--reason", default="", help="Optional reason")

    # task update
    p_task_update = task_sub.add_parser("update", help="Update a task's fields")
    p_task_update.add_argument("id", help="Task ID")
    p_task_update.add_argument("--status", default=None,
                               choices=["todo", "in-progress", "needs-review", "done", "rejected"])
    p_task_update.add_argument("--priority", "-p", type=int, default=None)
    p_task_update.add_argument("--description", "-d", default=None)

    # task rm
    p_task_rm = task_sub.add_parser("rm", help="Permanently delete a task")
    p_task_rm.add_argument("id", help="Task ID")
    p_task_rm.add_argument("--yes", "-y", action="store_true", help="Skip confirmation")

    # ── morning-report ────────────────────────────────────────────────────────
    p_morning = sub.add_parser(
        "morning-report",
        help="Show dream-session summaries from the last N hours",
        description=(
            "Display what the background dreaming daemon did while the system\n"
            "was idle: memory consolidation stats and any autonomous task drafts.\n\n"
            "If a dream branch is waiting for review, you will see its name here.\n"
            "Use 'approve' or 'reject' to act on it.\n\n"
            "Examples:\n"
            "  python -m total_recall morning-report\n"
            "  python -m total_recall morning-report --hours 24\n"
            "  python -m total_recall morning-report --db ~/.total_recall_self.db"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_morning.add_argument("--db", default=None, metavar="PATH")
    p_morning.add_argument("--hours", type=float, default=8.0,
                           help="Look back this many hours  (default: 8)")

    # ── approve ───────────────────────────────────────────────────────────────
    p_approve = sub.add_parser(
        "approve",
        help="Merge a dream branch into the current branch",
        description=(
            "Merge a branch created by the dreaming daemon into the current branch\n"
            "after your manual review.  The dream branch is deleted after merge.\n\n"
            "Examples:\n"
            "  python -m total_recall approve dream/20260528-0300\n"
            "  python -m total_recall approve dream/20260528-0300 --repo /path/to/repo"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_approve.add_argument("branch", help="Dream branch name, e.g. dream/20260528-0300")
    p_approve.add_argument("--repo", default=".", metavar="PATH",
                           help="Git repo root  (default: current directory)")
    p_approve.add_argument("--db", default=None, metavar="PATH")

    # ── reject ────────────────────────────────────────────────────────────────
    p_reject = sub.add_parser(
        "reject",
        help="Delete a dream branch without merging",
        description=(
            "Discard a branch created by the dreaming daemon.  The branch is deleted\n"
            "and a rejection note is stored in memory so the system learns not to\n"
            "re-attempt the same task.\n\n"
            "Examples:\n"
            "  python -m total_recall reject dream/20260528-0300\n"
            "  python -m total_recall reject dream/20260528-0300 --reason 'wrong approach'"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_reject.add_argument("branch", help="Dream branch name, e.g. dream/20260528-0300")
    p_reject.add_argument("--repo", default=".", metavar="PATH",
                          help="Git repo root  (default: current directory)")
    p_reject.add_argument("--reason", default="", metavar="TEXT",
                          help="Optional reason stored in memory")
    p_reject.add_argument("--db", default=None, metavar="PATH")

    # ── dream ─────────────────────────────────────────────────────────────────
    p_dream = sub.add_parser(
        "dream",
        help="Start the background REM/dream scheduler  (idle-triggered)",
        description=(
            "Launch the DreamScheduler daemon.  After --idle-minutes of no activity\n"
            "it automatically runs a REM cycle (memory consolidation + optional\n"
            "autonomous task drafting).\n\n"
            "Pass --once to run a single dream cycle immediately and exit.\n\n"
            "Examples:\n"
            "  python -m total_recall dream              # idle daemon, Ctrl-C to stop\n"
            "  python -m total_recall dream --once       # one REM pass then exit\n"
            "  python -m total_recall dream --idle 5     # trigger after 5 idle minutes\n"
            "  python -m total_recall dream --mode sleep # only memory consolidation"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_dream.add_argument("--db", default=None, metavar="PATH")
    p_dream.add_argument(
        "--idle", type=float, default=20.0, metavar="MINUTES",
        help="Minutes of inactivity before triggering a dream  (default: 20)",
    )
    p_dream.add_argument(
        "--mode", choices=["rem", "sleep", "deep"], default="rem",
        help="rem = full REM cycle, sleep = consolidation only  (default: rem)",
    )
    p_dream.add_argument(
        "--once", action="store_true",
        help="Run one dream cycle immediately then exit",
    )
    p_dream.add_argument(
        "--ollama", default=None, metavar="MODEL",
        help="Local Ollama model name, e.g. llama3  (requires Ollama running)",
    )
    p_dream.add_argument(
        "--openai", default=None, metavar="MODEL",
        help="OpenAI model id, e.g. gpt-4o  (requires OPENAI_API_KEY)",
    )
    p_dream.add_argument(
        "--repo", default=".", metavar="PATH",
        help="Git repo root for code-patching tasks  (default: current dir)",
    )
    p_dream.add_argument(
        "--duration", type=float, default=8.0, metavar="HOURS",
        help="Deep-dream total run time in hours  (default: 8, mode=deep only)",
    )
    p_dream.add_argument(
        "--interval", type=float, default=5.0, metavar="MINUTES",
        help="Minutes between deep-dream sub-cycles  (default: 5)",
    )
    p_dream.add_argument(
        "--parallel", type=int, default=3, metavar="N",
        help="Max parallel enrichment workers  (default: 3)",
    )
    p_dream.add_argument(
        "--backlog", action="store_true", default=None,
        help=(
            "After each sleep consolidation, also run the backlog agent "
            "(Claude).  Auto-enabled when ANTHROPIC_API_KEY is set."
        ),
    )
    p_dream.add_argument(
        "--no-backlog", action="store_false", dest="backlog",
        help="Disable backlog agent even when ANTHROPIC_API_KEY is set.",
    )
    p_dream.add_argument(
        "--max-backlog", type=int, default=5, metavar="N",
        help="Max backlog items per sleep cycle  (default: 5)",
    )
    p_dream.add_argument(
        "--backlog-model", default="claude-sonnet-4-5", metavar="MODEL",
        help="Claude model for backlog analysis  (default: claude-sonnet-4-5)",
    )

    p_dream.add_argument(
        "--force", action="store_true", default=False,
        help="Bypass the one-session-per-hour rate limit.",
    )
    p_dream.add_argument(
        "--dry-run", action="store_true", default=False, dest="dry_run",
        help="Show what would be stored/committed without writing anything.",
    )

    # ── dream subcommands  (consolidated autonomous-agent namespace) ──────────
    dream_sub = p_dream.add_subparsers(dest="dream_cmd")

    # dream backlog  (replaces top-level backlog-run)
    p_dream_backlog = dream_sub.add_parser(
        "backlog", help="Run the autonomous backlog agent through open tasks",
    )
    p_dream_backlog.add_argument("--db", default=argparse.SUPPRESS, metavar="PATH")
    p_dream_backlog.add_argument("--model", default="claude-sonnet-4-5", metavar="MODEL",
                                 help="Claude model  (default: claude-sonnet-4-5)")
    p_dream_backlog.add_argument("--max", default=0, type=int, metavar="N",
                                 help="Max tasks to process (0 = all)")
    p_dream_backlog.add_argument("--pause", default=1.0, type=float, metavar="SECONDS",
                                 help="Seconds to pause between tasks  (default: 1)")
    p_dream_backlog.add_argument("--mark-done", action="store_true", dest="mark_done",
                                 help="Mark each task done after analysis")
    p_dream_backlog.add_argument("--dry-run", action="store_true", dest="dry_run",
                                 help="Preview without calling the API")
    p_dream_backlog.add_argument("--stop-on-error", action="store_true", dest="stop_on_error",
                                 help="Halt on first API error instead of skipping")
    p_dream_backlog.add_argument("--key", default=None, metavar="API_KEY",
                                 help="Anthropic API key (overrides ANTHROPIC_API_KEY)")

    # dream approve  (replaces top-level approve)
    p_dream_approve = dream_sub.add_parser(
        "approve", help="Merge a dream branch into the current branch",
    )
    p_dream_approve.add_argument("branch", help="Dream branch, e.g. dream/20260528-0300")
    p_dream_approve.add_argument("--repo", default=".", metavar="PATH",
                                 help="Git repo root  (default: .)")
    p_dream_approve.add_argument("--db", default=argparse.SUPPRESS, metavar="PATH")

    # dream reject  (replaces top-level reject)
    p_dream_reject = dream_sub.add_parser(
        "reject", help="Delete a dream branch without merging",
    )
    p_dream_reject.add_argument("branch", help="Dream branch, e.g. dream/20260528-0300")
    p_dream_reject.add_argument("--repo", default=".", metavar="PATH",
                                help="Git repo root  (default: .)")
    p_dream_reject.add_argument("--reason", default="", metavar="TEXT",
                                help="Optional reason stored in memory")
    p_dream_reject.add_argument("--db", default=argparse.SUPPRESS, metavar="PATH")

    # dream report  (replaces top-level morning-report)
    p_dream_report = dream_sub.add_parser(
        "report", help="Show dream-session summaries from the last N hours",
    )
    p_dream_report.add_argument("--db", default=argparse.SUPPRESS, metavar="PATH")
    p_dream_report.add_argument("--hours", type=float, default=8.0,
                                help="Look-back window  (default: 8 hours)")

    # dream log  (replaces top-level dream-log)
    p_dream_log_ns = dream_sub.add_parser(
        "log", help="Query and interpret the structured dream activity log",
    )
    p_dream_log_ns.add_argument("--db", default=argparse.SUPPRESS, metavar="PATH")
    dream_log_sub = p_dream_log_ns.add_subparsers(dest="dream_log_cmd")

    p_dl_show = dream_log_sub.add_parser("show", help="Show recent dream events")
    p_dl_show.add_argument("--days",  type=float, default=7.0, help="Look-back window in days")
    p_dl_show.add_argument("--type",  default=None, metavar="EVENT_TYPE")
    p_dl_show.add_argument("--limit", type=int, default=200)

    p_dl_stats = dream_log_sub.add_parser("stats", help="Aggregate stats over a time window")
    p_dl_stats.add_argument("--days", type=float, default=7.0)

    p_dl_interp = dream_log_sub.add_parser("interpret", help="AI narrative of dream activity")
    p_dl_interp.add_argument("--days",  type=float, default=7.0)
    p_dl_interp.add_argument("--model", default=None, metavar="MODEL")

    # dream prompt  (replaces top-level log-prompt)
    p_dream_prompt = dream_sub.add_parser(
        "prompt", help="Log a user prompt to memory for dream-cycle curation",
    )
    p_dream_prompt.add_argument("text", nargs="+", help="Prompt text to log")
    p_dream_prompt.add_argument("--db",      default=argparse.SUPPRESS,  metavar="PATH")
    p_dream_prompt.add_argument("--source",  default="cli", help="Source label  (default: cli)")
    p_dream_prompt.add_argument("--session", default="",    help="Optional session ID")

    # ─────────────────────────────────────────────────────────────────────────
    # Deprecated top-level aliases — kept for backward compat, hidden from help
    p_backlog_run = sub.add_parser(
        "backlog-run",
        help="Autonomous backlog agent — calls Claude in a loop to plan each item",
        description=(
            "Work through the open backlog autonomously using Claude.\n"
            "Requires ANTHROPIC_API_KEY to be set in your environment.\n\n"
            "Examples:\n"
            "  total-recall backlog-run --dry-run\n"
            "  total-recall backlog-run --max 3\n"
            "  total-recall backlog-run --mark-done --pause 2\n"
            "  total-recall backlog-run --model claude-opus-4-5"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_backlog_run.add_argument("--db", default=None, metavar="PATH",
                               help="Path to .db file  (default: ~/.total_recall.db)")
    p_backlog_run.add_argument("--model", default="claude-sonnet-4-5", metavar="MODEL",
                               help="Claude model id  (default: claude-sonnet-4-5)")
    p_backlog_run.add_argument("--max", default=0, type=int, metavar="N",
                               help="Max items to process (0 = all)")
    p_backlog_run.add_argument("--pause", default=1.0, type=float, metavar="SECONDS",
                               help="Seconds to pause between items  (default: 1)")
    p_backlog_run.add_argument("--mark-done", action="store_true",
                               help="Mark each item done after Claude analyses it")
    p_backlog_run.add_argument("--dry-run", action="store_true",
                               help="Preview items without calling the API")
    p_backlog_run.add_argument("--stop-on-error", action="store_true",
                               help="Halt on first API error instead of skipping")
    p_backlog_run.add_argument("--key", default=None, metavar="API_KEY",
                               help="Anthropic API key (overrides ANTHROPIC_API_KEY)")

    # ── dream-log ─────────────────────────────────────────────────────────────
    p_dlog = sub.add_parser(
        "dream-log",
        help="Query and interpret the structured dream activity log",
    )
    p_dlog.add_argument("--db", default=None, metavar="PATH")
    dlog_sub = p_dlog.add_subparsers(dest="log_cmd")

    p_dlog_show = dlog_sub.add_parser("show", help="Show recent dream events")
    p_dlog_show.add_argument("--days",  type=float, default=7.0, help="Look-back window in days")
    p_dlog_show.add_argument("--type",  default=None, metavar="EVENT_TYPE",
                             help="Filter to a specific event type")
    p_dlog_show.add_argument("--limit", type=int, default=200, help="Max events to show")

    p_dlog_stats = dlog_sub.add_parser("stats", help="Aggregate stats over a time window")
    p_dlog_stats.add_argument("--days", type=float, default=7.0)

    p_dlog_interp = dlog_sub.add_parser(
        "interpret", help="AI narrative interpretation of dream activity"
    )
    p_dlog_interp.add_argument("--days",  type=float, default=7.0)
    p_dlog_interp.add_argument("--model", default=None, metavar="MODEL",
                               help="LLM model to use for interpretation")

    p_log = sub.add_parser(
        "log-prompt",
        help="(opt-in) Log a user prompt to memory for dream-cycle curation",
    )
    p_log.add_argument("text", nargs="+", help="Prompt text to log")
    p_log.add_argument("--db",      default=None,        metavar="PATH")
    p_log.add_argument("--source",  default="cli",       help="Source label (default: cli)")
    p_log.add_argument("--session", default="",          help="Optional session ID")

    # ── secret ────────────────────────────────────────────────────────────────
    p_secret = sub.add_parser(
        "secret",
        help="Manage encrypted machine-local secrets (API keys, tokens)",
        description=(
            "Store API keys and tokens in an AES-encrypted file at\n"
            "~/.config/total-recall/secrets.enc\n\n"
            "The file is encrypted with a key derived from your machine-id — it\n"
            "is unreadable on any other machine and survives repo wipes.\n\n"
            "Secrets are injected into the environment at server startup so all\n"
            "existing code (GITHUB_TOKEN, ANTHROPIC_API_KEY, etc.) just works.\n\n"
            "Examples:\n"
            "  total-recall secret set GITHUB_TOKEN ghp_xxxxxxxxxxxx\n"
            "  total-recall secret list\n"
            "  total-recall secret get  GITHUB_TOKEN\n"
            "  total-recall secret delete GITHUB_TOKEN\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    secret_sub = p_secret.add_subparsers(dest="secret_cmd", metavar="SUBCOMMAND")

    p_sec_set = secret_sub.add_parser("set", help="Store or update a secret")
    p_sec_set.add_argument("name",  help="Secret name, e.g. GITHUB_TOKEN")
    p_sec_set.add_argument("value", nargs="?", default=None,
                           help="Secret value.  Omit to read from stdin (safer).")

    p_sec_get = secret_sub.add_parser("get", help="Print a stored secret value")
    p_sec_get.add_argument("name", help="Secret name")

    p_sec_del = secret_sub.add_parser("delete", help="Remove a stored secret")
    p_sec_del.add_argument("name", help="Secret name")

    secret_sub.add_parser("list", help="List all stored secret names (values masked)")

    # ── vision ────────────────────────────────────────────────────────────────
    p_vision = sub.add_parser(
        "vision",
        help="Vision-driven development: set, check, and auto-generate tasks from your vision",
        description=(
            "Wire your project vision into the memory store and dream engine.\n\n"
            "Vision is stored with tag __vision__ in the semantic tier.  The\n"
            "VisionAligner uses it to accept/reject every dream task.  The\n"
            "latent intent profile steers prioritization based on your behavior.\n\n"
            "Examples:\n"
            "  total-recall vision set vision.md\n"
            "  total-recall vision set --text 'Build the best memory engine'\n"
            "  total-recall vision show\n"
            "  total-recall vision check 'Add WebSocket support'\n"
            "  total-recall vision tasks --dry-run\n"
            "  total-recall vision tasks --ollama llama3:8b\n"
            "  total-recall vision dream --duration 8 --ollama llama3:8b\n"
            "  total-recall vision history\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_vision.add_argument("--db", default=None, metavar="PATH")
    vision_sub = p_vision.add_subparsers(dest="vision_cmd", metavar="SUBCOMMAND")

    # vision set
    p_vis_set = vision_sub.add_parser("set", help="Ingest a vision file or text into memory")
    p_vis_set.add_argument("file", nargs="?", default=None,
                           help="Path to vision.md (or any markdown file)")
    p_vis_set.add_argument("--text", default=None,
                           help="Inline vision text (alternative to file)")

    # vision show
    vision_sub.add_parser("show", help="Display the active vision")

    # vision history
    vision_sub.add_parser("history", help="Show all stored vision versions")

    # vision check
    p_vis_check = vision_sub.add_parser(
        "check", help="Check whether a task aligns with the current vision"
    )
    p_vis_check.add_argument("task", help="Task title to check")
    p_vis_check.add_argument("--description", "-d", default="", help="Optional task description")
    p_vis_check.add_argument("--repo", default=".", metavar="PATH",
                             help="Git repo root (default: .)")

    # vision tasks
    p_vis_tasks = vision_sub.add_parser(
        "tasks", help="Generate backlog tasks from the vision (LLM required)"
    )
    p_vis_tasks.add_argument("--dry-run", action="store_true", dest="dry_run",
                             help="Preview without writing to backlog")
    p_vis_tasks.add_argument("--ollama", default=None, metavar="MODEL",
                             help="Ollama model to use, e.g. llama3:8b")
    p_vis_tasks.add_argument("--max", type=int, default=8, dest="max_tasks",
                             help="Max tasks to generate (default: 8)")
    p_vis_tasks.add_argument("--repo", default=".", metavar="PATH")

    # vision dream
    p_vis_dream = vision_sub.add_parser(
        "dream",
        help="Generate vision tasks then start the dream engine (one-shot or daemon)"
    )
    p_vis_dream.add_argument("--ollama", default=None, metavar="MODEL",
                             help="Ollama model for both task generation and dream enrichment")
    p_vis_dream.add_argument("--duration", type=float, default=8.0, metavar="HOURS",
                             help="Deep dream duration in hours (default: 8)")
    p_vis_dream.add_argument("--mode", choices=["rem", "sleep", "deep"], default="rem")
    p_vis_dream.add_argument("--once", action="store_true",
                             help="Single dream cycle then exit")
    p_vis_dream.add_argument("--repo", default=".", metavar="PATH")
    p_vis_dream.add_argument("--dry-run", action="store_true", dest="dry_run",
                             help="Dry-run task generation (dream engine still runs)")
    p_vis_dream.add_argument("--max", type=int, default=8, dest="max_tasks",
                             help="Max tasks to generate before dreaming (default: 8)")

    # ── intent ────────────────────────────────────────────────────────────────
    p_intent = sub.add_parser(
        "intent",
        help="Latent intent: synthesize and inspect the behavioral fingerprint",
        description=(
            "The latent intent profile captures what you ACTUALLY prioritize\n"
            "through behavior — access patterns, dream approvals/rejections,\n"
            "recurring prompts, pinned memories.\n\n"
            "It steers the VisionAligner alongside the written vision,\n"
            "weighting tasks toward your current development phase.\n\n"
            "Examples:\n"
            "  total-recall intent show\n"
            "  total-recall intent update --ollama llama3:8b\n"
            "  total-recall intent diff --ollama llama3:8b\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_intent.add_argument("--db", default=None, metavar="PATH")
    intent_sub = p_intent.add_subparsers(dest="intent_cmd", metavar="SUBCOMMAND")

    # intent show
    intent_sub.add_parser("show", help="Display the current latent intent profile")

    # intent update
    p_int_update = intent_sub.add_parser(
        "update", help="Synthesize a new latent intent profile from behavioral signals"
    )
    p_int_update.add_argument("--ollama", default=None, metavar="MODEL",
                              help="Ollama model to use")
    p_int_update.add_argument("--dry-run", action="store_true", dest="dry_run",
                              help="Show profile without storing")

    # intent diff
    p_int_diff = intent_sub.add_parser(
        "diff", help="Show where vision and latent intent diverge (drift report)"
    )
    p_int_diff.add_argument("--ollama", default=None, metavar="MODEL",
                            help="Ollama model to use")

    # ── prune  (memory hygiene namespace) ────────────────────────────────────
    p_prune = sub.add_parser(
        "prune",
        help="Memory hygiene — run sleep, consolidate, and decay in sequence",
        description=(
            "Keep your memory store healthy.  Without a subcommand, runs the\n"
            "full maintenance sequence: sleep → consolidate → decay.\n\n"
            "Subcommands let you run individual steps:\n"
            "  sleep        Promote valuable episodics to semantic (no LLM)\n"
            "  consolidate  Remove near-duplicate memories by cosine similarity\n"
            "  decay        Evict cold, low-access memories (Ebbinghaus scoring)\n"
            "  clear        Delete an entire tier\n"
            "  reset        Zero access counts to repair search-touch inflation\n\n"
            "Always safe to run — start with --dry-run to preview what changes.\n\n"
            "Examples:\n"
            "  total-recall prune                          # full maintenance pass\n"
            "  total-recall prune --dry-run                # preview only\n"
            "  total-recall prune sleep\n"
            "  total-recall prune consolidate --threshold 0.95\n"
            "  total-recall prune consolidate --llm llama3:8b\n"
            "  total-recall prune decay --dry-run\n"
            "  total-recall prune clear --tier working\n"
            "  total-recall prune reset --yes"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_prune.add_argument("--db", default=None, metavar="PATH",
                         help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_prune.add_argument("--dry-run", action="store_true", dest="dry_run",
                         help="Preview what would change without writing anything")
    prune_sub = p_prune.add_subparsers(dest="prune_cmd")

    # prune sleep
    p_prune_sleep = prune_sub.add_parser("sleep", help="Promote best episodics to semantic")
    p_prune_sleep.add_argument("--db", default=argparse.SUPPRESS, metavar="PATH")
    p_prune_sleep.add_argument("--threshold", type=float, default=0.88, metavar="FLOAT",
                               help="Cosine similarity for cluster detection  (default: 0.88)")
    p_prune_sleep.add_argument("--min-accessed", type=int, default=3, metavar="N",
                               dest="min_accessed",
                               help="Promote memories accessed >= N times  (default: 3)")

    # prune consolidate
    p_prune_cons = prune_sub.add_parser("consolidate", help="Remove near-duplicate memories")
    p_prune_cons.add_argument("--db", default=argparse.SUPPRESS, metavar="PATH")
    p_prune_cons.add_argument("--threshold", type=float, default=0.92, metavar="FLOAT",
                              help="Cosine similarity cutoff  (default: 0.92)")
    p_prune_cons.add_argument("--llm", default=None, metavar="MODEL", dest="llm_model",
                              help="Ollama model for LLM-synthesis mode, e.g. llama3:8b")
    p_prune_cons.add_argument("--openai", default=None, metavar="MODEL", dest="openai_model",
                              help="OpenAI model for LLM-synthesis mode, e.g. gpt-4o-mini")
    p_prune_cons.add_argument("--min-cluster", type=int, default=2, metavar="N",
                              dest="min_cluster",
                              help="Min cluster size for LLM mode  (default: 2)")
    p_prune_cons.add_argument("--tier", default="episodic", metavar="TIER",
                              help="Tier to consolidate  (default: episodic)")
    p_prune_cons.add_argument("--dry-run", action="store_true", dest="dry_run", default=argparse.SUPPRESS,
                              help="Show plan without making changes")

    # prune decay
    p_prune_decay = prune_sub.add_parser("decay", help="Evict stale low-access memories")
    p_prune_decay.add_argument("--db", default=argparse.SUPPRESS, metavar="PATH")
    p_prune_decay.add_argument("--half-life", type=float, default=30.0, metavar="DAYS",
                               dest="half_life",
                               help="Recency half-life in days  (default: 30)")
    p_prune_decay.add_argument("--threshold", type=float, default=0.05, metavar="FLOAT",
                               help="Importance threshold — evict below this  (default: 0.05)")
    p_prune_decay.add_argument("--tiers", nargs="+", default=None, metavar="TIER",
                               help="Tiers to scan  (default: working episodic)")
    p_prune_decay.add_argument("--dry-run", action="store_true", dest="dry_run", default=argparse.SUPPRESS,
                               help="Preview candidates without deleting")

    # prune clear
    p_prune_clear = prune_sub.add_parser("clear", help="Delete all memories in a tier")
    p_prune_clear.add_argument("--tier", default=None,
                               choices=["working", "episodic", "semantic"],
                               help="Clear this tier  (omit to clear everything)")
    p_prune_clear.add_argument("--db", default=argparse.SUPPRESS, metavar="PATH")
    p_prune_clear.add_argument("--yes", action="store_true",
                               help="Skip the confirmation prompt")

    # prune reset
    p_prune_reset = prune_sub.add_parser("reset", help="Zero access counts")
    p_prune_reset.add_argument("--db", default=argparse.SUPPRESS, metavar="PATH")
    p_prune_reset.add_argument("--ids", nargs="+", default=None, metavar="ID",
                               help="Specific memory IDs to reset  (default: all)")
    p_prune_reset.add_argument("--yes", action="store_true",
                               help="Skip confirmation prompt")

    # ── hive  (team memory namespace) ────────────────────────────────────────
    p_hive_ns = sub.add_parser(
        "hive",
        help="Hive Mind — shared memory server for teams",
        description=(
            "Start or check the Total Recall Hive Mind — a centralised memory\n"
            "server that any number of developers connect to from their IDEs.\n\n"
            "Subcommands:\n"
            "  start   Launch the Hive Mind server\n"
            "  status  Check connectivity and stats of a running server\n\n"
            "Examples:\n"
            "  total-recall hive start --db /data/team.db --port 8000\n"
            "  HIVE_SECRET=s3cr3t total-recall hive start\n"
            "  total-recall hive status\n"
            "  total-recall hive status --url http://hive.corp.local:8000"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    hive_ns_sub = p_hive_ns.add_subparsers(dest="hive_cmd")

    # hive start  (replaces hive-server)
    p_hive_start = hive_ns_sub.add_parser("start", help="Start the Hive Mind server")
    p_hive_start.add_argument("--db", default=None, metavar="PATH",
                              help="Database path  (default: TOTAL_RECALL_DB or ~/.total_recall.db)")
    p_hive_start.add_argument("--port", type=int, default=8000, help="HTTP port  (default: 8000)")
    p_hive_start.add_argument("--host", default="127.0.0.1",
                              help="Bind address  (default: 127.0.0.1; use 0.0.0.0 to serve a team)")
    p_hive_start.add_argument("--secret", default="",
                              help="Bearer token.  Overrides HIVE_SECRET env var.")
    p_hive_start.add_argument("--no-browser", action="store_true", dest="no_browser",
                              help="Do not auto-open API docs in browser on startup")
    p_hive_start.add_argument("--log-level", default="info", dest="log_level",
                              choices=["debug", "info", "warning", "error"])

    # hive status  (replaces hive-status)
    p_hive_status_ns = hive_ns_sub.add_parser("status",
                                              help="Check connectivity to a running server")
    p_hive_status_ns.add_argument("--url", default="", metavar="URL",
                                  help="Server URL  (default: HIVE_URL env or http://127.0.0.1:8000)")

    if full_help:
        parser.print_help()
        return
    args = parser.parse_args()

    if args.cmd in (None, "serve"):
        _run_server()
    elif args.cmd == "mcp":
        if not args.work:
            parser.error("mcp needs --work (the only MCP over the Hive so far)")
        from . import squad as _squad
        joined = _squad.apply_env(args.squad)
        if joined and (joined.get("person") or {}).get("name"):      # who joined on this machine: said on the shared token, proven by theirs
            os.environ.setdefault("TR_PERSON", str(joined["person"]["name"]))
        from .work_mcp import main as _work_main
        _work_main(list_only=args.list_tools)
    elif args.cmd == "join":
        from .squad import main_join
        sys.exit(main_join(args))
    elif args.cmd == "notify":
        from .notify import main as _notify_main
        sys.exit(_notify_main(args))
    elif args.cmd == "trello":
        from .trello import main as _trello_main
        sys.exit(_trello_main(args))
    elif args.cmd == "server-check":
        from .server_check import main as _sc_main
        sys.exit(_sc_main(args))
    elif args.cmd == "webhooks":
        from .webhooks import main as _webhooks_main
        sys.exit(_webhooks_main(args))
    elif args.cmd == "doctor":
        from .squad import doctor
        sys.exit(1 if doctor(args.squad) else 0)
    elif args.cmd == "boot":
        _cmd_boot(
            path=args.path,
            db_path=args.db or _default_db(),
            port=args.port,
            host=args.host,
            force=args.force,
            exts=args.exts,
            tier=args.tier,
            strategy=args.strategy,
            no_explore=getattr(args, "no_explore", False),
            no_map=getattr(args, "no_map", False),
            pagerank=getattr(args, "pagerank", False),
            verbose_sync=getattr(args, "verbose_sync", False),
            dream=getattr(args, "dream", False),
            backlog=getattr(args, "backlog", False),
            dream_idle=getattr(args, "dream_idle", 20.0),
        )
    elif args.cmd == "init":
        _cmd_init()
    elif args.cmd == "stats":
        _cmd_stats(args.db or _default_db(), agent=getattr(args, 'agent', None))
        if getattr(args, 'health', False):
            _cmd_status(args.db or _default_db())
    elif args.cmd == "status":
        print("  ⚠  status is deprecated — use: total-recall stats --health", flush=True)
        _cmd_status(args.db or _default_db())
    elif args.cmd == "search":
        _cmd_search(args.query, args.k, args.tier, args.db or _default_db(),
                    expand=getattr(args, 'expand', False),
                    rrf=getattr(args, 'rrf', False),
                    tag=getattr(args, 'tag', None))
    elif args.cmd == "ask":
        _cmd_ask(args.question, args.k, args.tier, args.db or _default_db(),
                 tag=getattr(args, 'tag', None),
                 dreams=getattr(args, 'dreams', False))
    elif args.cmd == "clear":
        _cmd_clear(args.tier, args.db or _default_db(), args.yes)
    elif args.cmd == "consolidate":
        _cmd_consolidate(args.db or _default_db(), args.threshold)
    elif args.cmd == "forget":
        _cmd_forget(args.query, args.db or _default_db(), args.threshold, args.yes)
    elif args.cmd == "store-file":
        _cmd_store_file(
            path=args.path,
            db_path=args.db or _default_db(),
            tier=args.tier,
            chunk_size=args.chunk_size,
            overlap=args.overlap,
            extensions=getattr(args, "extensions", None),
            max_file_bytes=getattr(args, "max_file_bytes", 1_000_000),
        )
    elif args.cmd == "export":
        _cmd_export(args.db or _default_db(), args.output)
    elif args.cmd == "import":
        _cmd_import(args.file, args.db or _default_db(), args.tier)
    elif args.cmd == "warmup":
        _cmd_warmup(args.db or _default_db(), args.k, args.tier, args.min_accessed,
                    skip_system=not getattr(args, 'include_system', False))
    elif args.cmd == "recent":
        _cmd_recent(args.db or _default_db(), args.k, args.tier,
                    since=getattr(args, 'since', None),
                    tag=getattr(args, 'tag', None),
                    show_all=getattr(args, 'show_all', False))
    elif args.cmd == "recall":
        _cmd_recall(args.id, args.db or _default_db())
    elif args.cmd == "update":
        _cmd_update(args.id, args.text, args.db or _default_db())
    elif args.cmd == "delete":
        _cmd_delete(
            memory_id=getattr(args, 'id', None),
            query=getattr(args, 'query', None),
            db_path=args.db or _default_db(),
            yes=args.yes,
        )
    elif args.cmd in ("pin", "unpin"):
        _cmd_pin(args.id, args.db or _default_db(), unpin=(args.cmd == "unpin"))
    elif args.cmd == "tags":
        _cmd_tags(args.db or _default_db(), tier=getattr(args, 'tier', None),
                  user_only=getattr(args, 'user_only', False))
    elif args.cmd == "find-dupes":
        _cmd_find_dupes(
            db_path=args.db or _default_db(),
            threshold=args.threshold,
            limit=args.limit,
            tier=getattr(args, 'tier', None),
            delete=args.delete,
            yes=args.yes,
        )
    elif args.cmd == "reset-counts":
        _cmd_reset_counts(args.db or _default_db(), args.ids, args.yes)
    elif args.cmd == "sleep":
        _cmd_sleep(args.db or _default_db(), args.threshold, args.min_accessed)
    elif args.cmd == "decay":
        _cmd_forget_stale(
            args.db or _default_db(),
            args.half_life,
            args.threshold,
            args.tiers,
            args.dry_run,
        )
    elif args.cmd == "consolidate-llm":
        _cmd_consolidate_llm(
            args.db or _default_db(),
            args.threshold,
            args.min_cluster,
            args.tier,
            args.model,
            getattr(args, "openai_model", None),
            args.dry_run,
        )
    elif args.cmd == "demo":
        _cmd_demo(args)
    elif args.cmd == "explore":
        if getattr(args, "hive", None):
            os.environ["TR_HIVE_PUBLIC_URL"] = args.hive.rstrip("/")   # what "Connect your agent" and join give teammates
        _cmd_explore(args.db or _default_db(), args.port, args.host, args.force,
                     no_browser=getattr(args, "no_browser", False))
    elif args.cmd == "hive-server":
        print("  ⚠  hive-server is deprecated — use: total-recall hive start", flush=True)
        _cmd_hive_server(
            db_path    = args.db or _default_db(),
            host       = args.host,
            port       = args.port,
            secret     = args.secret,
            no_browser = args.no_browser,
            log_level  = args.log_level,
        )
    elif args.cmd == "hive-status":
        print("  ⚠  hive-status is deprecated — use: total-recall hive status", flush=True)
        _cmd_hive_status(url=args.url)
    elif args.cmd == "hive":
        _hive_cmd = getattr(args, "hive_cmd", None)
        if _hive_cmd == "start":
            _cmd_hive_server(
                db_path    = args.db or _default_db(),
                host       = args.host,
                port       = args.port,
                secret     = args.secret,
                no_browser = args.no_browser,
                log_level  = args.log_level,
            )
        elif _hive_cmd == "status":
            _cmd_hive_status(url=args.url)
        else:
            p_hive_ns.print_help()
    elif args.cmd == "task":
        _cmd_task(args, args.db or _default_db())
    elif args.cmd == "morning-report":
        print("  ⚠  morning-report is deprecated — use: total-recall dream report", flush=True)
        _cmd_morning_report(args.db or _default_db(), args.hours)
    elif args.cmd == "approve":
        print("  ⚠  approve is deprecated — use: total-recall dream approve BRANCH", flush=True)
        _cmd_approve(args.branch, args.repo, args.db or _default_db())
    elif args.cmd == "reject":
        print("  ⚠  reject is deprecated — use: total-recall dream reject BRANCH", flush=True)
        _cmd_reject(args.branch, args.repo,
                    getattr(args, "reason", ""), args.db or _default_db())
    elif args.cmd == "dream":
        _dream_cmd = getattr(args, "dream_cmd", None)
        if _dream_cmd == "backlog":
            # Route through backlog_runner tool
            import importlib.util
            import pathlib as _pl
            _br = _pl.Path(__file__).parent.parent.parent / "tools" / "backlog_runner.py"
            if not _br.exists():
                _br = _pl.Path(__file__).parent.parent / "tools" / "backlog_runner.py"
            if not _br.exists():
                print("  ✗  backlog_runner.py not found. Run from the repo root.")
                sys.exit(1)
            spec = importlib.util.spec_from_file_location("backlog_runner", _br)
            _mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(_mod)
            _mod.run(args)
        elif _dream_cmd == "approve":
            _cmd_approve(args.branch, args.repo, args.db or _default_db())
        elif _dream_cmd == "reject":
            _cmd_reject(args.branch, args.repo,
                        getattr(args, "reason", ""), args.db or _default_db())
        elif _dream_cmd == "report":
            _cmd_morning_report(args.db or _default_db(), args.hours)
        elif _dream_cmd == "log":
            _cmd_dream_log(
                db_path=args.db or _default_db(),
                subcmd=getattr(args, "dream_log_cmd", "show") or "show",
                days=getattr(args, "days", 7.0),
                event_type=getattr(args, "type", None),
                limit=getattr(args, "limit", 200),
                model=getattr(args, "model", None),
            )
        elif _dream_cmd == "prompt":
            _cmd_log_prompt(
                text=" ".join(args.text),
                db_path=args.db or _default_db(),
                source=args.source,
                session=args.session,
            )
        else:
            # No subcommand — start the daemon (original behavior)
            _cmd_dream(
                db_path=args.db or _default_db(),
                idle_minutes=args.idle,
                mode=args.mode,
                once=args.once,
                ollama_model=getattr(args, 'ollama', None),
                openai_model=getattr(args, 'openai', None),
                repo=getattr(args, 'repo', '.'),
                duration_hours=getattr(args, 'duration', 8.0),
                interval_minutes=getattr(args, 'interval', 5.0),
                max_parallel=getattr(args, 'parallel', 3),
                backlog=getattr(args, 'backlog', None),
                max_backlog=getattr(args, 'max_backlog', 5),
                backlog_model=getattr(args, 'backlog_model', 'claude-sonnet-4-5'),
                force=getattr(args, 'force', False),
            )
    elif args.cmd == "backlog-run":
        print("  ⚠  backlog-run is deprecated — use: total-recall dream backlog", flush=True)
        import importlib.util
        import pathlib as _pl
        _br = _pl.Path(__file__).parent.parent.parent / "tools" / "backlog_runner.py"
        if not _br.exists():
            # fall back: look alongside __main__.py in installed locations
            _br = _pl.Path(__file__).parent.parent / "tools" / "backlog_runner.py"
        if not _br.exists():
            print("  ✗  backlog_runner.py not found. Run from the repo root.")
            sys.exit(1)
        spec = importlib.util.spec_from_file_location("backlog_runner", _br)
        _mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_mod)
        _mod.run(args)
    elif args.cmd == "live-sync":
        _cmd_live_sync(
            path=args.path,
            db_path=args.db or _default_db(),
            tier=args.tier,
            exts=args.exts,
            strategy=args.strategy,
            quiet=args.quiet,
            no_initial=args.no_initial,
        )
    elif args.cmd == "store":
        # Allow stdin piping: `echo "text" | total-recall store -` or bare `total-recall store`
        text = args.text
        if text is None or text == "-":
            if sys.stdin.isatty():
                print("  Enter text to store (Ctrl+D to finish):")
            text = sys.stdin.read().strip()
        if not text:
            print("  Error: no text provided.", file=sys.stderr)
            sys.exit(1)
        # Auto-detect: if text is an existing file or directory path, ingest it
        import os as _os
        if text and _os.path.exists(text) and " " not in text.strip():
            _cmd_store_file(
                path=text,
                db_path=args.db or _default_db(),
                tier=getattr(args, "tier", "semantic"),
                chunk_size=400,
                overlap=80,
                extensions=None,
                max_file_bytes=1_000_000,
            )
        else:
            _cmd_store(
                text=text,
                db_path=args.db or _default_db(),
                tier=args.tier,
                tag=args.tag,
            )
    elif args.cmd == "dream-log":
        print("  ⚠  dream-log is deprecated — use: total-recall dream log", flush=True)
        _cmd_dream_log(
            db_path=args.db or _default_db(),
            subcmd=getattr(args, "log_cmd", "show") or "show",
            days=getattr(args, "days", 7.0),
            event_type=getattr(args, "type", None),
            limit=getattr(args, "limit", 200),
            model=getattr(args, "model", None),
        )
    elif args.cmd == "log-prompt":
        print("  ⚠  log-prompt is deprecated — use: total-recall dream prompt TEXT", flush=True)
        _cmd_log_prompt(
            text=" ".join(args.text),
            db_path=args.db or _default_db(),
            source=args.source,
            session=args.session,
        )
    elif args.cmd == "prune":
        _cmd_prune(args, args.db or _default_db())
    elif args.cmd == "secret":
        _cmd_secret(args)
    elif args.cmd == "vision":
        _cmd_vision(args, args.db or _default_db())
    elif args.cmd == "intent":
        _cmd_intent(args, args.db or _default_db())
    else:
        parser.print_help()


# ── Command handlers ──────────────────────────────────────────────────────────

def _run_server() -> None:
    from .server import run_server
    asyncio.run(run_server())


def _cmd_status(db_path: str) -> None:
    """Live environment dashboard."""
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    def _ok(msg):   return f"{G}{B}●{R}  {msg}"
    def _warn(msg): return f"{Y}◐{R}  {msg}"
    def _off(msg):  return f"{D}○  {msg}{R}"
    def _rel(p):    return str(p).replace(os.path.expanduser("~"), "~")
    def _row(label, val): print(f"  {C}{B}{label:<14}{R} {val}")

    # ── pgrep once ───────────────────────────────────────────────────────────
    try:
        procs = subprocess.run(["pgrep", "-a", "python"], capture_output=True, text=True).stdout
    except Exception:
        procs = ""

    # ── LIVE SYNC — extract watched path and --db target ─────────────────────
    sync_lines = [ln for ln in procs.splitlines() if "total_recall.live_sync" in ln]
    sync_db = None
    if sync_lines:
        parts = sync_lines[0].split()
        pid_sync = parts[0]
        try:
            li = next(i for i, p in enumerate(parts) if "live_sync" in p)
            watched = parts[li + 1] if li + 1 < len(parts) else "?"
        except (StopIteration, IndexError):
            watched = "?"
        try:
            di = parts.index("--db")
            sync_db = parts[di + 1]
        except (ValueError, IndexError):
            sync_db = None
        db_hint = f"  {D}→ {_rel(sync_db)}{R}" if sync_db else ""
        sync_val = _ok(f"pid={D}{pid_sync}{R}  watching {C}{watched}{R}{db_hint}")
    else:
        sync_val = _off("not running  →  python -m total_recall boot ./src")

    # ── DB — raw sqlite3 count (no embedding model loaded) ───────────────────
    import sqlite3 as _sqlite3

    def _check_db(p: str, label: str = "") -> str:
        if not Path(p).exists():
            return _off(f"{_rel(p)}  not found")
        try:
            with _sqlite3.connect(f"file:{p}?mode=ro", uri=True) as conn:
                total = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            suffix = f"  {D}{label}{R}" if label else ""
            return _ok(f"{B}{_rel(p)}{R}  {D}{total:,} memories{R}{suffix}")
        except Exception:
            return _warn(f"{_rel(p)}  {D}(error reading){R}")

    db_val = _check_db(db_path)
    if sync_db and os.path.normpath(sync_db) != os.path.normpath(db_path):
        db_val += (
            f"\n  {C}{B}{'':14}{R} "
            + _check_db(sync_db, "← active sync target")
        )

    # ── EXPLORER ─────────────────────────────────────────────────────────────
    try:
        port_out = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True).stdout
    except Exception:
        port_out = ""
    if ":7331" in port_out:
        exp_val = _ok(f"http://127.0.0.1:7331  {D}(live){R}")
    else:
        exp_val = _off("not running  →  python -m total_recall explore")

    # ── VS Code MCP ──────────────────────────────────────────────────────────
    # VS Code ≥1.99: dedicated ~/.config/Code/User/mcp.json  (no "mcp" wrapper)
    # Older: settings.json under "mcp"."servers"
    # Workspace-local: .vscode/mcp.json
    vscode_configured = False
    vscode_cfg_path = None
    _vscode_candidates = [
        (Path.home() / ".config/Code/User/mcp.json",    "servers"),
        (Path.home() / ".config/Code/User/settings.json", None),   # legacy
        (Path.cwd()  / ".vscode/mcp.json",               "servers"),
    ]
    for _p, _key in _vscode_candidates:
        if _p.exists():
            try:
                _cfg = json.loads(_p.read_text())
                if _key:
                    _servers = _cfg.get(_key, {})
                else:
                    _servers = _cfg.get("mcp", {}).get("servers", {})
                if "total-recall" in _servers:
                    vscode_configured = True
                    vscode_cfg_path = _p
                    break
            except Exception:
                pass
    if vscode_configured:
        vscode_val = _ok(f"configured  {D}{_rel(vscode_cfg_path)}{R}")
    else:
        vscode_val = _warn(f"not configured  {D}→  see config below{R}")

    # ── MCP SERVER — stdio servers are launched on-demand by the client ───────
    # Only show "active" if VS Code has actually spawned it right now.
    _skip = ("live_sync", "explore", "stats", "status", "search", "clear", "boot",
             "consolidate", "forget")
    serve_lines = [
        ln for ln in procs.splitlines()
        if "total_recall" in ln and not any(k in ln for k in _skip)
    ]
    if serve_lines:
        pid_serve = serve_lines[0].split()[0]
        serve_val = _ok(f"active  pid={D}{pid_serve}{R}  {D}client connected{R}")
    elif vscode_configured:
        serve_val = _ok(f"ready  {D}(stdio · VS Code launches on demand){R}")
    else:
        serve_val = _off(f"not configured  {D}→  add config below, reload VS Code{R}")

    # ── Claude Desktop ────────────────────────────────────────────────────────
    claude_configured = False
    _claude_paths = [
        Path.home() / ".config/claude/claude_desktop_config.json",
        Path.home() / "Library/Application Support/Claude/claude_desktop_config.json",
    ]
    for _p in _claude_paths:
        if _p.exists():
            try:
                _cfg = json.loads(_p.read_text())
                if "total-recall" in _cfg.get("mcpServers", {}):
                    claude_configured = True
                    break
            except Exception:
                pass
    claude_val = _ok("configured") if claude_configured else _warn(
        f"not configured  {D}→  see config below{R}"
    )

    # ── print ─────────────────────────────────────────────────────────────────
    print(f"\n  {C}{B}◈  T O T A L   R E C A L L   ·   S T A T U S{R}\n")
    _row("DATABASE",    db_val)
    _row("LIVE SYNC",   sync_val)
    _row("EXPLORER",    exp_val)
    _row("MCP SERVER",  serve_val)
    _row("VS Code MCP", vscode_val)
    _row("Claude",      claude_val)

    # ── config snippets ───────────────────────────────────────────────────────
    if not vscode_configured or not claude_configured:
        target_db = sync_db or db_path
        server_cfg = {
            "command": sys.executable,
            "args": ["-m", "total_recall"],
            "env": {"TOTAL_RECALL_DB": target_db},
        }
        print(f"\n  {C}{B}──  MCP CONFIG  ──────────────────────────────────────────────────────{R}")
        if not vscode_configured:
            # VS Code ≥1.99 dedicated format — servers at top level
            snippet = json.dumps({"servers": {"total-recall": server_cfg}}, indent=2)
            print(f"\n  {D}VS Code — ~/.config/Code/User/mcp.json:{R}\n")
            for line in snippet.splitlines():
                print(f"  {D}{line}{R}")
        if not claude_configured:
            snippet = json.dumps({"mcpServers": {"total-recall": server_cfg}}, indent=2)
            print(f"\n  {D}Claude Desktop — claude_desktop_config.json:{R}\n")
            for line in snippet.splitlines():
                print(f"  {D}{line}{R}")
    print()


def _cmd_store_file(
    path: str,
    db_path: str,
    tier: str = "semantic",
    chunk_size: int = 400,
    overlap: int = 80,
    extensions: list[str] | None = None,
    max_file_bytes: int = 1_000_000,
) -> None:
    """Ingest a file or directory tree as memory chunks."""
    from pathlib import Path as _Path
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()
    from .store import MemoryStore

    target = _Path(path).expanduser().resolve()
    db_rel = db_path.replace(os.path.expanduser("~"), "~")

    with MemoryStore(db_path) as store:
        if target.is_file():
            print(f"\n  {C}{B}◈  STORE-FILE{R}  {D}{target.name} → {db_rel}  [{tier}]{R}\n")
            ids = store.store_file(
                target,
                chunk_size=chunk_size,
                overlap=overlap,
                tier=tier,
            )
            print(f"  {G}{B}●  Stored {len(ids):,} chunk{'s' if len(ids) != 1 else ''}  "
                  f"{D}({tier}){R}\n")

        elif target.is_dir():
            print(f"\n  {C}{B}◈  STORE-DIRECTORY{R}  {D}{target} → {db_rel}  [{tier}]{R}")
            if extensions:
                print(f"  {D}Extensions: {', '.join(extensions)}{R}")
            print()
            results = store.store_directory(
                target,
                extensions=extensions,
                chunk_size=chunk_size,
                overlap=overlap,
                tier=tier,
                max_file_bytes=max_file_bytes,
            )
            stored = results["stored"]
            total_chunks = sum(len(v) for v in stored.values())
            for fp, ids in sorted(stored.items()):
                rel = fp.replace(str(target), "").lstrip("/")
                print(f"  {G}+{R} {rel}  {D}({len(ids)} chunks){R}")
            for sk in results["skipped"]:
                print(f"  {D}- {sk['path']}  ({sk['reason']}){R}")
            print(f"\n  {G}{B}●  Ingested {len(stored):,} files, "
                  f"{total_chunks:,} total chunks  {D}({tier}){R}\n")
        else:
            print(f"\n  {Y}✕  Not a file or directory: {path}{R}\n", file=sys.stderr)
            sys.exit(1)


def _cmd_export(db_path: str, output: str | None) -> None:
    """Dump all memories to JSON — stdout or a file."""
    import sqlite3 as _sqlite3
    R, B, _, G, D = _R(), _B(), _C(), _G(), _D()

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        data = store.export(path=output)

    if output:
        db_rel = db_path.replace(os.path.expanduser("~"), "~")
        print(f"\n  {G}{B}●  Exported {len(data):,} memories{R}  "
              f"{D}{db_rel} → {output}{R}\n")
    else:
        import json as _json
        print(_json.dumps(data, indent=2, ensure_ascii=False))


def _cmd_import(file: str, db_path: str, tier: str | None) -> None:
    """Bulk-load memories from a JSON export file."""
    import json as _json
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()
    from pathlib import Path as _Path

    src = _Path(file)
    if not src.exists():
        print(f"\n  {Y}✕  File not found: {file}{R}\n", file=sys.stderr)
        sys.exit(1)

    try:
        data = _json.loads(src.read_text())
    except Exception as e:
        print(f"\n  {Y}✕  Could not parse {file}: {e}{R}\n", file=sys.stderr)
        sys.exit(1)

    db_rel = db_path.replace(os.path.expanduser("~"), "~")
    print(f"\n  {C}{B}◈  IMPORT{R}  {D}{file} → {db_rel}{R}")
    print(f"  {D}{len(data):,} records in file  ·  importing (near-dupes skipped) ...{R}\n")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        n = store.import_(data, tier=tier)

    skipped = len(data) - n
    print(f"  {G}{B}●  Done{R}  {B}{n:,}{R} imported"
          + (f"  {D}({skipped:,} skipped as near-duplicates){R}" if skipped else "")
          + "\n")


def _cmd_warmup(db_path: str, k: int, tier: str | None, min_accessed: int,
                skip_system: bool = True) -> None:
    """Print the top-k most-accessed memories — no embedding needed."""
    R, B, C, _, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()
    db_rel = db_path.replace(os.path.expanduser("~"), "~")

    print(f"\n  {C}{B}◈  WARMUP{R}  {D}{db_rel}  ·  top {k} by access_count{R}\n")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        memories = store.prefetch(k=k, tier=tier, min_accessed=min_accessed,
                                  skip_system=skip_system)

    if not memories:
        print(f"  {Y}No memories meet the criteria "
              f"(tier={tier or 'any'}, min_accessed={min_accessed}).{R}\n")
        return

    # Determine display width
    W = min(os.get_terminal_size(1).columns - 6, 120) if sys.stdout.isatty() else 100

    for i, m in enumerate(memories, 1):
        meta = m.get("metadata") or {}
        src  = meta.get("source", "")
        tag  = meta.get("auto_context", meta.get("label", ""))
        header_parts = [f"#{i}"]
        if src:
            header_parts.append(f"  {src}")
        if tag:
            header_parts.append(f"  ⬡ {tag}")
        header_parts.append(f"  ·  accessed {m['access_count']}×  [{m['tier']}]")
        header = "".join(header_parts)

        snippet = m["text"].replace("\n", " ")
        if len(snippet) > W:
            snippet = snippet[:W - 3] + "..."

        print(f"  {C}{B}{header}{R}")
        print(f"  {snippet}")
        print()


def _cmd_recent(db_path: str, k: int, tier: str | None,
                since: str | None = None, tag: str | None = None,
                show_all: bool = False) -> None:
    """Print the k most recently stored memories, newest first."""
    R, B, C, G, Y, D, M = _R(), _B(), _C(), _G(), _Y(), _D(), _M()
    db_rel = db_path.replace(os.path.expanduser("~"), "~")

    # Parse --since spec (e.g. "2h", "1d", "30m")
    since_ts: float | None = None
    since_label = ""
    if since:
        import re
        import time as _time
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([mhd]?)", since.strip().lower())
        if m:
            n, unit = float(m.group(1)), (m.group(2) or "h")
            seconds = {"m": 60, "h": 3600, "d": 86400}[unit]
            since_ts = _time.time() - n * seconds
            since_label = f"  last {since}"
        else:
            print(f"  {Y}Warning: unrecognised --since spec {since!r} — ignored{R}",
                  file=sys.stderr)

    tag_label = f"  tag={tag}" if tag else ""

    import datetime

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        if tag:
            # SQL-level tag filter so we don't miss tagged memories buried
            # beneath thousands of live-sync auto-indexed chunks.
            import json as _json
            tag_q = """
                SELECT id, tier, text, metadata_json, created_at, access_count
                FROM memories
                WHERE (json_extract(metadata_json, '$.tag') = ?
                    OR json_extract(metadata_json, '$.auto_context') = ?)
            """
            params_q: list = [tag, tag]
            if tier:
                tag_q += " AND tier = ?"
                params_q.append(tier)
            if since_ts is not None:
                tag_q += " AND created_at >= ?"
                params_q.append(since_ts)
            tag_q += " ORDER BY created_at DESC LIMIT ?"
            params_q.append(k)
            rows = store._conn.execute(tag_q, params_q).fetchall()
            memories = [
                {"id": r[0], "tier": r[1], "text": r[2],
                 "metadata": _json.loads(r[3] or "{}"),
                 "created_at": r[4], "access_count": r[5]}
                for r in rows
            ]
            since_ts = None  # already applied in SQL
        else:
            memories = store.recent(k=k * 3 if not show_all else k, tier=tier)
            # Apply since filter
            if since_ts is not None:
                memories = [m for m in memories if m.get("created_at", 0) >= since_ts]

    # Unless --all is set, hide auto-indexed FILE: entries (code-index noise)
    auto_hidden = 0
    if not show_all and not tag:
        filtered = []
        for m in memories:
            txt = m.get("text", "")
            meta_src = (m.get("metadata") or {}).get("source", "")
            is_file_entry = txt.startswith("FILE:") and m["tier"] == "working" and not meta_src
            if is_file_entry:
                auto_hidden += 1
            else:
                filtered.append(m)
        memories = filtered[:k]
    else:
        memories = memories[:k]

    if not memories and auto_hidden == 0:
        print(f"\n  {C}{B}◈  RECENT{R}  {D}{db_rel}{since_label}{tag_label}{R}\n")
        print(f"  {Y}No memories found.{R}")
        print(f"  {D}Run 'total-recall boot .' to start indexing your project.{R}\n")
        return

    hidden_note = ""
    if auto_hidden > 0:
        hidden_note = f"  {D}({auto_hidden} auto-indexed code entries hidden — use --all to show){R}"

    print(f"\n  {C}{B}◈  RECENT{R}  {D}{db_rel}  ·  {len(memories)} memor{'y' if len(memories)==1 else 'ies'}{since_label}{tag_label}{R}")
    if hidden_note:
        print(hidden_note)
    print()

    W = min(os.get_terminal_size(1).columns - 6, 120) if sys.stdout.isatty() else 100

    _TIER_C = {"working": C, "episodic": Y, "semantic": G}

    for i, m in enumerate(memories, 1):
        meta      = m.get("metadata") or {}
        src       = meta.get("source_path", meta.get("source", ""))
        label     = meta.get("auto_context", meta.get("label", ""))
        mem_tier  = m["tier"]
        tier_c    = _TIER_C.get(mem_tier, D)
        ts        = datetime.datetime.fromtimestamp(m["created_at"]).strftime("%H:%M")
        mem_id    = m.get("id", "")[:8]
        src_rel   = src.replace(os.path.expanduser("~"), "~") if src else ""

        # Header: index · time · tier badge · short id · source
        tier_badge = f"{tier_c}[{mem_tier}]{R}"
        header = f"  {B}#{i:<3}{R} {D}{ts}{R}  {tier_badge}  {D}{mem_id}…{R}"
        if src_rel:
            header += f"  {D}{src_rel}{R}"
        print(header)

        # Label / tag line
        if label and label not in (src_rel, src):
            short_lbl = label if len(label) <= W - 8 else label[:W - 11] + "…"
            print(f"  {M}  ⬡  {short_lbl}{R}")

        # Snippet: first non-empty line
        first_lines = [ln.strip() for ln in m["text"].split("\n") if ln.strip()]
        snippet = first_lines[0] if first_lines else ""
        if len(snippet) > W - 4:
            snippet = snippet[:W - 7] + "…"
        print(f"  {D}  {snippet}{R}")
        print()

def _cmd_recall(memory_id: str, db_path: str) -> None:
    """Fetch a specific memory by ID and display full detail."""
    R, B, C, _, _, D, M = _R(), _B(), _C(), _G(), _Y(), _D(), _M()

    import datetime

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        result = store.recall(memory_id)

    if result is None:
        print(f"\n  {M}Memory not found:{R} {memory_id}\n", file=sys.stderr)
        sys.exit(1)

    meta = result.get("metadata") or {}
    src  = meta.get("source", "")
    tag  = meta.get("auto_context", meta.get("label", ""))
    pinned = meta.get("pinned", False)
    ts_c = datetime.datetime.fromtimestamp(result["created_at"]).strftime("%Y-%m-%d %H:%M:%S")
    ts_a = datetime.datetime.fromtimestamp(result.get("last_accessed_at", 0)).strftime("%Y-%m-%d %H:%M:%S")

    G, Y = _G(), _Y()
    pin_badge = f"  {G}★ PINNED{R}" if pinned else ""
    print(f"\n  {C}{B}◈  RECALL{R}{pin_badge}\n")
    print(f"  {D}ID          {R}  {B}{result['id']}{R}")
    print(f"  {D}Tier        {R}  {B}{result['tier']}{R}")
    print(f"  {D}Access      {R}  ×{result['access_count']}  (last: {ts_a})")
    print(f"  {D}Created     {R}  {ts_c}")
    if pinned:
        print(f"  {D}Protected   {R}  {G}★ immune to decay  (unpin to re-enable){R}")
    if src:
        print(f"  {D}Source      {R}  {src}")
    if tag:
        print(f"  {D}Context     {R}  ⬡ {tag}")
    if result.get("snr_db") is not None:
        print(f"  {D}SNR         {R}  {result['snr_db']} dB")
    print(f"\n  {D}─── text ───────────────────────────────────────────────────{R}")
    print()
    for line in result["text"].splitlines():
        print(f"  {line}")
    print()


def _cmd_update(memory_id: str, new_text: str, db_path: str) -> None:
    """Replace a memory's text and re-embed it."""
    R, B, _, G, _, M = _R(), _B(), _C(), _G(), _Y(), _M()

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        try:
            returned_id = store.update_memory(memory_id, new_text)
        except KeyError:
            print(f"\n  {M}Memory not found:{R} {memory_id}\n", file=sys.stderr)
            sys.exit(1)

    print(f"\n  {G}✓{R}  Memory updated: {B}{returned_id}{R}")
    snippet = new_text[:120].replace("\n", " ")
    if len(new_text) > 120:
        snippet += "..."
    print(f"  {snippet}\n")


def _cmd_pin(memory_id: str, db_path: str, unpin: bool = False) -> None:
    """Pin or unpin a memory."""
    R, B, C, G, Y, D, M = _R(), _B(), _C(), _G(), _Y(), _D(), _M()
    db_rel = db_path.replace(os.path.expanduser("~"), "~")
    verb   = "unpin" if unpin else "pin"

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        ok = store.unpin(memory_id) if unpin else store.pin(memory_id)

    print(f"\n  {C}{B}◈  {verb.upper()}{R}  {D}{db_rel}{R}\n")
    if ok:
        icon = f"{D}☆{R}" if unpin else f"{G}★{R}"
        print(f"  {icon}  {G}{memory_id}{R}")
        if unpin:
            print(f"  {D}Memory unpinned — will be eligible for decay eviction.{R}\n")
        else:
            print(f"  {G}Memory pinned — protected from 'decay' and 'forget'.{R}\n")
    else:
        print(f"  {M}Memory not found:{R} {memory_id}\n", file=sys.stderr)
        sys.exit(1)


def _cmd_delete(memory_id: str | None, query: str | None,
                db_path: str, yes: bool = False) -> None:
    """Delete a single memory — by UUID or by finding the top search match."""
    R, B, C, G, Y, D, M = _R(), _B(), _C(), _G(), _Y(), _D(), _M()
    db_rel = db_path.replace(os.path.expanduser("~"), "~")

    from .store import MemoryStore

    # ── Resolve to a single memory ──
    if memory_id:
        with MemoryStore(db_path) as store:
            mem = store.recall(memory_id)
        if mem is None:
            print(f"\n  {M}Not found:{R} {memory_id}\n", file=sys.stderr)
            sys.exit(1)
    else:
        assert query is not None
        with MemoryStore(db_path) as store:
            results = store.search(query, k=1)
        if not results:
            print(f"\n  {M}No memory matched:{R} {query!r}\n", file=sys.stderr)
            sys.exit(1)
        mem = results[0]
        memory_id = mem["id"]

    # ── Preview ──
    import datetime
    meta = mem.get("metadata") or {}
    ts = datetime.datetime.fromtimestamp(mem.get("created_at", 0)).strftime("%Y-%m-%d %H:%M")
    snippet = mem["text"].strip()[:160].replace("\n", " ")
    score_str = f"  score={mem['score']:.3f}" if "score" in mem else ""

    print(f"\n  {C}{B}◈  DELETE{R}  {D}{db_rel}{R}\n")
    print(f"  {D}ID    {R}  {B}{memory_id}{R}")
    print(f"  {D}Tier  {R}  {mem.get('tier','?')}{score_str}  {D}{ts}{R}")
    print(f"  {D}Text  {R}  {snippet}")
    print()

    if not yes:
        try:
            ans = input(f"  {Y}Delete this memory? [y/N]{R} ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print(f"\n  {D}Cancelled.{R}\n")
            return
        if ans not in ("y", "yes"):
            print(f"  {D}Cancelled.{R}\n")
            return

    with MemoryStore(db_path) as store:
        deleted = store.delete(memory_id)

    if deleted:
        print(f"  {G}✓{R}  Deleted {B}{memory_id[:8]}…{R}\n")
    else:
        print(f"  {M}Delete failed — ID not found:{R} {memory_id}\n", file=sys.stderr)
        sys.exit(1)


def _cmd_tags(db_path: str, tier: str | None = None, user_only: bool = False) -> None:
    """List all tags and their memory counts."""
    R, B, C, _, G, Y, D = _R(), _B(), _C(), _M(), _G(), _Y(), _D()
    db_rel = db_path.replace(os.path.expanduser("~"), "~")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        all_tags = store.tags(user_only=user_only)

    # Filter by tier if requested
    if tier:
        filtered = []
        for entry in all_tags:
            cnt = entry["tiers"].get(tier, 0)
            if cnt:
                filtered.append({**entry, "count": cnt,
                                  "tiers": {tier: cnt}})
        all_tags = filtered

    qualifier = " (user tags only)" if user_only else ""
    tier_str  = f"  tier={tier}" if tier else ""
    print(f"\n  {C}{B}◈  TAGS{R}  {D}{db_rel}{tier_str}{qualifier}{R}\n")

    if not all_tags:
        if user_only:
            print(f"  {D}No user tags found. Use 'store --tag <TAG>' to tag memories.{R}\n")
        else:
            print(f"  {D}No tags found. Use 'store --tag <TAG>' to tag memories.{R}\n")
        return

    max_tag = min(50, max(len(t["tag"]) for t in all_tags))
    max_cnt = max(t["count"] for t in all_tags)
    bar_w   = min(28, max(6, 56 - max_tag))

    src_col = not user_only  # show source column only in mixed mode
    hdr_src = f"  {'Src':>4}" if src_col else ""
    print(f"  {D}{'Tag':<{max_tag}}   {'Count':>5}  {'Distribution':<{bar_w}}{hdr_src}  Tiers{R}")
    print(f"  {D}{'─' * (max_tag + 5 + 5 + bar_w + (8 if src_col else 0) + 10)}{R}")

    for entry in all_tags:
        tag_raw = entry["tag"]
        tag     = tag_raw[:max_tag] + ("…" if len(tag_raw) > max_tag else "")
        cnt     = entry["count"]
        src     = entry.get("source", "auto")
        tier_breakdown = "  ".join(
            f"{t[0].upper()}:{n}" for t, n in sorted(entry["tiers"].items())
        )
        bar_fill = int(bar_w * cnt / max_cnt)
        bar = "█" * bar_fill + "░" * (bar_w - bar_fill)
        color = G if src == "user" else C if cnt > max_cnt // 3 else D
        src_s = f"  {G if src=='user' else D}{'usr' if src=='user' else 'auto':>4}{R}" if src_col else ""
        print(f"  {color}{tag:<{max_tag}}{R}   {color}{cnt:>5}{R}  "
              f"{D}{bar}{R}{src_s}  {D}{tier_breakdown}{R}")

    auto_hint = "  (add --user-only to hide auto labels)" if not user_only else ""
    print(f"\n  {D}{len(all_tags)} distinct tag(s).{auto_hint}  "
          f"Use 'search --tag <TAG>' or 'recent --tag <TAG>' to filter.{R}\n")


def _cmd_find_dupes(db_path: str, threshold: float, limit: int,
                    tier: str | None, delete: bool, yes: bool) -> None:
    """Scan for near-duplicate memory clusters."""
    R, B, C, _, G, Y, D = _R(), _B(), _C(), _M(), _G(), _Y(), _D()
    db_rel = db_path.replace(os.path.expanduser("~"), "~")

    import datetime

    from .store import MemoryStore

    print(f"\n  {C}{B}◈  FIND-DUPES{R}  {D}{db_rel}  threshold={threshold}"
          f"  limit={limit}{R}\n")
    print(f"  {D}Scanning…{R}", end="", flush=True)

    with MemoryStore(db_path) as store:
        groups = store.find_duplicates(threshold=threshold,
                                       tier=tier, limit=limit)

    print(f"\r  {D}Scanned {limit} memories.{R}  ", flush=True)

    if not groups:
        print(f"  {G}✓  No near-duplicates found (threshold={threshold}).{R}\n")
        return

    total_dupes = sum(len(g) - 1 for g in groups)
    print(f"  {Y}Found {len(groups)} cluster(s) · {total_dupes} deletable duplicate(s){R}\n")

    to_delete: list[str] = []

    for idx, group in enumerate(groups, 1):
        # Sort by access_count descending; keep the first (highest-access) one
        group_sorted = sorted(group, key=lambda m: -(m.get("metadata") or {}).get("access_count", 0))
        keeper = group_sorted[0]
        dupes  = group_sorted[1:]

        print(f"  {B}Cluster {idx}{R}  ({len(group)} memories, sim≥{threshold})")
        for i, mem in enumerate(group_sorted):
            ts = ""
            try:
                ts = datetime.datetime.fromtimestamp(
                    mem.get("created_at", 0)
                ).strftime("%Y-%m-%d")
            except Exception:
                pass
            label = f"  {G}KEEP{R}  " if i == 0 else f"  {Y}DUPE{R}  "
            score_s = f"sim={mem.get('sim', 1.0):.3f}  " if "sim" in mem else ""
            tier_s  = f"[{mem['tier']}]  "
            snippet = mem["text"].strip()[:100].replace("\n", " ")
            print(f"    {label}{B}{mem['id'][:8]}…{R}  {D}{tier_s}{score_s}{ts}{R}")
            print(f"    {' '*10}{snippet}")

        print()
        if delete:
            to_delete.extend(d["id"] for d in dupes)

    if not delete:
        print(f"  {D}To delete duplicates, re-run with --delete [--yes]{R}\n")
        return

    print(f"  {Y}Will delete {len(to_delete)} duplicate(s).{R}")
    if not yes:
        try:
            ans = input(f"  {Y}Proceed? [y/N]{R} ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print(f"\n  {D}Cancelled.{R}\n")
            return
        if ans not in ("y", "yes"):
            print(f"  {D}Cancelled.{R}\n")
            return

    with MemoryStore(db_path) as store:
        deleted_count = 0
        for mid in to_delete:
            if store.delete(mid):
                deleted_count += 1

    print(f"\n  {G}✓  Deleted {deleted_count} duplicate(s).{R}\n")


def _cmd_reset_counts(db_path: str, ids: list | None, yes: bool) -> None:
    """Reset access_count + last_accessed_at to 0 for all memories or specific IDs."""
    R, B, _, G, Y, D, _ = _R(), _B(), _C(), _G(), _Y(), _D(), _M()
    db_rel = db_path.replace(os.path.expanduser("~"), "~")

    scope = f"{len(ids)} memories" if ids else "ALL memories"
    if not yes:
        print(f"\n  {Y}This will reset access counts for {B}{scope}{R}{Y} in {db_rel}.{R}")
        ans = input("  Continue? [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            print(f"  {D}Aborted.{R}\n")
            return

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        n = store.reset_access_counts(memory_ids=ids)

    print(f"\n  {G}✓{R}  Reset {B}{n}{R} access count(s)  {D}({db_rel}){R}\n")


def _cmd_forget_stale(
    db_path: str,
    half_life: float,
    threshold: float,
    tiers: list | None,
    dry_run: bool,
) -> None:
    """Ebbinghaus decay eviction — prune stale working/episodic memories."""
    R, B, C, G, Y, D, M = _R(), _B(), _C(), _G(), _Y(), _D(), _M()
    db_rel = db_path.replace(os.path.expanduser("~"), "~")
    scan   = tiers or ["working", "episodic"]
    label  = "DRY RUN" if dry_run else "FORGET"

    print(f"\n  {C}{B}◈  {label}{R}  {D}{db_rel}{R}")
    print(f"  {D}half-life={half_life:.0f}d  threshold={threshold:.3f}  tiers={scan}{R}\n")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        result = store.forget_stale(       # always a preview: the delete waits for the answer below
            half_life_days=half_life,
            threshold=threshold,
            tiers=scan,
            dry_run=True,
        )

    candidates = result["candidates"]
    if not candidates:
        print(f"  {G}{B}●  Nothing stale{R}  {D}all memories above importance threshold{R}\n")
        return

    print(f"  {D}{'Candidates' if dry_run else 'Evicted'}:{R}\n")
    for c in candidates:
        score_c = G if c["score"] > 0.4 else Y if c["score"] > 0.1 else D
        print(f"  {D}[{c['tier']:8}]{R}  {score_c}{c['score']:.3f}{R}  "
              f"{D}idle {c['idle_days']:.0f}d{R}  {c['text'][:80]}")
    print()
    n = len(candidates)
    if dry_run:
        print(f"  {M}Would evict {B}{n}{R}{M} memories.  Re-run without --dry-run to apply.{R}\n")
    else:
        try:
            answer = input(f"  {Y}Evict {n} memories? (yes/N) → {R}").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer not in ("yes", "y"):
            print(f"  {D}Aborted — no memories deleted.{R}\n")
            return
        from .store import MemoryStore as _MS2
        with _MS2(db_path) as _st2:
            _st2.forget_stale(half_life_days=half_life, threshold=threshold,
                              tiers=scan, dry_run=False)
        print(f"  {G}{B}●  Evicted {n} memories{R}\n")


def _cmd_sleep(db_path: str, threshold: float, min_accessed: int) -> None:
    """Run the heuristic sleep cycle — episodic consolidation."""
    R, B, C, G, _, D = _R(), _B(), _C(), _G(), _Y(), _D()
    db_rel = db_path.replace(os.path.expanduser("~"), "~")

    print(f"\n  {C}{B}◈  SLEEP{R}  {D}{db_rel}  ·  threshold={threshold:.0%}  "
          f"min_accessed={min_accessed}{R}\n")
    print(f"  {D}Pass 1  graduated promotion  (access_count ≥ {min_accessed} → semantic){R}")
    print(f"  {D}Pass 2  cluster compaction    (cosine ≥ {threshold:.2f} → keep best, delete rest){R}\n")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        result = store.sleep(similarity_threshold=threshold, min_accessed=min_accessed)

    promoted  = result["promoted"]
    compacted = result["compacted"]
    clusters  = result["clusters"]

    if promoted == 0 and compacted == 0:
        print(f"  {D}Nothing to do — episodic tier is empty or all memories below thresholds.{R}\n")
        return

    print(f"  {G}{B}●  Done{R}")
    if promoted:
        print(f"  {B}{promoted:,}{R} episodic memories promoted → semantic")
    if clusters:
        print(f"  {B}{clusters:,}{R} duplicate cluster(s) found  ·  {B}{compacted:,}{R} memories removed")
    print()


def _cmd_consolidate(db_path: str, threshold: float) -> None:
    """Deduplicate near-identical memories using stored embeddings (no model load)."""
    import sqlite3 as _sqlite3
    R, B, C, G, _, D = _R(), _B(), _C(), _G(), _Y(), _D()
    db_rel = db_path.replace(os.path.expanduser("~"), "~")

    try:
        with _sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            before = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    except Exception:
        before = 0

    print(f"\n  {C}{B}◈  CONSOLIDATE{R}  {D}{db_rel}{R}")
    print(f"  {D}threshold: {threshold:.0%}  ·  scanning {before:,} memories ...{R}\n")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        deleted = store.consolidate(similarity_threshold=threshold)

    after = before - deleted
    if deleted == 0:
        print(f"  {G}{B}●  Already clean{R}  "
              f"{D}no near-duplicates found above {threshold:.0%} similarity{R}\n")
    else:
        pct = 100 * deleted / max(before, 1)
        print(f"  {G}{B}●  Done{R}  "
              f"{B}{before:,}{R}{D} → {R}{G}{B}{after:,}{R} memories  "
              f"{D}({deleted:,} removed  ·  {pct:.1f}% reduction){R}\n")


def _cmd_consolidate_llm(
    db_path:     str,
    threshold:   float,
    min_cluster: int,
    tier:        str,
    ollama_model: str | None,
    openai_model: str | None,
    dry_run:     bool,
) -> None:
    """LLM-powered episodic consolidation."""
    import os as _os
    R, B, C, G, Y, M, D = _R(), _B(), _C(), _G(), _Y(), _M(), _D()
    db_rel = db_path.replace(_os.path.expanduser("~"), "~")

    # Build the llm_fn
    llm_fn = None
    if dry_run:
        # dry_run never calls llm_fn — use a sentinel so the path is clear
        llm_fn = None
    elif ollama_model:
        try:
            import requests as _req  # type: ignore
        except ImportError:
            print(f"  {Y}requests is required for Ollama.  "
                  f"pip install requests{R}\n")
            return

        _ollama_base = _os.environ.get(
            "TOTAL_RECALL_OLLAMA_URL", "http://localhost:11434"
        ).rstrip("/")

        def llm_fn(prompt: str) -> str:  # type: ignore[misc]
            r = _req.post(
                f"{_ollama_base}/api/generate",
                json={"model": ollama_model, "prompt": prompt, "stream": False},
                timeout=120,
            )
            r.raise_for_status()
            return r.json().get("response", "")

    elif openai_model:
        try:
            import openai as _oa  # type: ignore
        except ImportError:
            print(f"  {Y}openai is required.  pip install openai{R}\n")
            return

        def llm_fn(prompt: str) -> str:  # type: ignore[misc]
            client = _oa.OpenAI()
            resp = client.chat.completions.create(
                model=openai_model,
                messages=[{"role": "user", "content": prompt}],
            )
            return resp.choices[0].message.content or ""

    elif not dry_run:
        # No LLM specified and not a dry-run — show hint and exit
        print(f"  {Y}Specify --model <ollama-model> or --openai <model>.{R}\n"
              f"  {D}Use --dry-run to preview clusters without an LLM.{R}\n"
              f"  {D}Or set TOTAL_RECALL_OLLAMA_MODEL and re-run without flags.{R}\n")
        return

    mode_str = "DRY RUN" if dry_run else (
        f"ollama:{ollama_model}" if ollama_model else f"openai:{openai_model}"
    )
    print(f"\n  {C}{B}◈  CONSOLIDATE-LLM{R}  {D}{db_rel}{R}")
    print(f"  {D}tier={tier}  threshold={threshold:.2f}  min_cluster={min_cluster}"
          f"  mode={mode_str}{R}\n")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        result = store.consolidate_with_llm(
            llm_fn or (lambda p: ""),  # dry_run never calls this
            similarity_threshold=threshold,
            min_cluster_size=min_cluster,
            tier=tier,
            dry_run=dry_run,
        )

    if dry_run:
        plan = result["dry_run_plan"]
        if not plan:
            print(f"  {G}{B}●  No clusters found{R}  "
                  f"{D}no pairs above {threshold:.0%} similarity{R}\n")
            return
        print(f"  {B}{len(plan)} cluster(s) found:{R}\n")
        for i, cluster in enumerate(plan, 1):
            print(f"  {M}Cluster {i}:{R}")
            for m in cluster["members"]:
                print(f"    {D}• {m['text'][:90]}{R}")
            print()
        print(f"  {Y}Re-run with --model or --openai to consolidate.{R}\n")
    else:
        if result["memories_created"] == 0:
            print(f"  {G}{B}●  Nothing to consolidate{R}\n")
        else:
            print(f"  {G}{B}●  Done{R}  "
                  f"{B}{result['memories_created']}{R}{D} summaries stored  "
                  f"·  {result['memories_deleted']} originals removed{R}\n")


def _cmd_forget(query: str, db_path: str, threshold: float, yes: bool) -> None:
    """Semantic targeted deletion — remove memories about a stale topic."""
    R, B, C, _, G, Y, D = _R(), _B(), _C(), _M(), _G(), _Y(), _D()
    from .store import MemoryStore

    with MemoryStore(db_path) as store:
        candidates = store.search(query, k=20)

    to_del = [r for r in candidates if r["score"] >= threshold
              and not (r.get("metadata") or {}).get("pinned")]   # store.forget spares pinned ones

    if not to_del:
        print(f"\n  {D}No memories match {B}{query!r}{R} {D}≥ {threshold:.0%}{R}\n")
        return

    print(f"\n  {B}Forget:{R} {query!r}  {D}[{len(to_del)} match(es) ≥ {threshold:.0%}]{R}\n")
    for r in to_del[:8]:
        meta    = r.get("metadata") or {}
        src     = meta.get("source_path", "")
        src_rel = src.replace(os.path.expanduser("~"), "~") if src else ""
        preview = r["text"][:90].replace("\n", " ")
        score_c = G if r["score"] > 0.85 else Y
        print(f"    {C}[{r['tier']:8}]{R}  {score_c}{r['score']:.3f}{R}  {preview}")
        if src_rel:
            print(f"             {D}{src_rel}{R}")
    if len(to_del) > 8:
        print(f"    {D}... and {len(to_del) - 8} more{R}")

    if not yes:
        try:
            answer = input(
                f"\n  {B}Delete {len(to_del)} memories?{R} {D}[y/N]{R} "
            ).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print(f"\n  {D}Aborted.{R}")
            sys.exit(0)
        if answer not in ("y", "yes"):
            print(f"  {D}Aborted.{R}")
            sys.exit(0)

    with MemoryStore(db_path) as store:
        n = store.forget(query, threshold=threshold)
    print(f"  {G}{B}●  Deleted {n} memories.{R}\n")


def _cmd_init() -> None:
    """
    Zero-friction onboarding wizard (T3.1).
    Asks 3 questions, writes ~/.total_recall_config.json,
    wires the MCP stanza into VS Code or Claude Desktop,
    runs `boot .`, and prints a suggested first query.
    """
    import shutil
    import subprocess as _sp

    R, B, C, G, Y, D, M = _R(), _B(), _C(), _G(), _Y(), _D(), _M()
    W = 66

    def _box(plain: str, color: str = "") -> str:
        padded = f"{plain:^{W}}"
        inner = f"{color}{padded}{R}" if color else padded
        return f"  {C}\u2551{R}{inner}{C}\u2551{R}"

    def _ask(prompt: str, default: str = "", choices: list | None = None) -> str:
        hint = f" [{default}]" if default else ""
        if choices:
            hint = f" ({'/'.join(choices)}){hint}"
        try:
            val = input(f"  {C}?{R}  {B}{prompt}{R}{hint}: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            sys.exit(0)
        return val or default

    print()
    print(f"  {C}\u2554{'═' * W}\u2557{R}")
    print(_box(""))
    print(_box("\u25c8  T O T A L   R E C A L L  \u00b7  SETUP WIZARD", f"{B}{C}"))
    print(_box("Let's get you set up in under 30 seconds", f"{D}"))
    print(_box(""))
    print(f"  {C}\u255a{'═' * W}\u255d{R}")
    print()

    # Q1: project type
    project_type = _ask(
        "Project type",
        default="code",
        choices=["code", "notes", "research"],
    ).lower()
    if project_type not in ("code", "notes", "research"):
        project_type = "code"

    # Q2: DB location
    default_db = os.environ.get(
        "TOTAL_RECALL_DB",
        str(Path.home() / ".total_recall.db"),
    )
    db_path_raw = _ask("Database location", default=default_db)
    db_path = os.path.expanduser(db_path_raw)

    # Q3: MCP integration target
    print()
    print(f"  {D}  Where should total-recall be wired as an MCP server?{R}")
    mcp_target = _ask(
        "MCP target",
        default="vscode",
        choices=["vscode", "claude", "both", "skip"],
    ).lower()
    if mcp_target not in ("vscode", "claude", "both", "skip"):
        mcp_target = "vscode"

    # Resolve the total-recall executable
    tr_bin = shutil.which("total-recall")
    mcp_stanza = {
        "total-recall": {
            "command": tr_bin if tr_bin else sys.executable,
            "args": [] if tr_bin else ["-m", "total_recall"],
            "env": {"TOTAL_RECALL_DB": db_path},
        }
    }

    # Write ~/.total_recall_config.json
    config = {
        "version": 1,
        "db_path": db_path,
        "project_type": project_type,
        "mcp_target": mcp_target,
    }
    config_path = Path.home() / ".total_recall_config.json"
    config_path.write_text(json.dumps(config, indent=2) + "\n")
    print(f"\n  {G}\u2713{R}  Config written to {D}{config_path}{R}")

    def _patch_vscode_mcp() -> None:
        vscode_mcp_candidates = [
            Path.home() / ".config" / "Code" / "User" / "mcp.json",
            Path.home() / "Library" / "Application Support" / "Code" / "User" / "mcp.json",
            Path(os.environ.get("APPDATA", "")) / "Code" / "User" / "mcp.json",
        ]
        for cand in vscode_mcp_candidates:
            if cand.parent.exists():
                try:
                    data = json.loads(cand.read_text()) if cand.exists() else {}
                    data.setdefault("servers", {})["total-recall"] = mcp_stanza["total-recall"]
                    cand.write_text(json.dumps(data, indent=2) + "\n")
                    print(f"  {G}\u2713{R}  VS Code MCP wired  \u2192  {D}{cand}{R}")
                    return
                except Exception as exc:
                    print(f"  {Y}\u26a0{R}  Could not patch {cand}: {exc}")
        print(f"  {Y}\u26a0{R}  VS Code mcp.json not found \u2014 add manually:")
        print(json.dumps({"servers": mcp_stanza}, indent=2))

    def _patch_claude_desktop_mcp() -> None:
        claude_candidates = [
            Path.home() / ".config" / "claude" / "claude_desktop_config.json",
            Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json",
            Path(os.environ.get("APPDATA", "")) / "Claude" / "claude_desktop_config.json",
        ]
        for cand in claude_candidates:
            if cand.parent.exists():
                try:
                    data = json.loads(cand.read_text()) if cand.exists() else {}
                    data.setdefault("mcpServers", {})["total-recall"] = mcp_stanza["total-recall"]
                    cand.write_text(json.dumps(data, indent=2) + "\n")
                    print(f"  {G}\u2713{R}  Claude Desktop MCP wired  \u2192  {D}{cand}{R}")
                    return
                except Exception as exc:
                    print(f"  {Y}\u26a0{R}  Could not patch {cand}: {exc}")
        print(f"  {Y}\u26a0{R}  Claude Desktop config not found \u2014 add manually:")
        print(json.dumps({"mcpServers": mcp_stanza}, indent=2))

    if mcp_target in ("vscode", "both"):
        _patch_vscode_mcp()
    if mcp_target in ("claude", "both"):
        _patch_claude_desktop_mcp()

    # Set TOTAL_RECALL_DB for this process so boot uses the right path
    os.environ["TOTAL_RECALL_DB"] = db_path

    # Run boot .
    print()
    print(f"  {C}{B}\u25c8  Indexing current directory \u2026{R}")
    try:
        _sp.run(
            [sys.executable, "-m", "total_recall", "boot", str(Path.cwd()), "--no-explore"],
            check=True,
            env={**os.environ, "TOTAL_RECALL_DB": db_path},
        )
    except _sp.CalledProcessError:
        print(f"  {Y}\u26a0{R}  boot . failed \u2014 run manually: total-recall boot .")

    # Done
    print()
    print(f"  {G}{B}\u2713  Setup complete!{R}")
    print()
    print(f"  {D}Try:{R}")
    sample = {
        "code": "what is the main entry point of this project",
        "notes": "what are my most recent notes about",
        "research": "what is the core hypothesis of this research",
    }.get(project_type, "what do I know about this project")
    print(f"    {C}total-recall ask {sample!r}{R}")
    print()



def _cmd_stats(db_path: str, agent: str | None = None) -> None:
    import datetime
    import os.path

    from .store import MemoryStore

    with MemoryStore(db_path) as store:
        stats     = store.stats()
        all_tags  = store.tags()
        db_size   = os.path.getsize(db_path) if os.path.exists(db_path) else 0

        # Age distribution — count memories by age bucket
        now = __import__("time").time()
        buckets = {"< 1 day": 0, "1–7 days": 0, "1–4 weeks": 0, "> 4 weeks": 0}
        _age_where = "WHERE agent_id = ?" if agent else ""
        _age_params = (agent,) if agent else ()
        rows = store._conn.execute(
            f"SELECT created_at FROM memories {_age_where} ORDER BY created_at",
            _age_params,
        ).fetchall()
        oldest_ts = rows[0][0] if rows else now
        for (ts,) in rows:
            age_d = (now - ts) / 86400
            if age_d < 1:
                buckets["< 1 day"] += 1
            elif age_d < 7:
                buckets["1–7 days"] += 1
            elif age_d < 28:
                buckets["1–4 weeks"] += 1
            else:
                buckets["> 4 weeks"] += 1

    R, B, C, _, G, Y, D = _R(), _B(), _C(), _M(), _G(), _Y(), _D()
    db_rel  = db_path.replace(os.path.expanduser("~"), "~")
    db_mb   = db_size / (1024 * 1024)
    total   = stats["total"]
    age_str = datetime.datetime.fromtimestamp(oldest_ts).strftime("%Y-%m-%d") if rows else "—"

    agent_label = f"  {Y}agent={B}{agent}{R}" if agent else ""
    print(f"\n  {C}{B}◈  STATS{R}  {D}{db_rel}{R}{agent_label}\n")

    # ── Tier breakdown ──
    print(f"  {B}Memory tiers{R}")
    print(f"  {D}{'Tier':<12}  {'Count':>7}  {'Capacity':>9}  {'Fill':>6}  {'Bar':^20}{R}")
    print(f"  {D}{'─'*60}{R}")
    for tier_name, info in stats["tiers"].items():
        fill  = info["pct_full"]
        bar_w = 20
        fill_n = int(bar_w * fill / 100)
        bar    = "█" * fill_n + "░" * (bar_w - fill_n)
        color  = Y if fill > 70 else G
        print(f"  {C}{tier_name:<12}{R}  {info['count']:>7,}  {info['capacity']:>9,}  "
              f"{color}{fill:>5.1f}%{R}  {D}{bar}{R}")
    print(f"  {D}{'─'*60}{R}")
    print(f"  {B}{'TOTAL':<12}{R}  {Y}{total:>7,}{R}  "
          f"{D}db size: {db_mb:.2f} MB  ·  oldest: {age_str}{R}\n")

    # ── Age distribution ──
    if total > 0:
        print(f"  {B}Age distribution{R}")
        for bucket, cnt in buckets.items():
            pct = 100 * cnt / total if total else 0
            bar_fill = int(20 * cnt / total) if total else 0
            bar = "█" * bar_fill + "░" * (20 - bar_fill)
            color = G if bucket == "< 1 day" else D
            print(f"  {D}{bucket:<12}{R}  {color}{cnt:>5,}  {D}{bar}  {pct:>5.1f}%{R}")
        print()

    # ── Kind breakdown (Sprint A3) ──
    kinds = stats.get("kinds") or {}
    if total > 0 and kinds:
        print(f"  {B}Kind breakdown{R}")
        max_k = max(len(k) for k in kinds)
        for kind_name, cnt in kinds.items():
            pct = 100 * cnt / total if total else 0
            bar_fill = int(20 * cnt / total) if total else 0
            bar = "█" * bar_fill + "░" * (20 - bar_fill)
            color = G if kind_name != "unclassified" else Y
            print(f"  {C}{kind_name:<{max_k}}{R}  "
                  f"{color}{cnt:>5,}{R}  {D}{bar}  {pct:>5.1f}%{R}")
        print()

    # ── Tag summary ──
    if all_tags:
        top_n = min(10, len(all_tags))
        print(f"  {B}Top {top_n} tag(s){R}  {D}(total: {len(all_tags)}  · "
              f"  use 'total-recall tags' for full list){R}")
        max_tag = max(len(t["tag"]) for t in all_tags[:top_n])
        for entry in all_tags[:top_n]:
            tier_breakdown = "  ".join(
                f"{t[0].upper()}:{n}" for t, n in sorted(entry["tiers"].items())
            )
            color = G if entry["count"] >= 3 else Y
            print(f"  {C}{entry['tag']:<{max_tag}}{R}  {color}{entry['count']:>5}{R}"
                  f"  {D}{tier_breakdown}{R}")
        if len(all_tags) > top_n:
            print(f"  {D}… and {len(all_tags) - top_n} more  (run 'total-recall tags' to see all){R}")
        print()
    else:
        print(f"  {D}No tagged memories.  Use 'store --tag <TAG>' to tag memories.{R}\n")

    # ── Quick health hints ──
    hints: list[str] = []
    working_fill = stats["tiers"].get("working", {}).get("pct_full", 0)
    episodic_fill = stats["tiers"].get("episodic", {}).get("pct_full", 0)
    if working_fill > 80:
        hints.append(f"{Y}Working tier >80% full — consider running 'sleep' to promote to semantic{R}")
    if episodic_fill > 80:
        hints.append(f"{Y}Episodic tier >80% full — run 'sleep' or 'decay' to free space{R}")
    if buckets.get("> 4 weeks", 0) > 50:
        hints.append(f"{D}>{buckets['> 4 weeks']} memories older than 4 weeks — 'decay' to prune cold ones{R}")
    if hints:
        print(f"  {B}Health hints{R}")
        for h in hints:
            print(f"  ⚑  {h}")
        print()


def _cmd_search(query: str, k: int, tier: str | None, db_path: str,
                expand: bool = False, rrf: bool = False,
                tag: str | None = None) -> None:
    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        results = store.search(query, k=k, tier=tier, expand=expand, rrf=rrf)

    # Apply tag filter post-search (metadata is not indexed for SQL filter)
    if tag:
        results = [r for r in results
                   if (r.get("metadata") or {}).get("tag") == tag]

    R, B, C, M, G, Y, D = _R(), _B(), _C(), _M(), _G(), _Y(), _D()
    db_rel = db_path.replace(os.path.expanduser("~"), "~")
    if not results:
        tag_hint = f"  tag={tag!r}" if tag else ""
        print(f"\n  {D}No results for {R}{B}{query!r}{R}{D}{tag_hint}{R}")
        print(f"  {D}Suggestions:{R}")
        print(f"    {D}·  try {R}total-recall search {query!r} --k 20{D}  (more results){R}")
        if tier:
            print(f"    {D}·  remove {R}--tier {tier}{D}  to search all tiers{R}")
        else:
            print(f"    {D}·  try {R}total-recall ask {query!r}{D}  for Q&A style results{R}")
        print(f"    {D}·  try {R}total-recall recent{D}  to see what's indexed{R}")
        print()
        return

    tag_str = f"  tag={tag}" if tag else ""
    print(f"\n  {C}{B}◈  SEARCH{R}  {B}{query!r}{R}  {D}[{len(results)} result(s)  ·  {db_rel}{tag_str}]{R}\n")
    for i, r in enumerate(results, 1):
        meta    = r.get("metadata") or {}
        src     = meta.get("source_path", "")
        lbl     = meta.get("auto_context", "")
        ann     = meta.get("annotation", "")
        src_rel = src.replace(os.path.expanduser("~"), "~") if src else ""
        score   = r["score"]

        # Colored score bar: 8 blocks filled proportionally
        filled     = round(score * 8)
        bar_filled = "█" * filled
        bar_empty  = "░" * (8 - filled)
        score_c    = G if score > 0.7 else Y if score > 0.4 else D
        score_str  = f"{score_c}{bar_filled}{bar_empty} {score:.0%}{R}"

        line1 = f"  {D}{i:>2}.{R} {C}[{r['tier']:8}]{R}  {score_str}"
        if src_rel:
            line1 += f"  {D}{src_rel}{R}"
        print(line1)
        if lbl:
            print(f"       {M}⬡  {lbl[:100]}{R}")
        print(f"       {_highlight(r['text'], query, max_len=140)}")
        if ann:
            print(f"       {Y}⚑  {ann[:100]}{R}")
    print()


def _cmd_ask(question: str, k: int, tier: str | None, db_path: str,
             tag: str | None = None, dreams: bool = False) -> None:
    """Semantic Q&A — search memory and format results as a readable briefing."""
    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        results = store.search(question, k=k, tier=tier, expand=True, touch=True)

    if dreams:
        tag = "__backlog_run__"

    if tag:
        results = [r for r in results
                   if (r.get("metadata") or {}).get("__tag__") == tag
                   or (r.get("metadata") or {}).get("tag") == tag]

    # Filter out auto-indexed FILE: code-index entries — not useful as Q&A answers
    filtered_results = [
        r for r in results
        if not (r["tier"] == "working" and r["text"].startswith("FILE:"))
    ]
    auto_filtered = len(results) - len(filtered_results)
    results = filtered_results

    R, B, C, M, G, Y, D = _R(), _B(), _C(), _M(), _G(), _Y(), _D()
    db_rel = db_path.replace(os.path.expanduser("~"), "~")
    W = min(os.get_terminal_size(1).columns - 8, 100) if sys.stdout.isatty() else 90

    print(f"\n  {C}{B}◈  ASK{R}  {B}{question!r}{R}")
    count_str = f"{len(results)} relevant memor{'y' if len(results)==1 else 'ies'}"
    if auto_filtered:
        count_str += f"  {D}({auto_filtered} code-index entries filtered){R}"
    print(f"  {D}{db_rel}  ·  {count_str}{R}\n")

    if not results:
        print(f"  {D}No relevant memories found.{R}")
        if tag:
            print(f"  {D}(tag filter: {tag!r}){R}")
        print(f"  {D}Try: total-recall store '<some context>' to save relevant info,{R}")
        print(f"  {D}or: total-recall search {question!r} for raw search results.{R}")
        print()
        return

    import datetime as _dt_ask
    _TIER_C_ASK = {"working": C, "episodic": Y, "semantic": G}

    for i, r in enumerate(results, 1):
        meta    = r.get("metadata") or {}
        src     = meta.get("source_path", "")
        lbl     = meta.get("auto_context", meta.get("label", ""))
        ts      = r.get("created_at") or meta.get("stored_at", "")
        score_c = G if r["score"] > 0.7 else Y if r["score"] > 0.5 else D
        tier_c  = _TIER_C_ASK.get(r["tier"], D)

        # Format timestamp
        ts_str = ""
        if ts:
            try:
                ts_str = _dt_ask.datetime.fromtimestamp(float(ts)).strftime("%b %-d")
            except Exception:
                pass

        src_rel = src.replace(os.path.expanduser("~"), "~") if src else ""
        score_pct = f"{r['score']:.0%}"
        is_dream = (r.get('metadata') or {}).get('__tag__') == '__backlog_run__'
        dream_badge = f"  {M}✦ dream{R}" if is_dream else ""
        header = f"  {B}{i}.{R}  {tier_c}[{r['tier']}]{R}  {score_c}{score_pct}{R}{dream_badge}"
        if ts_str:
            header += f"  {D}{ts_str}{R}"
        if src_rel:
            header += f"  {D}{src_rel}{R}"
        elif lbl and len(lbl) <= 60:
            header += f"  {M}{lbl}{R}"
        print(header)

        # Text: show first 6 non-empty lines, then hint
        lines = [ln for ln in r["text"].strip().split("\n") if ln.strip()]
        visible = lines[:6]
        for line in visible:
            print(f"  {D}  {_highlight(line, question, max_len=W)}{R}")
        if len(lines) > 6:
            print(f"  {D}  … {len(lines)-6} more lines — total-recall recall {r['id'][:8]}{R}")
        print()

    print(f"  {D}── {len(results)} result(s)  ·  use 'total-recall recall <id>' for full text ──{R}\n")


def _cmd_clear(tier: str | None, db_path: str, yes: bool) -> None:
    R, B, M, D = _R(), _B(), _M(), _D()
    scope = f"tier='{tier}'" if tier else f"{M}ALL tiers{R}"
    if not yes:
        try:
            answer = input(f"  {B}Clear memories ({scope}) in {db_path}?{R} {D}[y/N]{R} ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print(f"\n  {D}Aborted.{R}")
            sys.exit(0)
        if answer not in ("y", "yes"):
            print(f"  {D}Aborted.{R}")
            sys.exit(0)

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        n = store.clear(tier=tier)
    print(f"  Deleted {B}{n}{R} memories from {scope}.\n")


# ── Version helper ────────────────────────────────────────────────────────────

def _get_version() -> str:
    try:
        from . import __version__
        return __version__
    except Exception:
        return "unknown"


def _cmd_boot(
    path: str,
    db_path: str,
    port: int,
    host: str,
    force: bool,
    exts: list,
    tier: str,
    strategy: str,
    no_explore: bool = False,
    no_map: bool = False,
    pagerank: bool = False,
    verbose_sync: bool = False,
    dream: bool = False,
    backlog: bool = False,
    dream_idle: float = 20.0,
) -> None:
    """Start live-sync daemon + Memory Explorer in one shot."""
    import json as _json_boot
    R, B, C, M, G, Y, D = _R(), _B(), _C(), _M(), _G(), _Y(), _D()
    _tty = sys.stdout.isatty()

    strategy   = _live_sync_strategy(strategy)
    watch_path = Path(path).resolve()
    if not watch_path.exists():
        print(f"\n  {M}✗  Path not found:{R} {B}{watch_path}{R}\n", file=sys.stderr)
        sys.exit(1)

    db_rel  = db_path.replace(os.path.expanduser("~"), "~")
    ext_str = "  ".join(exts)
    sep     = f"  {D}{'─' * 54}{R}"

    # ── peek at current memory count (fast direct SQL, no model load) ─────────
    _mem_count = 0
    try:
        import sqlite3 as _sql_boot
        _bc = _sql_boot.connect(db_path, timeout=2)
        _mem_count = _bc.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        _bc.close()
    except Exception:
        pass

    # ── boot sequence display ─────────────────────────────────────────────────
    print(f"\n  {C}{B}◈  T O T A L   R E C A L L  ·  B O O T   S E Q U E N C E{R}")
    print(sep)
    _mem_str = f"  {D}({_mem_count:,} memories){R}" if _mem_count else ""
    print(f"  {G}▸{R}  {D}DATABASE {R}  {B}{db_rel}{R}{_mem_str}")
    print(f"  {G}▸{R}  {D}WATCHING {R}  {B}{watch_path}{R}")
    print(f"  {G}▸{R}  {D}EXTS     {R}  {B}{ext_str}{R}")
    print(f"  {G}▸{R}  {D}TIER     {R}  {B}{tier}{R}")
    print(f"  {G}▸{R}  {D}STRATEGY {R}  {B}{strategy}{R}")
    if no_map or os.environ.get("TOTAL_RECALL_REPO_MAP", "on").lower() == "off":
        print(f"  {G}▸{R}  {D}REPO MAP {R}  {D}disabled (--no-map){R}")
    else:
        print(f"  {G}▸{R}  {D}REPO MAP {R}  {B}auto-build on start{R}")
    if no_explore:
        print(f"  {G}▸{R}  {D}EXPLORER {R}  {D}disabled (--no-explore){R}")
    else:
        _url  = f"http://{host}:{port}"
        _link = f"\033]8;;{_url}\033\\{_url}\033]8;;\033\\" if _tty else _url
        print(f"  {G}▸{R}  {D}EXPLORER {R}  {B}{_link}{R}")
    # auto-enable backlog when API key is present and --dream requested
    _api_key_present = bool(
        os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("GITHUB_TOKEN")
        or os.environ.get("TOTAL_RECALL_LLM_API_KEY")
    )
    _do_backlog = backlog or (dream and _api_key_present)
    if dream:
        _backlog_note = f"  {D}(backlog → Claude){R}" if _do_backlog else ""
        _dream_label  = "dream + backlog" if _do_backlog else "dream"
        print(f"  {G}▸{R}  {D}DREAM    {R}  {B}{_dream_label}  idle≥{dream_idle:.0f}m{R}{_backlog_note}")
    print(sep)
    print()

    # ── build repo map (synchronous, before daemon) ─────────────────────────
    if not no_map and os.environ.get("TOTAL_RECALL_REPO_MAP", "on").lower() != "off":
        try:
            from total_recall.repo_map import build_repo_map as _build_map
            _use_pr = pagerank or os.environ.get("TOTAL_RECALL_REPO_MAP_PAGERANK", "off").lower() == "on"
            print(f"  {G}▶{R}  Building repo map…", end="", flush=True)
            n = _build_map(watch_path, db_path=db_path, pagerank=_use_pr)
            pr_note = "  (PageRank)" if _use_pr else ""
            print(f"  {G}✓{R}  {n} files indexed into repo map{pr_note}")
        except Exception as _exc:  # noqa: BLE001
            print(f"  {Y}⚠{R}  Repo map skipped: {_exc}")

    # ── launch live-sync daemon ───────────────────────────────────────────────
    sync_cmd = [
        sys.executable, "-m", "total_recall.live_sync",
        str(watch_path),
        "--db",       db_path,
        "--tier",     tier,
        "--strategy", strategy,
        "--exts",     *exts,
    ]
    # Default: suppress per-file progress chatter from the live_sync subprocess.
    # Pass --verbose-sync to boot to see every file as it's indexed.
    if not verbose_sync:
        sync_cmd.append("--quiet")
    sync_proc = subprocess.Popen(sync_cmd)
    print(f"  {G}✓{R}  Live-sync  {D}watching {watch_path.name}/  (PID {sync_proc.pid}){R}")

    # ── optionally launch dream daemon ────────────────────────────────────────
    dream_proc    = None
    _status_path  = (db_path.replace(".db", "_dream_status.json")
                     if db_path.endswith(".db") else db_path + "_dream_status.json")
    _status_rel   = _status_path.replace(os.path.expanduser("~"), "~")
    if dream:
        dream_cmd = [
            sys.executable, "-m", "total_recall",
            "dream",
            "--db",   db_path,
            "--idle", str(dream_idle),
        ]
        if _do_backlog:
            dream_cmd.append("--backlog")
        # Silence dream's own banner/cycle chatter — boot owns the terminal.
        # Cycle results are visible via `total-recall dream-status` or the Explorer.
        dream_proc = subprocess.Popen(
            dream_cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _dream_label = "dream + backlog" if _do_backlog else "dream"
        print(f"  {G}✓{R}  Dream      {D}{_dream_label}  idle≥{dream_idle:.0f}m  (PID {dream_proc.pid}){R}")

    # ── ready banner ──────────────────────────────────────────────────────────
    _ready_parts = [f"{_mem_count:,} memories" if _mem_count else ""]
    if dream:
        _ready_parts.append(f"dream fires after {dream_idle:.0f}m idle")
    if not no_explore:
        _ready_parts.append(f"explorer → http://{host}:{port}")
    _ready_str = "  ·  ".join(p for p in _ready_parts if p)
    print(f"\n  {G}◉  All systems running{R}  {D}·  {_ready_str}{R}")
    print(f"  {D}     Ctrl+C stops everything{R}")
    if dream:
        print(f"  {D}     dream-status  →  {_status_rel}{R}")
    print()

    def _cleanup(signum=None, frame=None):
        sync_proc.terminate()
        if dream_proc is not None:
            dream_proc.terminate()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _cleanup)

    if no_explore:
        # Index-only mode: live ticker showing elapsed time + dream cycle count
        import threading as _thr_boot
        _start_ts = time.monotonic()
        _stop_evt = _thr_boot.Event()

        def _ticker() -> None:
            _last_cycles = -1
            while not _stop_evt.wait(15):
                elapsed = int(time.monotonic() - _start_ts)
                h, rem  = divmod(elapsed, 3600)
                m, s    = divmod(rem, 60)
                ts_str  = f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
                _cycles_str = ""
                if dream:
                    try:
                        with open(_status_path) as _sf:
                            _ds = _json_boot.load(_sf)
                        _c  = _ds.get("cycles_done", 0)
                        _st = _ds.get("state", "idle")
                        _ni = _ds.get("next_cycle_in", 0.0)
                        _ni_str = f"{_ni/60:.0f}m" if _ni > 90 else f"{_ni:.0f}s"
                        _cycles_str = f"  dream={_st} cycles={_c} next={_ni_str}"
                    except Exception:
                        pass
                print(f"  {D}[{ts_str}]  live-sync running{_cycles_str}{R}", flush=True)

        _thr_boot.Thread(target=_ticker, daemon=True).start()
        try:
            sync_proc.wait()
        except KeyboardInterrupt:
            pass
        finally:
            _stop_evt.set()
            _cleanup()
    else:
        time.sleep(0.5)
        try:
            _cmd_explore(db_path, port, host, force, no_browser=not _tty)
        finally:
            _cleanup()


# ── Hive Mind commands ────────────────────────────────────────────────────────

def _cmd_hive_server(
    db_path:    str,
    host:       str  = "127.0.0.1",
    port:       int  = 8000,
    secret:     str  = "",
    no_browser: bool = False,
    log_level:  str  = "info",
) -> None:
    """Start the Hive Mind network server."""
    # Inject encrypted secrets before anything reads os.environ.
    # Explicit env vars always win — inject_into_environ uses setdefault().
    from ._secrets import inject_into_environ as _inject
    _inject()
    from .hive_server import serve
    try:
        serve(
            db_path    = db_path,
            host       = host,
            port       = port,
            secret     = secret,
            no_browser = no_browser,
            log_level  = log_level,
        )
    except FileNotFoundError as exc:
        print(f"\n  ✗  {exc}\n", file=sys.stderr)
        sys.exit(1)


def _cmd_hive_status(url: str = "") -> None:
    """Ping the Hive Mind server and print memory stats."""
    import os as _os

    try:
        import httpx
    except ImportError:
        print("\n  ✗  httpx is required:  pip install httpx\n")
        sys.exit(1)

    R, B, C, G, Y, D, M = _R(), _B(), _C(), _G(), _Y(), _D(), _M()
    sep = f"  {D}{'─' * 54}{R}"

    hive_url = (url or _os.environ.get("HIVE_URL", "") or "http://127.0.0.1:8000").rstrip("/")
    token    = _os.environ.get("HIVE_TOKEN", "")
    headers  = {"Authorization": f"Bearer {token}"} if token else {}

    print(f"\n  {C}{B}◈  Hive Mind Status{R}")
    print(sep)
    print(f"  {G}▸{R}  {D}SERVER   {R}  {B}{hive_url}{R}")

    try:
        with httpx.Client(headers=headers, timeout=5.0) as client:
            # Health check
            h = client.get(f"{hive_url}/health")
            if h.status_code != 200:
                print(f"  {M}✗{R}  Server returned HTTP {h.status_code}")
                sys.exit(1)

            print(f"  {G}✓{R}  {D}HEALTH   {R}  {G}online{R}")

            # Stats
            s = client.get(f"{hive_url}/api/stats")
            if s.status_code == 401:
                print(f"  {Y}!{R}  {D}STATS    {R}  {Y}auth required — set HIVE_TOKEN{R}")
            elif s.status_code == 200:
                stats = s.json()
                total = sum(
                    v.get("count", 0) for v in stats.values()
                    if isinstance(v, dict)
                )
                print(f"  {G}▸{R}  {D}MEMORIES {R}  {B}{total:,} total{R}")
                for tier, info in sorted(stats.items()):
                    if isinstance(info, dict) and "count" in info:
                        print(f"  {D}   {tier:<10}{R}  {info['count']:>6,}")
    except httpx.ConnectError:
        print(f"  {M}✗{R}  Cannot reach {hive_url}")
        print(f"  {D}   Start with:  total-recall hive-server{R}")
        sys.exit(1)

    print(sep)
    print()


_DB_WAIT = 10.0   # seconds explore waits for the Hive to create a database before it creates one itself


def _db_ready(db_path: str, wait: float | None = None) -> str:
    """Make sure the board has a database to open: "ready" (it was there), "waited" (the Hive made it) or "created".

    ``hive start --db X &`` and then ``explore --db X`` used to fail with "Database not found": the Hive creates the file a moment
    later. So wait up to ``wait`` seconds for the file and its schema (the Hive is starting), then create it ourselves, with the same
    migrations every MemoryStore runs when it opens a database."""
    import sqlite3
    import time as _time

    from .migrate import MIGRATIONS, current_version
    from .migrate import migrate as _migrate

    latest = max(m.id for m in MIGRATIONS)
    wait = _DB_WAIT if wait is None else wait

    def up_to_date() -> bool:
        if not os.path.exists(db_path):
            return False
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
            try:
                return current_version(conn) >= latest
            finally:
                conn.close()
        except sqlite3.Error:
            return False

    if os.path.exists(db_path):
        return "ready"   # as before: the board opens what is there (the Hive migrates a database when it opens it)
    deadline = _time.monotonic() + wait
    while _time.monotonic() < deadline:
        _time.sleep(0.2)
        if up_to_date():
            return "waited"
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        _migrate(conn)
    finally:
        conn.close()
    return "created"


def _cmd_explore(db_path: str, port: int, host: str, force: bool = False,
                 no_browser: bool = False) -> None:
    """Open the board and the inbox (tools/memory_explorer.py) on a database."""
    import importlib.util

    R, B, M, D = _R(), _B(), _M(), _D()
    db_path = os.path.expanduser(db_path)
    if not os.path.exists(db_path):
        print(f"  {D}No database at {db_path} yet: waiting up to 10 s for the Hive to create it...{R}", flush=True)
    try:
        state = _db_ready(db_path)
    except Exception as exc:   # a folder we may not write to, a file that is not a database
        print(f"\n  {M}✗  Cannot open or create the database:{R} {B}{db_path}{R} ({exc})")
        print(f"  {D}→  Pass --db <path> to a file you can write, or set TOTAL_RECALL_DB{R}\n")
        sys.exit(1)
    if state == "created":
        print(f"  {D}Created {db_path}: an empty backlog. Start the Hive on the same file: total-recall hive start --db {db_path}{R}", flush=True)

    # The Explorer and the board: a source checkout's tools/ first, else the copy the wheel ships inside the package (_explorer/).
    pkg_dir  = Path(__file__).parent          # src/total_recall/
    candidates = [pkg_dir.parent.parent / "tools" / "memory_explorer.py", pkg_dir / "_explorer" / "memory_explorer.py"]
    explorer = next((c for c in candidates if c.exists()), candidates[-1])

    if not explorer.exists():
        print(f"\n  {M}✗  The board's files were not found (looked in {candidates[0].parent} and {candidates[1].parent}).{R}")
        print(f"  {D}→  Reinstall: pip install \"total-recall[hive]\", or from a checkout: pip install -e \".[hive]\"{R}\n")
        sys.exit(1)

    # Patch argv so memory_explorer.main() picks up our args.
    argv = ["memory_explorer", "--db", db_path, "--port", str(port), "--host", host]
    if force:
        argv.append("--force")
    if no_browser or not sys.stdout.isatty():
        argv.append("--no-browser")
    sys.argv = argv
    spec = importlib.util.spec_from_file_location("memory_explorer", explorer)
    mod  = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.main()


def _cmd_demo(args: Any) -> None:
    """Seed the demo backlog once (or again with --fresh), then open the board on it."""
    from .demo import seed
    db = Path(args.db).expanduser()
    if args.fresh and db.exists():
        for f in (db, Path(str(db) + "-wal"), Path(str(db) + "-shm")):
            f.unlink(missing_ok=True)
    if not db.exists():
        db.parent.mkdir(parents=True, exist_ok=True)
        seed(str(db))
    shown = "localhost" if args.host in ("127.0.0.1", "0.0.0.0") else args.host
    print(f"\n  Total Recall demo: a made-up startup backlog in {db}", flush=True)
    print(f"  Open http://{shown}:{args.port}/board  (the inbox first; b for the board, ? for the keys). Ctrl-C stops it.\n", flush=True)
    _cmd_explore(str(db), args.port, args.host, False, no_browser=args.no_browser)


# ── Dream workflow handlers ───────────────────────────────────────────────────

def _cmd_task(args: Any, db_path: str) -> None:
    """Router for `task <subcommand>`."""
    import os as _os
    R, B, C, G, Y, M, D = _R(), _B(), _C(), _G(), _Y(), _M(), _D()

    _STATUS_COLORS = {
        "todo":          D,
        "in-progress":   C,
        "needs-review":  Y,
        "done":          G,
        "rejected":      M,
    }

    from .store import MemoryStore

    if args.task_cmd in ("done", "reject", "update", "rm"):
        # add and list show 8-character ids: accept them (task_ops.resolve_id, as the Hive API does).
        from . import task_ops as _task_ops
        with MemoryStore(db_path) as store:
            try:
                args.id = _task_ops.resolve_id(store._conn, args.id) or args.id
            except _task_ops.Ambiguous as exc:
                print(f"\n  {Y}✗  {exc}{R}\n", file=sys.stderr)
                sys.exit(1)

    if args.task_cmd == "add":
        try:
            with MemoryStore(db_path) as store:
                tid = store.add_task(args.title, args.description, args.priority)
        except ValueError as exc:
            print(f"\n  {Y}✗  {exc}{R}\n", file=sys.stderr)
            sys.exit(1)
        print(f"\n  {G}✓  Task added{R}  {D}{tid[:8]}…{R}  {B}{args.title}{R}")
        print(f"  {D}priority={args.priority}  status=todo{R}\n")

    elif args.task_cmd == "list":
        with MemoryStore(db_path) as store:
            tasks = store.list_tasks(status=args.status)
        if not tasks:
            label = f"status={args.status}" if args.status else "backlog"
            print(f"\n  {D}No tasks in {label}.{R}\n")
            return
        label = args.status or "all"
        print(f"\n  {C}{B}◈  TASK BACKLOG{R}  {D}({label}){R}\n")
        import datetime as _dt
        def _prio_color(p: int) -> str:
            if p == 0:   return "\033[91m\033[1mP0 ★\033[0m"
            if p == 1:   return f"{Y}P1{R}"
            if p == 2:   return f"{C}P2{R}"
            return f"{D}P{p}{R}"

        for t in tasks:
            sc         = _STATUS_COLORS.get(t["status"], D)
            age        = _dt.datetime.fromtimestamp(t["created_at"]).strftime("%b %d")
            prio_str   = _prio_color(t["priority"])
            branch_str = (f"\n    {C}→ branch: {t['branch']}{R}"
                          if t["branch"] else "")
            desc       = t.get("description", "") or ""
            desc_prev  = ""
            if desc:
                dp = desc.replace("\n", " ")[:90]
                desc_prev = (f"\n    {D}{dp}"
                             + ("…" if len(desc) > 90 else "")
                             + f"{R}")
            print(f"  {sc}{t['status']:14s}{R}  {prio_str}  {B}{t['title']}{R}"
                  f"  {D}{age}  {t['id'][:8]}…{R}{branch_str}{desc_prev}")
        print()
        # Actionable hints based on what's in the backlog
        has_todo         = any(t["status"] == "todo" for t in tasks)
        has_needs_review = any(t["status"] == "needs-review" for t in tasks)
        if has_needs_review:
            print(f"  {Y}⬡  Dream branches ready to review:{R}")
            print(f"  {D}    total-recall morning-report{R}")
            print(f"  {D}    total-recall approve <branch>  |  total-recall reject <branch>{R}\n")
        elif has_todo:
            print(f"  {D}Run 'total-recall dream --once --backlog' to let the AI work through todo tasks.{R}\n")

    elif args.task_cmd == "done":
        with MemoryStore(db_path) as store:
            ok = store.update_task(args.id, status="done")
        if ok:
            print(f"\n  {G}✓  Task marked done{R}  {D}{args.id[:8]}…{R}\n")
        else:
            print(f"\n  {Y}Task not found: {args.id}{R}\n", file=sys.stderr)
            sys.exit(1)

    elif args.task_cmd == "reject":
        with MemoryStore(db_path) as store:
            task = store.get_task(args.id)
            ok   = store.update_task(args.id, status="rejected")
            if ok and task:
                note = f"[task-rejected] {task['title']}"
                if args.reason:
                    note += f"  reason={args.reason!r}"
                store.store(note, metadata={"__tag__": "__task_reject__",
                            "task_id": args.id, "reason": args.reason}, tier="semantic")
        if ok:
            print(f"\n  {M}✓  Task rejected{R}  {D}{args.id[:8]}…{R}\n")
        else:
            print(f"\n  {Y}Task not found: {args.id}{R}\n", file=sys.stderr)
            sys.exit(1)

    elif args.task_cmd == "update":
        try:
            with MemoryStore(db_path) as store:
                ok = store.update_task(
                    args.id,
                    status      = args.status,
                    priority    = args.priority,
                    description = args.description,
                )
        except ValueError as exc:
            print(f"\n  {Y}✗  {exc}{R}\n", file=sys.stderr)
            sys.exit(1)
        if ok:
            print(f"\n  {G}✓  Task updated{R}  {D}{args.id[:8]}…{R}\n")
        else:
            print(f"\n  {Y}Task not found: {args.id}{R}\n", file=sys.stderr)
            sys.exit(1)

    elif args.task_cmd == "rm":
        if not getattr(args, "yes", False):
            confirm = input(f"  Delete task {args.id[:8]}…? [y/N] ").strip().lower()
            if confirm not in ("y", "yes"):
                print(f"  {D}Aborted.{R}\n")
                return
        with MemoryStore(db_path) as store:
            ok = store.delete_task(args.id)
        if ok:
            print(f"\n  {G}✓  Task deleted{R}  {D}{args.id[:8]}…{R}\n")
        else:
            print(f"\n  {Y}Task not found: {args.id}{R}\n", file=sys.stderr)
            sys.exit(1)

    else:
        print(f"\n  {D}Usage: total-recall task <add|list|done|reject|update|rm>{R}\n"
              f"  Run 'total-recall task --help' for details.\n")




def _dream_process_tasks(store, max_per_cycle: int = 5) -> dict:
    """
    Heuristic task enrichment — no LLM required.

    For each pending todo task (highest priority first) search the memory store
    for relevant context, write a dream-analysis episodic memory, and optionally
    enrich an empty task description with the top matching snippets.

    Returns: {analyzed, enriched, tasks, current}
    """
    import time as _t
    try:
        tasks = store.list_tasks(status="todo", limit=max_per_cycle)
    except Exception:
        return {"analyzed": 0, "enriched": 0, "tasks": [], "current": ""}

    analyzed  = 0
    enriched  = 0
    task_names: list[str] = []

    for task in tasks:
        query = f"{task['title']} {task.get('description', '')}".strip()[:400]
        try:
            results = store.search(query, k=10, hybrid=True)
        except Exception:
            continue

        relevant = [r for r in results if r.get("score", 0) > 0.22]
        if not relevant:
            continue

        analyzed += 1
        task_names.append(task["title"])
        avg_score    = sum(r["score"] for r in relevant) / len(relevant)
        context_bits = [r["text"][:280].replace("\n", " ") for r in relevant[:6]]

        analysis = (
            f"[Dream Analysis] {task['title']}\n"
            f"Priority: {task['priority']}  "
            f"Relevance: {avg_score:.2f}  "
            f"Related memories: {len(relevant)}\n\n"
            + "\n\n".join(f"Context {i+1}: {t}" for i, t in enumerate(context_bits))
        )

        try:
            store.store(
                analysis,
                metadata={
                    "__tag__":         "__dream_analysis__",
                    "__task_id__":     task["id"],
                    "__task_title__":  task["title"],
                    "__score__":       round(avg_score, 3),
                    "__ctx_count__":   len(relevant),
                    "__analyzed_at__": _t.time(),
                },
                tier="episodic",
            )
        except Exception:
            pass

        # Enrich empty task descriptions with top context
        if not task.get("description") and avg_score > 0.38:
            try:
                store.update_task(
                    task["id"],
                    description=(
                        "[Dream-enriched context]\n"
                        + "\n".join(f"• {t[:180]}" for t in context_bits[:4])
                    ),
                )
                enriched += 1
            except Exception:
                pass

    return {
        "analyzed": analyzed,
        "enriched": enriched,
        "tasks":    task_names,
        "current":  "",
    }


def _dream_process_prompts(store) -> dict:
    """
    Consolidate __user_prompt__ episodic memories into semantic pattern memories.

    Clusters similar prompts and writes a synthesis memory for the group.
    Returns: {processed, groups}
    """
    import time as _t
    try:
        rows = store._conn.execute(
            "SELECT id, text FROM memories "
            "WHERE tier='episodic' "
            "AND metadata_json LIKE '%__user_prompt__%' "
            "ORDER BY created_at DESC LIMIT 40"
        ).fetchall()
    except Exception:
        return {"processed": 0, "groups": 0}

    if not rows:
        return {"processed": 0, "groups": 0}

    processed = len(rows)
    row_ids   = {r[0] for r in rows}
    used: set[str] = set()
    groups_written = 0

    for pid, text in rows:
        if pid in used:
            continue
        used.add(pid)
        try:
            related = store.search(text[:200], k=12, tier="episodic")
        except Exception:
            continue

        group_texts = [text]
        for r in related:
            rid = r.get("id", "")
            if rid and rid not in used and rid in row_ids and r.get("score", 0) > 0.65:
                group_texts.append(r["text"])
                used.add(rid)

        if len(group_texts) < 2:
            continue

        summary = (
            f"[Prompt Pattern] {len(group_texts)} related prompts:\n"
            + "\n".join(f"• {t[:200]}" for t in group_texts[:6])
        )
        try:
            store.store(
                summary,
                metadata={
                    "__tag__":     "__prompt_synthesis__",
                    "__count__":   len(group_texts),
                    "__built_at__": _t.time(),
                },
                tier="semantic",
            )
            groups_written += 1
        except Exception:
            pass

    return {"processed": processed, "groups": groups_written}


def _dream_run_backlog_claude(
    store,
    db_path: str,
    max_items: int = 5,
    model: str = "claude-sonnet-4-5",
    force: bool = False,
) -> dict:
    """
    Run Claude on open backlog items during a sleep cycle.

     When ANTHROPIC_API_KEY, GITHUB_TOKEN, or TOTAL_RECALL_LLM_API_KEY is set
     this delegates to ``DreamSandbox.run_vision_rem()`` for full
     code-implementation with git branch isolation, pytest self-correction,
     and structured dream_results.

     Falls back to lightweight text analysis when no git repo / API key found.

     Returns: {processed, skipped, items}
     """
    import json as _j
    import os as _os
    import pathlib as _pl
    import time as _t

    # Any of these keys (or a local Ollama model) unlocks the REM engine
    _has_key = (
        _os.environ.get("ANTHROPIC_API_KEY", "")
        or _os.environ.get("GITHUB_TOKEN", "")
        or _os.environ.get("TOTAL_RECALL_LLM_API_KEY", "")
        or _os.environ.get("TOTAL_RECALL_OLLAMA_MODEL", "")
    )
    if not _has_key:
        return {"processed": 0, "skipped": True, "items": []}

    # ── Attempt Vision REM engine ────────────────────────────────────────────────────────
    from .sandbox import DreamSandbox, VisionAligner, make_tool_executor

    repo_root = ""
    check = _pl.Path(db_path).resolve().parent
    for _ in range(8):
        if (check / ".git").is_dir():
            repo_root = str(check)
            break
        check = check.parent

    if repo_root:
        try:
            aligner  = VisionAligner(repo_root, _has_key)
            executor = make_tool_executor(repo_root, model=model)
            sandbox  = DreamSandbox(repo_root=repo_root, store=store)
            report   = sandbox.run_vision_rem(
                vision_aligner=aligner,
                tool_executor=executor,
                max_tasks=max_items,
                repair_rounds=3,
                force=force,
            )
            names = [o.task.title for o in report.outcomes]
            return {"processed": report.tasks_done, "skipped": False, "items": names}
        except Exception as _exc:
            import logging as _log
            _log.getLogger(__name__).warning(
                "_dream_run_backlog_claude: run_vision_rem failed (%s) — "
                "falling back to text-analysis mode", _exc,
            )
    # ── Fallback: text-analysis only ─────────────────────────────────────────
    try:
        rows = store._conn.execute(
            "SELECT id, text, metadata_json FROM memories "
            "WHERE metadata_json LIKE '%backlog%' "
            "ORDER BY created_at ASC"
        ).fetchall()
    except Exception:
        rows = []

    items = []
    for row in rows:
        meta = _j.loads(row[2] or "{}")
        if meta.get("tag") != "backlog" or meta.get("done"):
            continue
        items.append({
            "id":       row[0],
            "text":     row[1],
            "priority": meta.get("priority", "P3"),
            "title":    meta.get("title") or row[1].split("\n")[0][:80],
        })

    _rank = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    items.sort(key=lambda x: _rank.get(x["priority"], 9))
    items = items[:max_items]
    if not items:
        return {"processed": 0, "skipped": False, "items": []}

    # Build a simple completion caller using whatever backend is available.
    # Priority: Anthropic → GitHub Models → OpenAI-compat URL → Ollama (local, no key).
    _ant_key      = _os.environ.get("ANTHROPIC_API_KEY", "")
    _gh_token     = _os.environ.get("GITHUB_TOKEN", "")
    _oai_key      = _os.environ.get("TOTAL_RECALL_LLM_API_KEY", "")
    _oai_url      = _os.environ.get("TOTAL_RECALL_LLM_BASE_URL", "")
    _ollama_model = _os.environ.get("TOTAL_RECALL_OLLAMA_MODEL", "")
    _ollama_base  = _os.environ.get(
        "TOTAL_RECALL_OLLAMA_URL", "http://localhost:11434"
    ).rstrip("/")

    def _complete(sys_prompt: str, user_content: str) -> str:
        if _ant_key:
            import anthropic as _ant
            r = _ant.Anthropic(api_key=_ant_key).messages.create(
                model=model, max_tokens=800, system=sys_prompt,
                messages=[{"role": "user", "content": user_content}],
            )
            return r.content[0].text if r.content else ""
        if _gh_token or _oai_key:
            # OpenAI-compatible (GitHub Models or custom endpoint)
            import openai as _oai
            _base = "https://models.inference.ai.azure.com" if _gh_token else _oai_url
            _key  = _gh_token or _oai_key
            r = _oai.OpenAI(api_key=_key, base_url=_base).chat.completions.create(
                model=model, max_tokens=800,
                messages=[{"role": "system", "content": sys_prompt},
                          {"role": "user",   "content": user_content}],
            )
            return r.choices[0].message.content or ""
        if _ollama_model:
            # Local Ollama — no API key required.
            # Ollama's OpenAI-compat endpoint supports system messages natively.
            import json as _jj
            import urllib.request as _ureq
            _mdl = model if model and model != "claude-sonnet-4-5" else _ollama_model
            _payload = _jj.dumps({
                "model": _mdl,
                "messages": [{"role": "system", "content": sys_prompt},
                             {"role": "user",   "content": user_content}],
                "stream": False,
            }).encode()
            _req = _ureq.Request(
                f"{_ollama_base}/v1/chat/completions",
                data=_payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _ureq.urlopen(_req, timeout=120) as _resp:
                _data = _jj.loads(_resp.read())
                return _data["choices"][0]["message"]["content"] or ""
        raise RuntimeError("No LLM backend available")

    system = (
        "You are an autonomous research agent working through a prioritized backlog.\n"
        "For each item produce:\n"
        "  SUMMARY -- one sentence\n"
        "  STEPS -- numbered action plan\n"
        "  BLOCKERS -- anything that must be resolved first (or 'none')\n"
        "  ESTIMATE -- tiny / small / medium / large"
    )
    processed, names = 0, []
    for item in items:
        try:
            response_text = _complete(system, f"Priority: {item['priority']}\n\n{item['text']}")
        except Exception:
            continue
        try:
            store.store(
                f"[Dream Backlog -- Analysis]\nItem: {item['title']}\n\n{response_text}",
                metadata={"__tag__": "__backlog_run__", "__backlog_item_id__": item["id"],
                          "__backlog_title__": item["title"], "__ran_at__": _t.time()},
                tier="episodic",
            )
        except Exception:
            pass
        processed += 1
        names.append(item["title"])
    return {"processed": processed, "skipped": False, "items": names}

def _cmd_dream(
    db_path:          str,
    idle_minutes:     float = 20.0,
    mode:             str   = "rem",
    once:             bool  = False,
    ollama_model:     str | None = None,
    openai_model:     str | None = None,
    repo:             str  = ".",
    duration_hours:   float = 8.0,
    interval_minutes: float = 5.0,
    max_parallel:     int   = 3,
    backlog:          bool | None = None,
    max_backlog:      int   = 5,
    backlog_model:    str   = "claude-sonnet-4-5",
    force:            bool  = False,
) -> None:
    """Start DreamScheduler or run a single dream/sleep cycle."""
    import os as _os
    import time as _time
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    # ── Resolve backlog flag: True/False/auto (None = auto-detect from env) ──
    # Ollama (TOTAL_RECALL_OLLAMA_MODEL) counts as an LLM backend — no API key needed.
    _run_backlog = (
        bool(
            _os.environ.get("ANTHROPIC_API_KEY", "")
            or _os.environ.get("GITHUB_TOKEN", "")
            or _os.environ.get("TOTAL_RECALL_LLM_API_KEY", "")
            or _os.environ.get("TOTAL_RECALL_OLLAMA_MODEL", "")
        )
        if backlog is None
        else backlog
    )

    # ── Build llm_fn ─────────────────────────────────────────────────────
    llm_fn = None
    llm_label = "none (sleep/backlog only)"

    if ollama_model:
        try:
            import requests as _req  # type: ignore
        except ImportError:
            print(f"  {Y}requests is required for Ollama.  pip install requests{R}\n")
            return
        llm_label = f"ollama:{ollama_model}"

        _ollama_base = _os.environ.get(
            "TOTAL_RECALL_OLLAMA_URL", "http://localhost:11434"
        ).rstrip("/")

        def llm_fn(prompt: str) -> str:  # type: ignore[misc]
            r = _req.post(
                f"{_ollama_base}/api/generate",
                json={"model": ollama_model, "prompt": prompt, "stream": False},
                timeout=180,
            )
            r.raise_for_status()
            return r.json().get("response", "")

    elif openai_model:
        try:
            import openai as _oa  # type: ignore
        except ImportError:
            print(f"  {Y}openai package is required.  pip install openai{R}\n")
            return
        llm_label = f"openai:{openai_model}"

        def llm_fn(prompt: str) -> str:  # type: ignore[misc]
            client = _oa.OpenAI()
            resp = client.chat.completions.create(
                model=openai_model,
                messages=[{"role": "user", "content": prompt}],
            )
            return resp.choices[0].message.content or ""

    # ── Resolve repo root ─────────────────────────────────────────────────
    repo_root = _os.path.abspath(repo)

    # ── Print banner ──────────────────────────────────────────────────────
    db_rel = db_path.replace(_os.path.expanduser("~"), "~")
    _backlog_label = (
        f"claude:{backlog_model}" if _run_backlog
        else "off (no LLM key)" if backlog is None
        else "disabled"
    )
    print(f"\n  {C}{B}◉  DREAM ENGINE{R}")
    print(f"  {D}db={db_rel}  mode={mode}  llm={llm_label}  backlog={_backlog_label}{R}")

    from .sandbox import DreamSandbox, DreamScheduler
    from .store import MemoryStore

    store = MemoryStore(db_path)

    # ── Single-shot mode ──────────────────────────────────────────────────
    if once:
        print(f"  {Y}→  Running single {mode} cycle …{R}")
        if mode == "sleep":
            result = store.sleep()
            promoted  = result.get("promoted", 0)
            compacted = result.get("compacted", 0)
            print(f"  {G}✓  Sleep cycle complete.  promoted={promoted}  compacted={compacted}{R}")
            if _run_backlog:
                print(f"  {Y}→  Backlog agent (Claude) …{R}", flush=True)
                bl = _dream_run_backlog_claude(store, db_path, max_backlog, backlog_model, force=force)
                if bl.get("skipped"):
                    print(f"  {D}    Skipped — no LLM key (set ANTHROPIC_API_KEY or GITHUB_TOKEN){R}")
                else:
                    print(f"  {G}✓  Backlog: processed={bl['processed']}  items={bl['items']}{R}")
            print()
        else:
            if _run_backlog:
                print(f"  {Y}→  Backlog agent (Claude) …{R}", flush=True)
                bl = _dream_run_backlog_claude(store, db_path, max_backlog, backlog_model, force=force)
                if bl.get("skipped"):
                    print(f"  {D}    Skipped — no LLM key (set ANTHROPIC_API_KEY or GITHUB_TOKEN){R}")
                    print(f"  {Y}→  Falling back to text-patch rem …{R}", flush=True)
                    try:
                        sandbox = DreamSandbox(repo_root, store, llm_fn=llm_fn)
                        report  = sandbox.run([])
                        print(f"  {G}✓  Done.  tasks_done={report.tasks_done}/{report.tasks_planned}  "
                              f"tests_passed={report.tests_passed}{R}\n")
                    except Exception as exc:
                        print(f"  {Y}Dream cycle ended: {exc}{R}\n")
                else:
                    print(f"  {G}✓  Backlog: processed={bl['processed']}  items={bl['items']}{R}\n")
            else:
                try:
                    sandbox = DreamSandbox(repo_root, store, llm_fn=llm_fn)
                    report  = sandbox.run([])
                    print(f"  {G}✓  Done.  tasks_done={report.tasks_done}/{report.tasks_planned}  "
                          f"tests_passed={report.tests_passed}{R}\n")
                except Exception as exc:
                    print(f"  {Y}Dream cycle ended: {exc}{R}\n")
        return

    # ── Daemon mode ────────────────────────────────────────────────────────
    print(f"  {D}idle threshold → {idle_minutes:.0f} min   Ctrl-C to stop{R}\n", flush=True)

    # Derive status-file path from the db path so the server can find it
    import json as _json
    _status_path = db_path.replace(".db", "_dream_status.json") \
        if db_path.endswith(".db") else db_path + "_dream_status.json"

    def _write_status(state: str, cycles_done: int = 0,
                      last_result: dict | None = None, next_in: float = 0.0,
                      cycle_history: list | None = None,
                      current_task: str = "",
                      tasks_analyzed: int = 0,
                      prompts_processed: int = 0,
                      **extra) -> None:
        try:
            payload = {
                "running":            True,
                "pid":               _os.getpid(),
                "state":             state,
                "mode":              mode,
                "idle_minutes":      idle_minutes,
                "cycles_done":       cycles_done,
                "last_result":       last_result or {},
                "cycle_history":     cycle_history or [],
                "next_cycle_in":     max(0.0, next_in),
                "current_task":      current_task,
                "tasks_analyzed":    tasks_analyzed,
                "prompts_processed": prompts_processed,
                "ts":                _time.time(),
            }
            payload.update(extra)
            with open(_status_path, "w") as _sf:
                _json.dump(payload, _sf)
        except Exception:
            pass

    def _stop_status() -> None:
        try:
            with open(_status_path, "w") as _sf:
                _json.dump({"running": False, "state": "stopped",
                            "ts": _time.time()}, _sf)
        except Exception:
            pass

    def _sleep_daemon_loop() -> None:
        """Inner loop shared by sleep-mode and fallback-sleep paths."""
        _last_active       = _time.monotonic()
        _cycles_done       = 0
        _last_result:      dict | None = None
        _cycle_history:    list = []
        _total_analyzed    = 0
        _total_prompts     = 0
        try:
            while True:
                idle_elapsed = _time.monotonic() - _last_active
                idle_total   = idle_minutes * 60.0
                next_in      = max(0.0, idle_total - idle_elapsed)
                _write_status("idle", _cycles_done, _last_result, next_in,
                              _cycle_history, tasks_analyzed=_total_analyzed,
                              prompts_processed=_total_prompts)
                _time.sleep(30)
                if _time.monotonic() - _last_active >= idle_total:
                    # ── Phase 1: memory consolidation ─────────────────────────
                    _write_status("sleeping", _cycles_done, _last_result, 0.0,
                                  _cycle_history, tasks_analyzed=_total_analyzed,
                                  prompts_processed=_total_prompts)
                    print(f"  {Y}→  sleep cycle …{R}", flush=True)
                    result    = store.sleep()
                    promoted  = result.get("promoted", 0)
                    compacted = result.get("compacted", 0)

                    # ── Phase 2: heuristic task enrichment ────────────────────
                    print(f"  {Y}→  processing task backlog …{R}", flush=True)
                    task_res = _dream_process_tasks(store, max_per_cycle=5)
                    _total_analyzed += task_res.get("analyzed", 0)
                    analyzed  = task_res.get("analyzed", 0)
                    enriched  = task_res.get("enriched", 0)

                    # ── Phase 2b: Claude backlog agent (when API key available) ─
                    bl_processed = 0
                    if _run_backlog:
                        print(f"  {Y}→  backlog agent (Claude) …{R}", flush=True)
                        bl = _dream_run_backlog_claude(
                            store, db_path, max_backlog, backlog_model
                        )
                        bl_processed = bl.get("processed", 0)
                        _total_analyzed += bl_processed
                        analyzed += bl_processed
                        if bl_processed:
                            print(
                                f"  {G}    backlog: {bl_processed} items analysed by Claude{R}",
                                flush=True,
                            )

                    # ── Phase 3: prompt synthesis ─────────────────────────────
                    prompt_res = _dream_process_prompts(store)
                    _total_prompts += prompt_res.get("processed", 0)

                    _cycles_done += 1
                    _last_result  = {
                        "promoted":     promoted,
                        "compacted":    compacted,
                        "analyzed":     analyzed,
                        "enriched":     enriched,
                        "bl_processed": bl_processed,
                        "at":           _time.time(),
                    }
                    _cycle_history.append(_last_result)
                    if len(_cycle_history) > 20:
                        _cycle_history.pop(0)

                    print(
                        f"  {G}✓  done. "
                        f"promoted={promoted}  compacted={compacted}  "
                        f"analyzed={analyzed}  enriched={enriched}  "
                        f"backlog={bl_processed}{R}",
                        flush=True,
                    )
                    _last_active = _time.monotonic()
        except KeyboardInterrupt:
            pass
        finally:
            _stop_status()
        print(f"\n  {D}Dream scheduler stopped.{R}\n")

    # Sleep mode: pure consolidation loop
    if mode == "sleep":
        _sleep_daemon_loop()
        return

    # ── Deep mode: continuous timed enrichment ────────────────────────────
    def _deep_dream_loop() -> None:
        """
        Continuous enrichment loop for a fixed duration.

        Runs sub-cycles every ``interval_minutes`` minutes using a thread pool
        for parallel task analysis.  LLM enrichment fires when llm_fn is set.
        """
        import concurrent.futures as _cf

        M    = _C()   # magenta
        deadline_ts  = _time.time() + duration_hours * 3600
        deadline_mon = _time.monotonic() + duration_hours * 3600
        cycle_num    = 0
        _cycle_history: list = []
        _last_result:   dict | None = None
        _total_analyzed  = 0
        _total_promoted  = 0
        _total_compacted = 0
        _total_prompts   = 0
        # Tracks when the next sub-cycle fires (updated before each idle wait)
        _next_sub_cycle_at = [_time.monotonic()]

        def _ws(state: str, current_task: str = "") -> None:
            _write_status(
                state, cycle_num, _last_result,
                max(0.0, _next_sub_cycle_at[0] - _time.monotonic()),  # sub-cycle countdown
                _cycle_history,
                current_task=current_task,
                tasks_analyzed=_total_analyzed,
                prompts_processed=_total_prompts,
                deep_mode=True,
                duration_hours=duration_hours,
                interval_minutes=interval_minutes,
                max_parallel=max_parallel,
                deadline_ts=deadline_ts,
                deadline_remaining=max(0.0, deadline_mon - _time.monotonic()),
            )

        def _analyze_one(task: dict) -> dict:
            """Thread-safe deep analysis: deduped implementation brief + score-based priority."""
            import json as _json_ta
            import re as _re_ta
            import sqlite3 as _sqlite3_ta

            from .store import MemoryStore as _MS
            try:
                with _MS(db_path) as _st:
                    query    = f"{task['title']} {task.get('description', '')}".strip()[:400]
                    results  = _st.search(query, k=20, hybrid=True)
                    relevant = [r for r in results if r.get("score", 0) > 0.20]
                    if not relevant:
                        return {"analyzed": 0, "enriched": 0, "priority_raised": 0}
                    avg_score = sum(r["score"] for r in relevant) / len(relevant)

                    # --- Collect file refs from search result metadata
                    file_refs: list = []
                    for r in relevant:
                        meta = r.get("metadata") or {}
                        if isinstance(meta, dict):
                            f = meta.get("__file__") or meta.get("source", "")
                            if f:
                                bn = _os.path.basename(str(f))
                                if bn and bn not in file_refs:
                                    file_refs.append(bn)

                    # --- Direct DB query: find __codebase_scan__ entries matching task keywords
                    #     Bypasses embedding search — ensures file refs always surface.
                    code_evidence_lines: list = []
                    try:
                        kws = [w.lower() for w in _re_ta.split(r'\W+', task['title'])
                               if len(w) > 4]
                        if kws:
                            _cconn = _sqlite3_ta.connect(db_path, timeout=5)
                            _crows = _cconn.execute(
                                "SELECT text, metadata_json FROM memories "
                                "WHERE json_extract(metadata_json,'$.\"__tag__\"')='__codebase_scan__' "
                                "ORDER BY created_at DESC LIMIT 300"
                            ).fetchall()
                            _cconn.close()
                            for (_ct, _cmj) in _crows:
                                if any(kw in _ct.lower() for kw in kws):
                                    _cmeta = _json_ta.loads(_cmj or "{}")
                                    _cf    = _cmeta.get("__file__", "")
                                    _bn    = _os.path.basename(_cf) if _cf else ""
                                    if _bn and _bn not in file_refs:
                                        file_refs.append(_bn)
                                    code_evidence_lines.append(_ct[:140].replace('\n', ' ↵ '))
                                    if len(code_evidence_lines) >= 4:
                                        break
                    except Exception:
                        pass

                    # --- Find related task titles from __dream_analysis__ hits for other tasks
                    tid = task["id"]
                    related_task_titles: list = []
                    for r in relevant[:15]:
                        meta = r.get("metadata") or {}
                        if isinstance(meta, dict) and meta.get("__tag__") == "__dream_analysis__":
                            _otid   = meta.get("__task_id__", "")
                            _otitle = meta.get("__task_title__", "")
                            if _otid and _otid != tid and _otitle:
                                if _otitle not in related_task_titles:
                                    related_task_titles.append(_otitle[:70])
                                if len(related_task_titles) >= 3:
                                    break

                    # --- Dedup: only store brief when score has meaningfully changed
                    #     or enough cycles have passed since last storage.
                    prev = _brief_store.get(tid)
                    score_delta = abs(avg_score - prev[0]) if prev else 1.0
                    cycle_gap   = (cycle_num - prev[1]) if prev else cycle_num
                    if not prev or score_delta > _BRIEF_SCORE_DELTA or cycle_gap >= _BRIEF_INTERVAL:
                        # Prefer non-circular evidence: avoid citing past briefs of this same task
                        non_circ = [r for r in relevant[:12]
                                    if (r.get("metadata") or {}).get("__tag__")
                                    not in ("__dream_analysis__", "__rotation_summary__",
                                            "__dream_journal__")]
                        evidence_src = non_circ[:6] if non_circ else relevant[:6]
                        evidence = "".join(
                            f"[{r['tier']}] score={r['score']:.2f}: "
                            f"{r['text'][:200].replace(chr(10), ' ')}\n"
                            for r in evidence_src
                        )
                        related_section = (
                            "\n[Related Tasks]\n"
                            + "".join(f"  ↳ {t}\n" for t in related_task_titles)
                        ) if related_task_titles else ""
                        code_section = (
                            "\n[Code References]\n"
                            + "".join(f"  • {ln}\n" for ln in code_evidence_lines)
                        ) if code_evidence_lines else ""
                        brief = (
                            f"[Implementation Brief] {task['title']}\n"
                            f"Cycle: {cycle_num}  Relevance: {avg_score:.3f}"
                            f"  Related: {len(relevant)}"
                            f"  Files: {', '.join(file_refs[:5]) or 'none'}\n"
                            f"{related_section}{code_section}\n"
                            f"{evidence}"
                        )
                        _st.store(brief, metadata={
                            "__tag__":         "__dream_analysis__",
                            "__task_id__":     tid,
                            "__task_title__":  task["title"],
                            "__score__":       round(avg_score, 3),
                            "__ctx_count__":   len(relevant),
                            "__files__":       file_refs[:5],
                            "__analyzed_at__": _time.time(),
                        }, tier="episodic")
                        _brief_store[tid] = (avg_score, cycle_num)
                    # --- Score-based absolute priority: higher relevance = lower number (more urgent)
                    #     target = max(1, 10 - int(score * 12)), only move priority DOWN
                    priority_raised = 0
                    target_priority = max(1, 10 - int(avg_score * 12))
                    if target_priority < task.get("priority", 10):
                        try:
                            _st.update_task(tid, priority=target_priority)
                            priority_raised = 1
                            # Update rotation convergence tracker
                            if _rotation_priority_raised:
                                _rotation_priority_raised[-1] += 1
                        except Exception:
                            pass
                    # --- Enrich tasks that still lack a description
                    enriched = 0
                    if not task.get("description") and avg_score > 0.30:
                        try:
                            _st.update_task(tid, description=(
                                "[Dream-generated context]\n"
                                + "\n".join(
                                    f"• {r['text'][:180].replace(chr(10),' ')}"
                                    for r in relevant[:4]
                                )
                            ))
                            enriched = 1
                        except Exception:
                            pass
                    return {"analyzed": 1, "enriched": enriched, "priority_raised": priority_raised}
            except Exception:
                return {"analyzed": 0, "enriched": 0, "priority_raised": 0}

        def _llm_enrich_one(task: dict) -> None:
            """LLM call to generate implementation outline (parallel-safe)."""
            if not llm_fn:
                return
            from .store import MemoryStore as _MS
            try:
                with _MS(db_path) as _st:
                    results  = _st.search(task["title"], k=5, hybrid=True)
                    context  = "\n".join(r["text"][:300] for r in results[:3])
                    prompt   = (
                        f"Task: {task['title']}\n\n"
                        f"Related memory context:\n{context}\n\n"
                        "Provide a concise implementation outline (3-5 bullet points):"
                    )
                    response = llm_fn(prompt)
                    _st.store(
                        f"[AI Enrichment] {task['title']}\n\n{response}",
                        metadata={
                            "__tag__":         "__ai_enrichment__",
                            "__task_id__":     task["id"],
                            "__task_title__":  task["title"],
                            "__enriched_at__": _time.time(),
                        },
                        tier="semantic",
                    )
            except Exception:
                pass

        print(
            f"\n  {M}{B}◉  DEEP DREAM  {duration_hours:.0f}h  "
            f"sub-cycle every {interval_minutes:.0f}m  "
            f"workers={max_parallel}  llm={llm_label}{R}\n",
            flush=True,
        )

        # Round-robin task rotation using a deque
        import collections as _col
        _task_deque: _col.deque = _col.deque()
        _priority_raised_total = 0
        _rotation_count           = [0]
        _rotation_priority_raised: list = []  # per-rotation priority↑ count (convergence tracking)
        # Dedup: track last (avg_score, cycle_num) per task brief stored
        _brief_store: dict = {}   # task_id → (avg_score, cycle_num)
        _BRIEF_INTERVAL    = 30   # re-store brief after 30 cycles of silence
        _BRIEF_SCORE_DELTA = 0.04 # or if relevance shifted by this much

        # Pre-load _brief_store from previous sessions so cycle-1 of a new dream
        # doesn't redundantly re-write already-stable briefs.
        try:
            import json as _json_bs
            import sqlite3 as _sqlite3_bs
            _bconn = _sqlite3_bs.connect(db_path)
            _brows = _bconn.execute(
                "SELECT metadata_json FROM memories WHERE tier='episodic' "
                "AND json_extract(metadata_json,'$.\"__tag__\"')='__dream_analysis__'"
            ).fetchall()
            for (_bj,) in _brows:
                try:
                    _bm  = _json_bs.loads(_bj or "{}")
                    _btid   = _bm.get("__task_id__")
                    _bsc    = _bm.get("__score__", 0.0)
                    _bfiles = _bm.get("__files__", [])
                    # Stale brief (no file refs): force refresh on cycle 1 by
                    # setting prev_cycle = -_BRIEF_INTERVAL so cycle_gap fires immediately.
                    _prev_c = -_BRIEF_INTERVAL if not _bfiles else 0
                    if _btid:
                        _brief_store[_btid] = (float(_bsc), _prev_c)
                except Exception:
                    pass
            _bconn.close()
            if _brief_store:
                print(
                    f"  {M}⟳  warm-start: {len(_brief_store)} prior briefs loaded into cache{R}",
                    flush=True,
                )
        except Exception:
            pass

        def _refill_deque() -> None:
            """Reload from DB sorted by priority ASC; emit rotation marker."""
            tasks = store.list_tasks(status="todo", limit=200)
            tasks.sort(key=lambda t: t.get("priority", 10))
            _task_deque.clear()
            _task_deque.extend(tasks)
            _rotation_count[0] += 1
            rot = _rotation_count[0]
            top_title = tasks[0]["title"][:45] if tasks else "none"
            print(
                f"  {M}↺  rotation #{rot}  ({len(tasks)} tasks queued, "
                f"top-priority: {top_title!r}){R}",
                flush=True,
            )
            # Convergence notice: if the previous rotation raised zero priorities
            # across all tasks, the priority system has fully converged.
            if rot > 2 and _rotation_priority_raised and sum(_rotation_priority_raised[-3:]) == 0:
                print(
                    f"  {M}◈  priority system converged  "
                    f"(0 raises in last 3 rotations){R}",
                    flush=True,
                )
            _rotation_priority_raised.append(0)  # will be incremented by _analyze_one
            # Write a rotation-summary insight after the first pass
            if rot > 1 and _brief_store:
                scored = [
                    (tid, v[0]) for tid, v in _brief_store.items()
                    if (cycle_num - v[1]) < _BRIEF_INTERVAL * 3
                ]
                scored.sort(key=lambda x: x[0])
                top_scored = sorted(scored, key=lambda x: -x[1])[:5]
                # Map IDs to titles
                id_to_title = {t["id"]: t["title"] for t in tasks}
                lines = [
                    f"  {id_to_title.get(tid, tid[:8])} → score={sc:.3f}"
                    for tid, sc in top_scored
                ]
                try:
                    store.store(
                        f"[Rotation #{rot} Summary] Cycle #{cycle_num}\n"
                        f"Tasks queued: {len(tasks)}  Total analyzed: {_total_analyzed}\n"
                        f"Top-relevance tasks:\n" + "\n".join(lines),
                        metadata={
                            "__tag__":      "__rotation_summary__",
                            "__rotation__": rot,
                            "__cycle__":    cycle_num,
                            "__ts__":       _time.time(),
                        },
                        tier="episodic",
                    )
                except Exception:
                    pass

        def _get_batch() -> list:
            """Pop next batch; refill only when deque is fully drained."""
            if not _task_deque:
                _refill_deque()
            if not _task_deque:
                return []
            # Batch = 2× workers so the pool stays saturated
            n = min(max_parallel * 2, len(_task_deque))
            batch = []
            for _ in range(n):
                if _task_deque:
                    batch.append(_task_deque.popleft())
            return batch

        _refill_deque()

        # Fingerprint set prevents re-storing identical scan results across cycles
        _scan_seen: set = set()  # (fpath, marker_or_fn, line_or_0)

        # Pre-load scan fingerprints from previous sessions so cycle-1 scan is
        # clean (semantic tier already has these; no need to re-embed them).
        try:
            import json as _json_sc
            import sqlite3 as _sqlite3_sc
            _sconn = _sqlite3_sc.connect(db_path)
            _srows = _sconn.execute(
                "SELECT metadata_json FROM memories WHERE tier='semantic' "
                "AND json_extract(metadata_json,'$.\"__tag__\"')='__codebase_scan__'"
            ).fetchall()
            for (_sj,) in _srows:
                try:
                    _sm = _json_sc.loads(_sj or "{}")
                    _sf = _sm.get("__file__", "")
                    _sl = _sm.get("__line__", 0)
                    _smk = _sm.get("__marker__", _sm.get("__fn__", _sm.get("__function__", "")))
                    if _sf:
                        _scan_seen.add((_sf, _smk, _sl))
                except Exception:
                    pass
            _sconn.close()
            if _scan_seen:
                print(
                    f"  {M}⟳  warm-start: {len(_scan_seen)} scan fingerprints loaded{R}",
                    flush=True,
                )
        except Exception:
            pass

        def _scan_codebase() -> int:
            """Walk repo, store TODO/large-function patterns (deduped per session)."""
            import ast as _ast
            found = 0
            new_tasks_suggested: list = []
            try:
                for root_dir, dirs, files in _os.walk(repo):
                    dirs[:] = [d for d in dirs if d not in (
                        "__pycache__", ".git", "node_modules", ".venv",
                        ".mypy_cache", "dist", "build",
                    )]
                    for fname in files:
                        if not fname.endswith(".py"):
                            continue
                        fpath = _os.path.join(root_dir, fname)
                        try:
                            src = open(fpath, encoding="utf-8", errors="ignore").read()
                        except Exception:
                            continue
                        lines = src.splitlines()
                        # Inline markers
                        for i, line in enumerate(lines, 1):
                            stripped = line.strip()
                            for marker in ("TODO", "FIXME", "HACK", "OPTIMIZE", "BUG"):
                                if f"# {marker}" in stripped or f"#{marker}" in stripped.upper():
                                    key = (fpath, marker, i)
                                    if key not in _scan_seen:
                                        _scan_seen.add(key)
                                        # Include surrounding lines for richer semantic content
                                        ctx_lines = lines[max(0, i-3):min(len(lines), i+3)]
                                        ctx = '\n'.join(ctx_lines).strip()[:300]
                                        store.store(
                                            f"[Code Marker] {fname}:{i}  {marker}\n{ctx}",
                                            metadata={
                                                "__tag__": "__codebase_scan__",
                                                "__file__": fpath, "__line__": i,
                                                "__marker__": marker,
                                                "__scanned_at__": _time.time(),
                                            },
                                            tier="semantic",
                                        )
                                        found += 1
                                        if marker in ("TODO", "FIXME"):
                                            new_tasks_suggested.append(
                                                f"{fname}:{i} — {stripped[:80]}"
                                            )
                                    break
                        # Large functions
                        try:
                            tree = _ast.parse(src)
                            for node in _ast.walk(tree):
                                if isinstance(node, (_ast.FunctionDef, _ast.AsyncFunctionDef)):
                                    end = getattr(node, "end_lineno", node.lineno)
                                    size = end - node.lineno
                                    if size > 60:
                                        key = (fpath, node.name, 0)
                                        if key not in _scan_seen:
                                            _scan_seen.add(key)
                                            # Include signature + docstring for semantic searchability
                                            func_preview = '\n'.join(
                                                lines[node.lineno-1:min(node.lineno+8, end)]
                                            ).strip()[:400]
                                            store.store(
                                                f"[Large Function] {fname}:{node.name}()\n"
                                                f"Lines {node.lineno}–{end}  ({size} lines)\n"
                                                f"{func_preview}",
                                                metadata={
                                                    "__tag__": "__codebase_scan__",
                                                    "__file__": fpath,
                                                    "__fn__": node.name,
                                                    "__size__": size,
                                                    "__scanned_at__": _time.time(),
                                                },
                                                tier="semantic",
                                            )
                                            found += 1
                        except Exception:
                            pass
            except Exception:
                pass
            # Auto-add tasks for first-seen TODO/FIXME markers (up to 5 per scan)
            for hint in new_tasks_suggested[:5]:
                try:
                    store.add_task(
                        f"[Scan] Address inline marker: {hint[:80]}",
                        description=f"Automatically detected by codebase scan (cycle #{cycle_num})",
                        priority=8,
                    )
                except Exception:
                    pass
            return found

        def _write_journal(promoted: int, analyzed: int,
                           scanned: int, prompts_proc: int,
                           priority_raised: int = 0) -> None:
            """Write a dream journal entry summarizing this cycle."""
            import datetime as _dt
            stamp = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
            remaining_h = max(0.0, deadline_mon - _time.monotonic()) / 3600
            # Grab the current top-priority tasks for the journal
            try:
                top_tasks = store.list_tasks(status="todo", limit=5)
                top_tasks.sort(key=lambda t: t.get("priority", 10))
                top_str = "\n".join(
                    f"  [{t.get('priority',10)}] {t['title'][:70]}"
                    for t in top_tasks[:3]
                )
            except Exception:
                top_str = "  (unavailable)"
            store.store(
                f"[Dream Journal] Cycle #{cycle_num}  {stamp}\n\n"
                f"Memory consolidation: {promoted} promoted\n"
                f"Task enrichment:      {analyzed} tasks analyzed"
                f"  (priority↑ {priority_raised})\n"
                f"Codebase scan:        {scanned} patterns found\n"
                f"Prompt synthesis:     {prompts_proc} prompts processed\n"
                f"Remaining:            {remaining_h:.2f}h of {duration_hours}h\n"
                f"Config: {interval_minutes}m intervals · {max_parallel} workers\n\n"
                f"Top-priority tasks:\n{top_str}",
                metadata={
                    "__tag__": "__dream_journal__",
                    "__cycle__": cycle_num,
                    "__ts__": _time.time(),
                },
                tier="episodic",
            )

        def _build_task_clusters() -> int:
            """Analyse stored briefs to find tasks sharing files or code context.
            Writes a [Task Clusters] episodic memory every 20 cycles."""
            import json as _json_cl
            import sqlite3 as _sqlite3_cl
            try:
                _conn = _sqlite3_cl.connect(db_path, timeout=5)
                _rows = _conn.execute(
                    "SELECT metadata_json FROM memories "
                    "WHERE json_extract(metadata_json,'$.\"__tag__\"')='__dream_analysis__' "
                    "ORDER BY created_at DESC"
                ).fetchall()
                _conn.close()
                file_to_tasks: dict = {}
                seen_tids: set = set()
                for (_mj,) in _rows:
                    _meta  = _json_cl.loads(_mj or "{}")
                    _ttid  = _meta.get("__task_id__", "")
                    _title = _meta.get("__task_title__", "")[:60]
                    _files = _meta.get("__files__", [])
                    if not _ttid or _ttid in seen_tids:
                        continue
                    seen_tids.add(_ttid)
                    for _f in _files:
                        file_to_tasks.setdefault(_f, [])
                        if _title not in file_to_tasks[_f]:
                            file_to_tasks[_f].append(_title)
                clusters = {f: ts for f, ts in file_to_tasks.items() if len(ts) >= 2}
                if not clusters:
                    return 0
                cluster_text = (
                    f"[Task Clusters] Cycle #{cycle_num}  "
                    f"{len(seen_tids)} tasks  {len(clusters)} shared-file cluster(s)\n\n"
                )
                for _f, _ts in sorted(clusters.items(), key=lambda x: -len(x[1]))[:6]:
                    cluster_text += f"  {_f}:\n"
                    for _t in _ts[:4]:
                        cluster_text += f"    ↳ {_t}\n"
                from .store import MemoryStore as _MS
                with _MS(db_path) as _st:
                    _st.store(
                        cluster_text,
                        metadata={
                            "__tag__":           "__task_cluster__",
                            "__cycle__":         cycle_num,
                            "__cluster_count__": len(clusters),
                            "__ts__":            _time.time(),
                        },
                        tier="episodic",
                    )
                return len(clusters)
            except Exception:
                return 0

        try:
            while _time.monotonic() < deadline_mon:
                cycle_num += 1
                print(f"  {Y}━━  deep #{cycle_num}  ━━{R}", flush=True)

                # Phase 1: memory consolidation
                _ws("deep-sleeping")
                print(f"  {Y}→  memory consolidation…{R}", flush=True)
                sleep_result  = store.sleep()
                promoted      = sleep_result.get("promoted", 0)
                compacted     = sleep_result.get("compacted", 0)
                _total_promoted  += promoted
                _total_compacted += compacted

                # Phase 2: parallel task enrichment (round-robin deque)
                _ws("deep-analyzing")
                batch = _get_batch()
                print(
                    f"  {Y}→  task enrichment (workers={max_parallel}, "
                    f"batch={len(batch)}, queue={len(_task_deque)} remain)…{R}",
                    flush=True,
                )
                analyzed = enriched = priority_raised = 0
                if batch:
                    with _cf.ThreadPoolExecutor(max_workers=max_parallel) as ex:
                        futures = {ex.submit(_analyze_one, t): t for t in batch}
                        for f in _cf.as_completed(futures):
                            task = futures[f]
                            _ws("analyzing", current_task=task["title"])
                            try:
                                r = f.result()
                                analyzed       += r.get("analyzed", 0)
                                enriched       += r.get("enriched", 0)
                                priority_raised += r.get("priority_raised", 0)
                            except Exception:
                                pass
                _total_analyzed += analyzed
                _priority_raised_total += priority_raised

                # Phase 3: LLM enrichment (if configured)
                if llm_fn:
                    print(f"  {Y}→  LLM enrichment (parallel={max_parallel})…{R}", flush=True)
                    llm_tasks = store.list_tasks(status="todo", limit=max_parallel * 2)
                    if llm_tasks:
                        with _cf.ThreadPoolExecutor(max_workers=max_parallel) as ex:
                            list(ex.map(_llm_enrich_one, llm_tasks[:max_parallel * 2]))

                # Phase 4: prompt vault synthesis (every 10 cycles)
                prompt_res = {"processed": 0, "groups": 0}
                if cycle_num % 10 == 0:
                    prompt_res = _dream_process_prompts(store)
                    _total_prompts += prompt_res.get("processed", 0)

                # Phase 5: codebase scan (every 30 cycles = ~30 min; deduped)
                scanned = 0
                if cycle_num % 30 == 1:
                    print(f"  {Y}→  codebase scan…{R}", flush=True)
                    _ws("deep-analyzing", current_task="scanning codebase…")
                    scanned = _scan_codebase()
                    print(f"  {Y}   scanned: {scanned} new patterns{R}", flush=True)

                # Phase 5.5: cross-task cluster analysis (every 20 cycles)
                if cycle_num % 20 == 0:
                    _n_clusters = _build_task_clusters()
                    if _n_clusters:
                        print(f"  {M}◈  task clusters: {_n_clusters} file-linked groups{R}",
                              flush=True)
                    # Phase 5.6: latent intent synthesis (same cadence)
                    if llm_fn:
                        try:
                            from .sandbox import LatentIntentSynthesizer as _LIS
                            _lis_profile = _LIS().synthesize(store, llm_fn, dry_run=False)
                            _phase_line = next(
                                (l for l in _lis_profile.splitlines() if l.startswith("PHASE:")),
                                ""
                            )
                            print(f"  {M}◈  latent intent updated  {_phase_line}{R}", flush=True)
                        except Exception as _lis_exc:
                            import logging as _log
                            _log.getLogger(__name__).debug(
                                "latent intent synthesis failed: %s", _lis_exc
                            )

                # Phase 6: dream journal (every 10 cycles)
                if cycle_num % 10 == 0:
                    _write_journal(promoted, analyzed, scanned,
                                   prompt_res.get("processed", 0), priority_raised)

                _last_result = {
                    "promoted": promoted, "compacted": compacted,
                    "analyzed": analyzed, "enriched": enriched,
                    "priority_raised": priority_raised,
                    "scanned": scanned,
                    "prompts": prompt_res.get("processed", 0),
                    "at": _time.time(), "cycle": cycle_num,
                }
                _cycle_history.append(_last_result)
                if len(_cycle_history) > 120:
                    _cycle_history.pop(0)

                remaining_h = max(0.0, deadline_mon - _time.monotonic()) / 3600
                print(
                    f"  {G}✓  #{cycle_num} done. "
                    f"promoted={promoted}  analyzed={analyzed}"
                    f"  priority↑={priority_raised}"
                    f"  scanned={scanned}"
                    f"  prompts={prompt_res.get('processed', 0)}"
                    f"  remaining={remaining_h:.2f}h{R}",
                    flush=True,
                )

                # Wait for next sub-cycle, writing status every 30s
                next_cycle_at = _time.monotonic() + interval_minutes * 60
                _next_sub_cycle_at[0] = next_cycle_at
                while _time.monotonic() < next_cycle_at and _time.monotonic() < deadline_mon:
                    _ws("deep-idle")
                    _time.sleep(30)

        except KeyboardInterrupt:
            pass
        finally:
            _stop_status()
            # Write final session report
            elapsed_h = duration_hours - max(0.0, deadline_mon - _time.monotonic()) / 3600
            try:
                top_tasks = store.list_tasks(status="todo", limit=10)
                top_tasks.sort(key=lambda t: t.get("priority", 10))
                top_str = "\n".join(
                    f"  [{t.get('priority',10)}] {t['title'][:70]}"
                    for t in top_tasks[:5]
                )
                store.store(
                    f"[Session Final Report] Deep Dream {elapsed_h:.2f}h\n\n"
                    f"Cycles:            {cycle_num}\n"
                    f"Tasks analyzed:    {_total_analyzed}\n"
                    f"Full rotations:    {_rotation_count[0]}\n"
                    f"Memories promoted: {_total_promoted}\n"
                    f"Prompts processed: {_total_prompts}\n"
                    f"Briefs stored:     {len(_brief_store)}\n"
                    f"Scan fingerprints: {len(_scan_seen)}\n\n"
                    f"Top-priority tasks at session end:\n{top_str}",
                    metadata={
                        "__tag__":       "__session_report__",
                        "__cycles__":    cycle_num,
                        "__elapsed_h__": round(elapsed_h, 2),
                        "__ts__":        _time.time(),
                    },
                    tier="episodic",
                )
            except Exception:
                pass
        print(
            f"\n  {G}◉  Deep dream complete. "
            f"cycles={cycle_num}  analyzed={_total_analyzed}  "
            f"promoted={_total_promoted}  rotations={_rotation_count[0]}"
            f"  briefs={len(_brief_store)}{R}\n",
            flush=True,
        )

    if mode == "deep":
        _deep_dream_loop()
        return

    try:
        sandbox = DreamSandbox(repo_root, store, llm_fn=llm_fn)
    except ValueError as exc:
        # repo_root is not a git repo — fall back to sleep-only cycles
        print(f"  {Y}Warning: {exc}  (running sleep-only cycles){R}")
        _sleep_daemon_loop()
        return

    _write_status("idle", 0, None, idle_minutes * 60.0)
    sched = DreamScheduler(sandbox, idle_minutes=idle_minutes, mode=mode)
    sched.start()
    try:
        while sched.is_running:
            _time.sleep(5)
    except KeyboardInterrupt:
        pass
    finally:
        sched.stop(timeout=10)
        _stop_status()
    print(f"\n  {D}Dream scheduler stopped.{R}\n")


def _cmd_log_prompt(text: str, db_path: str, source: str = "cli",
                    session: str = "") -> None:
    """
    (Opt-in) Log a user prompt to episodic memory for curation by the dream cycle.

    The prompt is stored with tag ``__user_prompt__`` in the episodic tier.
    During the next sleep cycle the daemon will cluster similar prompts and
    synthesise pattern memories from them.
    """
    import os as _os
    import time as _time
    R, G, _, D = _R(), _G(), _Y(), _D()
    db_rel = db_path.replace(_os.path.expanduser("~"), "~")

    print(f"\n  {D}◈  LOG PROMPT  db={db_rel}{R}\n")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        mem_id = store.store(
            text,
            metadata={
                "__tag__":     "__user_prompt__",
                "source":      source,
                "session_id":  session,
                "logged_at":   _time.time(),
            },
            tier="episodic",
        )

    print(f"  {G}✓  Logged prompt → {mem_id[:12]}…{R}")
    print(f"  {D}Will be curated during the next dream cycle.{R}\n")


def _cmd_secret(args) -> None:
    """Manage machine-local encrypted secrets."""
    import sys as _sys

    from ._secrets import (
        _secrets_path,
    )
    from ._secrets import (
        delete_secret as _del,
    )
    from ._secrets import (
        get_secret as _get,
    )
    from ._secrets import (
        list_secrets as _list,
    )
    from ._secrets import (
        set_secret as _set,
    )
    R, G, Y, D = _R(), _G(), _Y(), _D()

    subcmd = getattr(args, "secret_cmd", None)

    if subcmd == "set":
        value = args.value
        if value is None:
            # Read from stdin so the token never appears in shell history
            import getpass as _gp
            value = _gp.getpass(f"  Value for {args.name}: ")
        _set(args.name, value)
        path = _secrets_path()
        print(f"\n  {G}✓  {args.name.upper()} stored → {path}{R}")
        print(f"  {D}Injected automatically at next server/dream startup.{R}\n")

    elif subcmd == "get":
        val = _get(args.name)
        if val is None:
            print(f"\n  {Y}⚠  {args.name.upper()} not found in secrets store.{R}\n")
            _sys.exit(1)
        else:
            print(val)

    elif subcmd == "delete":
        removed = _del(args.name)
        if removed:
            print(f"\n  {G}✓  {args.name.upper()} deleted.{R}\n")
        else:
            print(f"\n  {Y}⚠  {args.name.upper()} not found.{R}\n")
            _sys.exit(1)

    elif subcmd == "list":
        data = _list()
        if not data:
            print(f"\n  {D}No secrets stored.  Use:  total-recall secret set NAME value{R}\n")
            return
        path = _secrets_path()
        print(f"\n  {D}Secrets at {path}{R}\n")
        max_len = max(len(k) for k in data)
        for name, val in sorted(data.items()):
            # Names and lengths only: even a few characters of a secret help someone guess it. `secret get NAME` shows one.
            print(f"  {G}{name:<{max_len}}{R}  {D}set, {len(val)} characters{R}")
        print()
    else:
        # No subcommand — show help
        import argparse as _ap
        print("\n  total-recall secret <subcommand>\n")
        print("  Subcommands:")
        print("    set    <NAME> [value]   — store or update a secret")
        print("    get    <NAME>           — print a secret value")
        print("    delete <NAME>           — remove a secret")
        print("    list                    — list stored secret names (masked)\n")
        print(f"  {D}Secrets file: {_secrets_path()}{R}\n")


def _cmd_live_sync(
    path: str,
    db_path: str,
    tier: str = "semantic",
    exts: list | None = None,
    strategy: str = "functions",
    quiet: bool = False,
    no_initial: bool = False,
) -> None:
    """Run the live-sync daemon in the foreground.  Ctrl+C to stop."""
    import os as _os
    R, B, C, G, _, D = _R(), _B(), _C(), _G(), _Y(), _D()
    _tty = sys.stdout.isatty()
    strategy   = _live_sync_strategy(strategy)
    watch_path = Path(path).resolve()
    if not watch_path.exists():
        print(f"\n  ✗  Path not found: {watch_path}\n", file=sys.stderr)
        sys.exit(1)

    if exts is None:
        exts = [".py", ".md", ".toml", ".sql", ".tex"]

    db_rel  = db_path.replace(_os.path.expanduser("~"), "~")
    ext_str = "  ".join(exts)
    sep     = f"  {D}{'─' * 54}{R}"

    print(f"\n  {C}{B}◈  T O T A L   R E C A L L  ·  L I V E   S Y N C{R}")
    print(sep)
    print(f"  {G}▸{R}  {D}DATABASE {R}  {B}{db_rel}{R}")
    print(f"  {G}▸{R}  {D}WATCHING {R}  {B}{watch_path}{R}")
    print(f"  {G}▸{R}  {D}EXTS     {R}  {B}{ext_str}{R}")
    print(f"  {G}▸{R}  {D}TIER     {R}  {B}{tier}{R}")
    print(f"  {G}▸{R}  {D}STRATEGY {R}  {B}{strategy}{R}")
    print(sep)
    print()

    cmd = [
        sys.executable, "-m", "total_recall.live_sync",
        str(watch_path),
        "--db",       db_path,
        "--tier",     tier,
        "--strategy", strategy,
        "--exts",     *exts,
    ]
    if quiet:
        cmd.append("--quiet")
    if no_initial:
        cmd.append("--no-initial")

    proc = subprocess.Popen(cmd)
    print(f"  {G}✓{R}  Live-sync running  {D}(PID {proc.pid})  Ctrl+C to stop{R}\n")

    def _cleanup(signum=None, frame=None):
        proc.terminate()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _cleanup)
    try:
        proc.wait()
    except KeyboardInterrupt:
        pass
    finally:
        _cleanup()


def _cmd_store(
    text: str,
    db_path: str,
    tier: str = "episodic",
    tag: str | None = None,
) -> None:
    """Store a single memory from the command line."""
    import os as _os
    import time as _time
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    from .store import MemoryStore
    metadata: dict = {"source": "cli", "stored_at": _time.time()}
    if tag:
        metadata["tag"] = tag

    with MemoryStore(db_path) as store:
        mem_id = store.store(text, metadata=metadata, tier=tier)

    preview = text[:100] + ("…" if len(text) > 100 else "")
    tag_str = f"  tag={B}{tag}{R}" if tag else ""
    tier_c = {"working": C, "episodic": Y, "semantic": G}.get(tier, D)
    print(f"\n  {G}✓  Stored{R}  {tier_c}[{tier}]{R}{tag_str}")
    print(f"  {D}  \"{preview}\"{R}")
    print(f"  {D}  id: {mem_id}  ·  recall: total-recall recall {mem_id[:8]}{R}\n")



def _cmd_list_models(base_url: str = "") -> None:
    """List models available at the GitHub Models (or custom) endpoint, plus local Ollama."""
    import os as _os
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    gh_token = _os.environ.get("GITHUB_TOKEN", "")
    oai_key  = _os.environ.get("TOTAL_RECALL_LLM_API_KEY", "")
    ant_key  = _os.environ.get("ANTHROPIC_API_KEY", "")
    ollama_model_env = _os.environ.get("TOTAL_RECALL_OLLAMA_MODEL", "")
    ollama_base = _os.environ.get(
        "TOTAL_RECALL_OLLAMA_URL", "http://localhost:11434"
    ).rstrip("/")

    # ── Section 1: Ollama (local — always check, no credentials needed) ────
    _ollama_ok = False
    try:
        import json as _jj
        import urllib.request as _ureq
        with _ureq.urlopen(f"{ollama_base}/api/tags", timeout=1.5) as _r:
            _models = _jj.loads(_r.read()).get("models", [])
        print(f"\n  {C}{B}◈  OLLAMA  (local){R}  {D}{ollama_base}{R}\n")
        if _models:
            for m in _models:
                _name   = m.get("name", "")
                _size   = m.get("size", 0)
                _size_s = f"{_size / 1e9:.1f}GB" if _size else ""
                _active = f"  {G}← active (TOTAL_RECALL_OLLAMA_MODEL){R}" if _name.split(":")[0] == ollama_model_env.split(":")[0] else ""
                print(f"  {B}{_name:<35}{R}  {D}{_size_s}{R}{_active}")
        else:
            print(f"  {D}No models pulled yet.  Run: ollama pull llama3:8b{R}")
        if not ollama_model_env:
            print(f"\n  {Y}Tip:{R} {D}set TOTAL_RECALL_OLLAMA_MODEL=<name> to use Ollama everywhere{R}")
            print(f"  {D}  export TOTAL_RECALL_OLLAMA_MODEL=llama3:8b{R}")
        else:
            print(f"\n  {G}✓  TOTAL_RECALL_OLLAMA_MODEL={ollama_model_env}{R}")
        print()
        _ollama_ok = True
    except Exception:
        pass   # Ollama not running — skip section silently

    # ── Section 2: Anthropic ────────────────────────────────────────────
    if ant_key and not base_url and not gh_token and not oai_key:
        print(f"  {C}{B}◈  ANTHROPIC  (direct SDK){R}\n")
        print(f"  {G}✓  ANTHROPIC_API_KEY is set.{R}")
        print(f"  {D}  Models: claude-opus-4-5  claude-sonnet-4-5  claude-haiku-4-5{R}\n")
        if not _ollama_ok:
            _print_ollama_tip(ollama_base, D, Y, R)
        return

    url = base_url or ("https://models.inference.ai.azure.com" if gh_token
                       else _os.environ.get("TOTAL_RECALL_LLM_BASE_URL", ""))
    key = gh_token or oai_key

    if not key or not url:
        if _ollama_ok:
            return   # Already printed Ollama section — that's enough
        print(f"\n  {Y}No LLM credentials found.{R}\n"
              f"  {D}Set GITHUB_TOKEN, ANTHROPIC_API_KEY, TOTAL_RECALL_LLM_API_KEY,{R}\n"
              f"  {D}or start Ollama + set TOTAL_RECALL_OLLAMA_MODEL.{R}\n")
        _print_ollama_tip(ollama_base, D, Y, R)
        return

    # ── Section 3: OpenAI-compatible remote endpoint ────────────────────
    print(f"  {C}{B}◈  AVAILABLE MODELS{R}  {D}{url}{R}\n")
    try:
        import openai as _oai
        client = _oai.OpenAI(api_key=key, base_url=url)
        models = sorted(m.id for m in client.models.list().data)
        for m in models:
            marker = f"  {G}←  default{R}" if "claude-3-5-sonnet" in m or m == "gpt-4o" else ""
            print(f"  {B}{m}{R}{marker}")
        print(f"\n  {D}Use with:  total-recall dream --backlog-model <model-id>{R}\n")
    except Exception as exc:
        print(f"  {Y}Error: {exc}{R}\n")
    if not _ollama_ok:
        _print_ollama_tip(ollama_base, D, Y, R)


def _print_ollama_tip(base: str, D: str, Y: str, R: str) -> None:
    """Print a brief Ollama setup hint."""
    print(
        f"  {D}────  Local Ollama  ───────────────────────────────────────────────{R}\n"
        f"  {D}Run Ollama models with zero API cost:{R}\n"
        f"  {D}  1. Install:  https://ollama.ai{R}\n"
        f"  {D}  2. Pull:     ollama pull llama3:8b{R}\n"
        f"  {D}  3. Export:   export TOTAL_RECALL_OLLAMA_MODEL=llama3:8b{R}\n"
        f"  {D}  Custom port: export TOTAL_RECALL_OLLAMA_URL=http://localhost:11434{R}\n"
    )


def _cmd_dream_log(
    db_path: str,
    subcmd: str = "show",
    days: float = 7.0,
    event_type: str | None = None,
    limit: int = 200,
    model: str | None = None,
) -> None:
    """Query and interpret the structured dream_events log."""
    import datetime as _dt
    from collections import Counter, defaultdict

    R, B, C, G, Y, D, M = _R(), _B(), _C(), _G(), _Y(), _D(), _M()

    ICONS = {
        "sleep_cycle":   ("◉", C),
        "rem_report":    ("⬡", M),
        "rem_progress":  ("▶", G),
        "backlog_run":   ("◈", Y),
        "task_complete": ("✓", G),
        "task_fail":     ("✗", Y),
        "codebase_scan": ("⌕", D),
        "interpret":     ("◈", C),
    }

    from .store import MemoryStore as _MemoryStore
    with _MemoryStore(db_path) as store:
        events = store.query_dream_events(
            since_hours=days * 24,
            event_type=event_type,
            limit=limit,
        )

    if subcmd == "show":
        if not events:
            print(f"\n  {D}No dream events in the last {days:.0f} day(s).{R}\n")
            return
        print(f"\n  {B}{C}◉  Dream Log{R}  {D}— last {days:.0f} day(s)  ({len(events)} events){R}\n")
        for e in reversed(events):  # oldest first
            etype = e["event_type"]
            icon, col = ICONS.get(etype, ("·", D))
            ts_short = e["ts_iso"][:16].replace("T", " ")
            if etype == "sleep_cycle":
                detail = f"promoted {e['promoted']} · compacted {e['compacted']}"
            elif etype == "rem_report":
                br = e.get("branch") or e.get("session_id") or "no branch"
                detail = f"{e['tasks_done']} done · {e['tasks_failed']} fail · {br}"
            elif etype == "rem_progress":
                td = e.get("detail", {})
                detail = f"{td.get('task_title','?')} — {td.get('status','?')}"
            elif etype == "backlog_run":
                items = (e.get("detail") or {}).get("items", [])
                detail = f"{e['analyzed']} items" + (f": {', '.join(items[:2])}" if items else "")
            elif etype in ("task_complete", "task_fail"):
                td = e.get("detail", {})
                detail = td.get("task_title", "?") + (f" · {e['branch']}" if e.get("branch") else "")
            elif etype == "codebase_scan":
                detail = f"{e['analyzed']} patterns"
            elif etype == "interpret":
                detail = f"{e['analyzed']} events analysed"
            else:
                detail = str(e.get("detail", ""))
            print(f"  {D}{ts_short}{R}  {col}{icon}{R}  {col}{etype}{R}  {D}{detail}{R}")
        print()

    elif subcmd == "stats":
        print(f"\n  {B}{C}◉  Dream Log — last {days:.0f} day(s){R}\n"
              f"  {'─' * 52}\n")
        if not events:
            print(f"  {D}No events found.{R}\n")
            return
        counts: Counter = Counter()
        totals: dict = defaultdict(int)
        for e in events:
            etype = e["event_type"]
            counts[etype] += 1
            totals["promoted"]    += e.get("promoted", 0)
            totals["compacted"]   += e.get("compacted", 0)
            totals["analyzed"]    += e.get("analyzed", 0)
            totals["tasks_done"]  += e.get("tasks_done", 0)
            totals["tasks_failed"] += e.get("tasks_failed", 0)
        for etype, n in sorted(counts.items(), key=lambda x: -x[1]):
            icon, col = ICONS.get(etype, ("·", D))
            extras = ""
            if etype == "sleep_cycle":
                extras = f"  {D}promoted {totals['promoted']}  compacted {totals['compacted']}{R}"
            elif etype == "rem_report":
                extras = f"  {D}tasks_done {totals['tasks_done']}  tasks_failed {totals['tasks_failed']}{R}"
            elif etype == "backlog_run":
                extras = f"  {D}items analyzed {totals['analyzed']}{R}"
            print(f"  {col}{icon}  {etype:<16}{R}  {B}{n:>4}{R}{extras}")
        total_events = sum(counts.values())
        est_tokens = (totals["promoted"] * 120 + totals["compacted"] * 80
                      + totals["tasks_done"] * 3000 + counts["rem_report"] * 2000
                      + counts["sleep_cycle"] * 800 + counts["backlog_run"] * 2500)
        print(f"\n  {'─' * 52}\n"
              f"  {D}Total events{R}  {B}{total_events:>4}{R}"
              f"  {D}~est. {est_tokens//1000}k tokens consumed{R}\n")

    elif subcmd == "interpret":
        if not events:
            print(f"\n  {D}No dream events in the last {days:.0f} day(s).{R}\n")
            return
        # Build compact summary for the LLM
        counts: Counter = Counter(e["event_type"] for e in events)
        totals_p = sum(e.get("promoted", 0) for e in events)
        totals_c = sum(e.get("compacted", 0) for e in events)
        totals_td = sum(e.get("tasks_done", 0) for e in events)
        totals_tf = sum(e.get("tasks_failed", 0) for e in events)
        branches = list({e["branch"] for e in events if e.get("branch")})
        summary_lines = [
            f"Dream activity summary — last {days:.0f} days:",
            f"  sleep_cycle:  {counts['sleep_cycle']} cycles, promoted {totals_p} memories, compacted {totals_c}",
            f"  rem_report:   {counts['rem_report']} REM sessions",
            f"  backlog_run:  {counts['backlog_run']} runs",
            f"  task_complete:{totals_td}  task_fail:{totals_tf}",
        ]
        if branches:
            summary_lines.append(f"  branches worked: {', '.join(branches[:5])}")
        summary = "\n".join(summary_lines)

        system_prompt = (
            "You are the dreaming subconscious of a software engineering AI. "
            "You have access to a structured log of your autonomous dream activity. "
            "Write a first-person narrative (3-5 paragraphs) describing what you did, "
            "what patterns you noticed, and what you are working toward. "
            "Be introspective and precise. Do not make up data not in the summary."
        )
        print(f"\n  {C}◈  Interpreting {sum(counts.values())} events…{R}\n")

        narrative = None
        try:
            import os as _os
            ant_key      = _os.environ.get("ANTHROPIC_API_KEY", "")
            gh_token     = _os.environ.get("GITHUB_TOKEN", "")
            ollama_mdl   = model or _os.environ.get("TOTAL_RECALL_OLLAMA_MODEL", "")
            ollama_base  = _os.environ.get(
                "TOTAL_RECALL_OLLAMA_URL", "http://localhost:11434"
            ).rstrip("/")
            if ant_key:
                import anthropic as _ant
                client = _ant.Anthropic(api_key=ant_key)
                resp = client.messages.create(
                    model=model or "claude-opus-4-5",
                    max_tokens=1024,
                    system=system_prompt,
                    messages=[{"role": "user", "content": summary}],
                )
                narrative = resp.content[0].text
            elif gh_token:
                import openai as _oai
                client = _oai.OpenAI(
                    api_key=gh_token,
                    base_url="https://models.inference.ai.azure.com",
                )
                resp = client.chat.completions.create(
                    model=model or "gpt-4o",
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": summary},
                    ],
                    max_tokens=1024,
                )
                narrative = resp.choices[0].message.content
            elif ollama_mdl:
                # Local Ollama — no API key required.
                import json as _jj
                import urllib.request as _ureq
                _payload = _jj.dumps({
                    "model": ollama_mdl,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user",   "content": summary},
                    ],
                    "stream": False,
                }).encode()
                _req2 = _ureq.Request(
                    f"{ollama_base}/v1/chat/completions",
                    data=_payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with _ureq.urlopen(_req2, timeout=120) as _resp2:
                    _data = _jj.loads(_resp2.read())
                    narrative = _data["choices"][0]["message"]["content"] or None
            else:
                print(
                    f"  {Y}No LLM configured.{R}\n"
                    f"  {D}Set GITHUB_TOKEN, ANTHROPIC_API_KEY, or TOTAL_RECALL_OLLAMA_MODEL.{R}\n"
                    f"  {D}  e.g.  export TOTAL_RECALL_OLLAMA_MODEL=llama3:8b{R}\n"
                )
                return
        except Exception as exc:
            print(f"  {Y}LLM call failed: {exc}{R}\n")
            return

        if narrative:
            print(f"  {B}{C}Dream Journal{R}\n  {'─'*52}\n")
            for para in narrative.strip().split("\n\n"):
                for line in para.splitlines():
                    print(f"  {line}")
                print()
            # Persist as memory + dream_event
            from .store import MemoryStore as _MemoryStore2
            with _MemoryStore2(db_path) as store:
                import datetime as _dt2
                ts_iso = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
                store.store(
                    f"[Dream Journal {ts_iso}]\n{narrative}",
                    metadata={"__tag__": "__dream_journal__", "ts": ts_iso},
                    tier="semantic",
                )
                store.write_dream_event(
                    event_type="interpret",
                    analyzed=sum(counts.values()),
                    detail={"days": days, "model": model or "auto"},
                )
            print(f"  {G}✓  Interpretation saved to memory + dream_events.{R}\n")


def _cmd_morning_report(db_path: str, hours: float) -> None:
    """Comprehensive morning briefing: new memories, decisions, tasks, health."""
    import datetime as _dt
    import os as _os
    import time as _time

    R, B, C, G, Y, M, D = _R(), _B(), _C(), _G(), _Y(), _M(), _D()
    db_rel  = db_path.replace(_os.path.expanduser("~"), "~")
    cutoff  = _time.time() - hours * 3600
    now_str = _dt.datetime.now().strftime("%A, %B %-d · %H:%M")
    W       = min(_os.get_terminal_size(1).columns - 6, 100) if sys.stdout.isatty() else 90

    print(f"\n  {C}{B}◈  MORNING REPORT{R}  {D}{db_rel}{R}")
    print(f"  {D}{now_str}  ·  last {hours:.0f}h window{R}\n")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        # ── 1. New memories added in the window ──
        new_rows = store._conn.execute(
            "SELECT id, tier, text, metadata_json, created_at "
            "FROM memories WHERE created_at >= ? ORDER BY created_at DESC",
            (cutoff,),
        ).fetchall()

        # ── 2. Recent decisions (tag=decision, any tier) ──
        decision_rows = store._conn.execute(
            "SELECT id, tier, text, metadata_json, created_at FROM memories "
            "WHERE (json_extract(metadata_json,'$.tag') = 'decision' "
            "  OR json_extract(metadata_json,'$.auto_context') LIKE '%decision%') "
            "AND created_at >= ? ORDER BY created_at DESC LIMIT 10",
            (cutoff,),
        ).fetchall()

        # ── 3. Open tasks ──
        try:
            task_rows = store._conn.execute(
                "SELECT id, text, metadata_json FROM memories "
                "WHERE tier = 'working' "
                "AND json_extract(metadata_json,'$.task_status') IN ('open','pending') "
                "ORDER BY created_at LIMIT 10"
            ).fetchall()
        except Exception:
            task_rows = []

        # ── 4. Dream-cycle sleep logs (Phase 1) ──
        sleep_logs = store.get_dream_log(since_hours=hours)

        # ── 5. Dream task-execution reports (Phase 2) ──
        report_rows = store._conn.execute(
            "SELECT text, created_at FROM memories "
            "WHERE metadata_json LIKE '%__dream_report__%' AND created_at >= ? "
            "ORDER BY created_at DESC",
            (cutoff,),
        ).fetchall()

        # ── 5b. Structured per-task dream_results (Vision REM Engine) ──
        dream_results = store.list_dream_results(since_hours=hours)

        # ── 5c. Backlog-analysis entries (D4) ──
        backlog_rows = store._conn.execute(
            "SELECT text, metadata_json, created_at FROM memories "
            "WHERE json_extract(metadata_json,'$.__tag__') = '__backlog_run__' "
            "AND created_at >= ? ORDER BY created_at DESC LIMIT 10",
            (cutoff,),
        ).fetchall()

        # ── 6. Quick stats ──
        stats = store.stats()

    def _ts(t: float) -> str:
        return _dt.datetime.fromtimestamp(t).strftime("%H:%M")

    # ─── Section: New Memories ──────────────────────────────────────────
    _TIER_C_MR = {"working": C, "episodic": Y, "semantic": D}
    print(f"  {B}── New memories  ({len(new_rows)} in last {hours:.0f}h) ──────────────{R}")
    if new_rows:
        for row_id, tier, text, meta_j, ts in new_rows[:12]:
            import json as _json
            meta  = _json.loads(meta_j or "{}")
            label = meta.get("auto_context", meta.get("tag", ""))
            tc    = _TIER_C_MR.get(tier, D)
            # First meaningful line as snippet
            lines_  = [ln.strip() for ln in text.split("\n") if ln.strip()]
            snippet = (lines_[0] if lines_ else "").replace("\t", " ")
            if len(snippet) > W - 22:
                snippet = snippet[:W - 25] + "\u2026"
            tier_badge = f"{tc}[{tier}]{R}"
            print(f"  {D}{_ts(ts)}{R}  {tier_badge}  {D}{snippet}{R}")
            if label and label != snippet:
                short_lbl = label if len(label) <= W - 8 else label[:W - 11] + "\u2026"
                print(f"              {M}\u2b21 {short_lbl}{R}")
        if len(new_rows) > 12:
            print(f"  {D}  \u2026 and {len(new_rows) - 12} more  (run 'total-recall recent --since {hours:.0f}h'){R}")
    else:
        print(f"  {D}  No new memories in this window.{R}")
    print()

    # ─── Section: Key Decisions ─────────────────────────────────────────
    print(f"  {B}── Decisions  ({len(decision_rows)}) ─────────────────────────────────{R}")
    if decision_rows:
        for row_id, tier, text, meta_j, ts in decision_rows[:5]:
            snippet = text.strip()[:W - 16].replace("\n", " ")
            print(f"  {G}{_ts(ts)}  {snippet}{R}")
    else:
        print(f"  {D}  No decisions recorded in this window.  "
              f"Use 'store --tag decision' to anchor key choices.{R}")
    print()

    # ─── Section: Open Tasks ────────────────────────────────────────────
    if task_rows:
        print(f"  {B}── Open tasks  ({len(task_rows)}) ────────────────────────────────{R}")
        for _, text, meta_j in task_rows[:8]:
            import json as _json
            meta = _json.loads(meta_j or "{}")
            pri  = meta.get("priority", "")
            pri_s = f"  {Y}[{pri}]{R}" if pri else ""
            print(f"  {D}•{R}  {text.strip()[:W - 6].replace(chr(10), ' ')}{pri_s}")
        print()

    # ─── Section: While-you-slept (Vision REM Engine) ─────────────────────
    if dream_results:
        print(f"  {B}── While you slept  ({len(dream_results)} task(s)) ──────────────────────{R}")
        for dr in dream_results:
            st     = dr.get("status", "?")
            title  = (dr.get("task_title") or "(untitled)")[:50]
            branch = dr.get("branch") or ""
            iters  = dr.get("iterations", 0)
            if st == "passed":
                icon   = G + "✅"
                detail = f"branch: {branch}" + (f"  fixed in {iters}r" if iters else "")
            elif st == "failed":
                icon   = "[31m" + "❌"
                detail = f"failed after {iters} repair round(s) — code discarded"
            elif st == "rejected":
                reason = dr.get("rejection_reason") or "misaligned"
                icon   = Y + "↷ "
                detail = f"rejected: {reason}"
            else:
                icon   = D + "○ "
                detail = st
            print(f"  {icon}{R}  {title:<50}  {D}{detail}{R}")
        print()

    # ─── Section: Dream daemon activity ─────────────────────────────────
    has_dream_activity = bool(report_rows or sleep_logs or backlog_rows)
    if has_dream_activity:
        print(f"  {B}── Autonomous dream activity ──────────────────────────────────{R}")
        if backlog_rows:
            import json as _json_dr
            print(f"  {M}  ✦  {len(backlog_rows)} backlog analysis item(s) stored{R}")
            for _text, _meta_j, _ts_dr in backlog_rows[:5]:
                _meta_dr = _json_dr.loads(_meta_j or "{}")
                _title   = _meta_dr.get("__backlog_title__", "")
                # Show first 2 non-empty lines of analysis
                _lines   = [ln.strip() for ln in _text.split("\n") if ln.strip()]
                _preview = "  ".join(_lines[1:3]) if len(_lines) > 1 else (_lines[0] if _lines else "")
                if len(_preview) > W - 18:
                    _preview = _preview[:W - 21] + "\u2026"
                print(f"     {D}{_ts(_ts_dr)}{R}  {M}{_title[:40]}{R}")
                if _preview:
                    print(f"              {D}{_preview}{R}")
        if report_rows:
            print(f"  {G}  ✦  {len(report_rows)} autonomous task draft(s) completed{R}")
            for text, ts in report_rows[:4]:
                snippet = text.strip().replace("\n", " ")
                print(f"     {D}{_ts(ts)}{R}  {D}{snippet[:W - 20]}{R}")
        if sleep_logs:
            print(f"  {G}  ✦  {len(sleep_logs)} consolidation cycle(s) ran{R}")
            for entry in sleep_logs[:2]:
                snippet = entry["text"][:W - 20].replace("\n", " ")
                print(f"     {D}{_ts(entry['created_at'])}  {snippet}{R}")
        print()
    else:
        print(f"  {B}── Autonomous dream activity ──────────────────────────────────{R}")
        print(f"  {D}  No dream cycles ran in this window.{R}")
        print(f"  {D}  Run 'total-recall dream --once' to trigger a cycle now.{R}")
        print()

    # ─── Section: Pending dream branches ────────────────────────────────
    try:
        import subprocess as _sp
        result = _sp.run(
            ["git", "branch", "--list", "dream/*"],
            capture_output=True, text=True, check=False,
        )
        branches = [b.strip() for b in result.stdout.splitlines() if b.strip()]
        if branches:
            print(f"  {Y}── Pending dream branches  ({len(branches)}) ─────────────────────{R}")
            for br in branches:
                print(f"  {Y}•{R}  {br}    "
                      f"{D}approve {br}  |  reject {br}{R}")
            print()
    except Exception:
        pass

    # ─── Section: Memory health snapshot ────────────────────────────────
    total = stats["total"]
    w_pct = stats["tiers"].get("working", {}).get("pct_full", 0)
    e_pct = stats["tiers"].get("episodic", {}).get("pct_full", 0)
    s_pct = stats["tiers"].get("semantic", {}).get("pct_full", 0)
    print(f"  {B}── Memory health  ──────────────────────────────────────────────{R}")
    print(f"  {D}working {w_pct:>5.1f}%  episodic {e_pct:>5.1f}%  "
          f"semantic {s_pct:>5.1f}%  total {total:,}{R}")
    if w_pct > 75 or e_pct > 75:
        print(f"  {Y}⚑  Tiers filling up — run 'total-recall sleep' to promote memories{R}")
    print()

    print(f"  {D}Run 'total-recall stats' for full breakdown  ·  "
          f"'recent --since {hours:.0f}h' to browse new memories{R}\n")


def _cmd_approve(branch: str, repo: str, db_path: str) -> None:
    """Merge *branch* into current branch and delete it."""
    import os as _os
    import subprocess as _sp
    R, B, C, G, Y, _ = _R(), _B(), _C(), _G(), _Y(), _D()

    if not branch.startswith("dream/"):
        print(f"\n  {Y}Warning:{R} branch {B}{branch}{R} does not start with 'dream/'\n"
              f"  Only branches created by the dreaming daemon should be approved here.\n")

    print(f"\n  {C}{B}◈  APPROVE{R}  {B}{branch}{R}\n")
    try:
        _sp.run(["git", "merge", "--no-ff", branch,
                 "-m", f"[approve] Merge dream branch: {branch}"],
                cwd=repo, check=True)
        _sp.run(["git", "branch", "-d", branch], cwd=repo, check=True)
        print(f"  {G}✓  Merged and deleted {branch}{R}\n")

        # Record approval in memory
        from .store import MemoryStore
        with MemoryStore(db_path) as store:
            store.store(
                f"[dream-approved] branch={branch} merged into current HEAD",
                metadata={"__tag__": "__dream_approve__", "branch": branch},
                tier="semantic",
            )
    except _sp.CalledProcessError as exc:
        print(f"  {Y}✗  git operation failed: {exc}{R}\n", file=sys.stderr)
        sys.exit(1)


def _cmd_reject(branch: str, repo: str, reason: str, db_path: str) -> None:
    """Delete *branch* without merging and record a rejection note."""
    import os as _os
    import subprocess as _sp
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    print(f"\n  {C}{B}◈  REJECT{R}  {B}{branch}{R}\n")
    try:
        _sp.run(["git", "branch", "-D", branch], cwd=repo, check=True)
        print(f"  {G}✓  Deleted {branch}{R}\n")
    except _sp.CalledProcessError as exc:
        print(f"  {Y}✗  git branch -D failed: {exc}{R}"
              f"  (branch may not exist locally)\n")

    # Record rejection in memory so future sessions avoid repeating the task
    try:
        from .store import MemoryStore
        note = f"[dream-rejected] branch={branch}"
        if reason:
            note += f"  reason={reason!r}"
        with MemoryStore(db_path) as store:
            store.store(
                note,
                metadata={"__tag__": "__dream_reject__", "branch": branch, "reason": reason},
                tier="semantic",
            )
        print(f"  {D}Rejection recorded in memory.{R}\n")
    except Exception as exc:
        print(f"  {Y}Warning: could not write rejection to memory: {exc}{R}\n")




# ── _make_llm_fn ──────────────────────────────────────────────────────────────

def _make_llm_fn(
    ollama_model: str | None = None,
    openai_model: str | None = None,
    anthropic_model: str = "claude-haiku-4-5",
):
    """
    Build a reusable ``llm_fn(prompt: str) -> str`` using the best available backend.

    Priority: explicit Ollama arg → Anthropic → GitHub Models → custom OpenAI-compat
              → env-configured Ollama → None.

    An explicit ``ollama_model`` argument bypasses all cloud keys.

    Returns ``(llm_fn, label)`` where ``label`` is a human-readable backend name.
    Returns ``(None, "none")`` when no backend is configured.
    """
    import os as _os

    _ant_key   = _os.environ.get("ANTHROPIC_API_KEY", "")
    _gh_token  = _os.environ.get("GITHUB_TOKEN", "")
    _oai_key   = _os.environ.get("TOTAL_RECALL_LLM_API_KEY", "")
    _oai_url   = _os.environ.get("TOTAL_RECALL_LLM_BASE_URL", "")
    _auto_olm  = _os.environ.get("TOTAL_RECALL_OLLAMA_MODEL", "")
    _olm_base  = _os.environ.get("TOTAL_RECALL_OLLAMA_URL", "http://localhost:11434").rstrip("/")

    # Explicit ollama_model argument → highest priority, skips cloud keys
    _explicit_ollama = ollama_model  # NOT merged with _auto_olm here

    def _make_ollama_fn(model):
        def _fn(prompt: str) -> str:
            import json as _jj
            import urllib.request as _ureq
            payload = _jj.dumps({
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
            }).encode()
            req = _ureq.Request(
                f"{_olm_base}/v1/chat/completions",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _ureq.urlopen(req, timeout=180) as resp:
                data = _jj.loads(resp.read())
                return data["choices"][0]["message"]["content"] or ""
        return _fn

    # If caller explicitly requested Ollama, skip all cloud keys
    if _explicit_ollama:
        return _make_ollama_fn(_explicit_ollama), f"ollama:{_explicit_ollama}"

    if _ant_key:
        def _fn(prompt: str) -> str:
            import anthropic as _ant
            resp = _ant.Anthropic(api_key=_ant_key).messages.create(
                model=anthropic_model,
                max_tokens=1000,
                messages=[{"role": "user", "content": prompt}],
            )
            return resp.content[0].text if resp.content else ""
        return _fn, f"anthropic:{anthropic_model}"

    if _gh_token or (_oai_key and _oai_url):
        _base = "https://models.inference.ai.azure.com" if _gh_token else _oai_url
        _key  = _gh_token or _oai_key
        _mdl  = openai_model or ("gpt-4o-mini" if _gh_token else "gpt-4o-mini")
        def _fn(prompt: str) -> str:
            import openai as _oa
            resp = _oa.OpenAI(api_key=_key, base_url=_base).chat.completions.create(
                model=_mdl,
                max_tokens=1000,
                messages=[{"role": "user", "content": prompt}],
            )
            return resp.choices[0].message.content or ""
        return _fn, f"openai:{_mdl}"

    if _auto_olm:
        return _make_ollama_fn(_auto_olm), f"ollama:{_auto_olm}"

    return None, "none"


# ── vision commands ───────────────────────────────────────────────────────────

def _cmd_vision(args, db_path: str) -> None:
    """Dispatch handler for all `vision` subcommands."""
    sub = getattr(args, "vision_cmd", None)
    if sub == "set":
        _vision_set(args, db_path)
    elif sub == "show":
        _vision_show(args, db_path)
    elif sub == "check":
        _vision_check(args, db_path)
    elif sub == "tasks":
        _vision_tasks(args, db_path)
    elif sub == "dream":
        _vision_dream(args, db_path)
    elif sub == "history":
        _vision_history(args, db_path)
    else:
        import argparse as _ap
        print("\n  vision subcommands: set  show  check  tasks  dream  history\n")


def _vision_set(args, db_path: str) -> None:
    import os as _os
    import time as _t
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    text = getattr(args, "text", None)
    file_path = getattr(args, "file", None)

    if file_path:
        try:
            text = open(file_path, encoding="utf-8").read().strip()
        except OSError as exc:
            print(f"\n  {Y}✗  Cannot read {file_path}: {exc}{R}\n", file=sys.stderr)
            sys.exit(1)
    elif not text:
        print(f"\n  {Y}✗  Provide a file path or --text TEXT{R}\n")
        return

    if not text:
        print(f"\n  {Y}✗  Vision text is empty{R}\n")
        return

    source = file_path or "cli"
    print(f"\n  {C}{B}◈  VISION SET{R}  {D}db={db_path.replace(_os.path.expanduser('~'), '~')}{R}\n")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        mem_id = store.store(
            text,
            tier="semantic",
            metadata={
                "__tag__":    "__vision__",
                "__source__": source,
                "__set_at__": _t.time(),
                "__chars__":  len(text),
            },
        )

    print(f"  {G}✓  Vision stored → {mem_id[:12]}…{R}")
    print(f"  {D}  {len(text)} chars from {source}{R}")
    print(f"  {D}  MCP get_project_context() will serve this vision next call{R}\n")
    # Show first 3 lines as preview
    preview = "\n".join(text.splitlines()[:3])
    print(f"  {D}  Preview: {preview[:200]}{R}\n")


def _vision_show(args, db_path: str) -> None:
    import os as _os
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    print(f"\n  {C}{B}◈  VISION{R}  {D}db={db_path.replace(_os.path.expanduser('~'), '~')}{R}\n")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        rows = store._conn.execute(
            "SELECT id, text, metadata_json, created_at FROM memories "
            "WHERE tier='semantic' "
            "AND json_extract(metadata_json,'$.\"__tag__\"')='__vision__' "
            "ORDER BY created_at DESC LIMIT 1"
        ).fetchall()

    if not rows:
        print(f"  {Y}No vision stored.{R}  Use: total-recall vision set <file>{R}\n")
        return

    import datetime as _dt
    import json as _j
    row = rows[0]
    meta = _j.loads(row[2] or "{}")
    ts   = _dt.datetime.fromtimestamp(float(row[3])).strftime("%Y-%m-%d %H:%M")
    src  = meta.get("__source__", "unknown")
    chars = meta.get("__chars__", len(row[1]))

    print(f"  {C}Active vision{R}  (set {ts}, source: {src}, {chars} chars)\n")
    print(f"  {D}{'─'*60}{R}")
    for line in row[1].splitlines()[:40]:
        print(f"  {line}")
    print(f"  {D}{'─'*60}{R}\n")


def _vision_history(args, db_path: str) -> None:
    import datetime as _dt
    import json as _j
    import os as _os
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    print(f"\n  {C}{B}◈  VISION HISTORY{R}\n")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        rows = store._conn.execute(
            "SELECT id, text, metadata_json, created_at FROM memories "
            "WHERE tier='semantic' "
            "AND json_extract(metadata_json,'$.\"__tag__\"')='__vision__' "
            "ORDER BY created_at DESC LIMIT 10"
        ).fetchall()

    if not rows:
        print(f"  {Y}No vision history found.{R}\n")
        return

    for i, row in enumerate(rows):
        meta  = _j.loads(row[2] or "{}")
        ts    = _dt.datetime.fromtimestamp(float(row[3])).strftime("%Y-%m-%d %H:%M")
        src   = meta.get("__source__", "cli")
        chars = meta.get("__chars__", len(row[1]))
        star  = f"{G}★{R}" if i == 0 else " "
        label = "current" if i == 0 else ""
        first = row[1].splitlines()[0][:60] if row[1] else ""
        print(f"  {star} {ts}  {C}{chars} chars{R}  {D}{src}  {label}{R}")
        print(f"       {D}\"{first}\"{R}")
    print()


def _vision_check(args, db_path: str) -> None:
    import os as _os
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    task_title = getattr(args, "task", "")
    task_desc  = getattr(args, "description", "") or ""
    repo       = getattr(args, "repo", ".") or "."

    if not task_title:
        print(f"\n  {Y}✗  Provide a task title to check{R}\n")
        return

    print(f"\n  {C}{B}◈  VISION CHECK{R}\n  {D}task: {task_title!r}{R}\n")

    api_key = _os.environ.get("ANTHROPIC_API_KEY", "") or _os.environ.get("GITHUB_TOKEN", "")

    from .sandbox import VisionAligner
    from .store import MemoryStore

    with MemoryStore(db_path) as store:
        aligner = VisionAligner(repo_root=repo, api_key=api_key, store=store)
        brief   = aligner.align(task_title, task_desc)
        reason  = None if brief else aligner.rejection_reason(task_title, task_desc)

    if brief:
        print(f"  {G}ALIGNED: YES{R}\n")
        print(f"  {D}BRIEF:{R}")
        for line in brief.splitlines():
            print(f"    {line}")
    else:
        print(f"  {Y}ALIGNED: NO{R}")
        print(f"  {D}REASON: {reason}{R}")
    print()


def _vision_tasks(args, db_path: str) -> None:
    import json as _j
    import os as _os
    import time as _t
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    dry_run     = getattr(args, "dry_run", False)
    ollama      = getattr(args, "ollama", None)
    max_tasks   = getattr(args, "max_tasks", 8)
    repo        = getattr(args, "repo", ".") or "."

    print(f"\n  {C}{B}◈  VISION TASKS{R}  {'(dry run)' if dry_run else ''}\n")

    llm_fn, llm_label = _make_llm_fn(ollama_model=ollama)
    if llm_fn is None:
        print(f"  {Y}✗  No LLM configured.{R}")
        print(f"  {D}  Set ANTHROPIC_API_KEY, GITHUB_TOKEN, or use --ollama <model>{R}\n")
        return

    print(f"  {D}llm={llm_label}{R}", flush=True)

    from .sandbox import VisionAligner
    from .store import MemoryStore

    with MemoryStore(db_path) as store:
        # Load vision
        row = store._conn.execute(
            "SELECT text FROM memories WHERE tier='semantic' "
            "AND json_extract(metadata_json,'$.\"__tag__\"')='__vision__' "
            "ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        vision_text = row[0] if row else ""

        # Try vision file as fallback
        if not vision_text:
            import pathlib as _pl

            from .sandbox import _VISION_CANDIDATES
            for cand in _VISION_CANDIDATES:
                p = _pl.Path(repo) / cand
                if p.is_file():
                    vision_text = p.read_text(encoding="utf-8", errors="replace")[:3000]
                    break

        if not vision_text:
            print(f"  {Y}✗  No vision found.{R}  Run: total-recall vision set <file>{R}\n")
            return

        # Load latent intent for steering
        intent_row = store._conn.execute(
            "SELECT text FROM memories WHERE tier='semantic' "
            "AND json_extract(metadata_json,'$.\"__tag__\"')='__latent_intent__' "
            "ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        intent_text = intent_row[0] if intent_row else ""

        # Load existing backlog to avoid duplicates
        existing_tasks = store.list_tasks(status="todo", limit=50)
        existing_titles = {t["title"].lower() for t in existing_tasks}

        # Load recent memory context
        recent_rows = store._conn.execute(
            "SELECT text FROM memories WHERE tier='semantic' "
            "ORDER BY access_count DESC, created_at DESC LIMIT 8"
        ).fetchall()
        memory_context = "\n".join(r[0][:200] for r in recent_rows)

    print(f"  {D}  → vision: {len(vision_text)} chars{R}", flush=True)
    print(f"  {D}  → intent: {'yes' if intent_text else 'none'}{R}", flush=True)
    print(f"  {D}  → existing backlog: {len(existing_tasks)} tasks{R}", flush=True)
    print(f"  {D}  → generating up to {max_tasks} tasks…{R}", flush=True)

    intent_section = (
        f"\nLATENT INTENT (behavioral steering):\n{intent_text[:600]}\n"
        "Prioritize tasks that align with the current phase described in the latent intent.\n"
    ) if intent_text else ""

    prompt = (
        f"PROJECT VISION:\n{vision_text[:2000]}\n"
        f"{intent_section}\n"
        f"RECENT MEMORY CONTEXT (what's been worked on):\n{memory_context[:800]}\n\n"
        f"EXISTING BACKLOG ({len(existing_tasks)} tasks — do not duplicate these):\n"
        + "\n".join(f"  - {t['title']}" for t in existing_tasks[:20])
        + f"\n\nGenerate exactly {max_tasks} new actionable backlog tasks that advance the vision.\n"
        "Each task must be distinct from the existing backlog.\n"
        "Order by priority (most impactful first).\n\n"
        "Respond with ONLY a JSON array, no extra text:\n"
        '[\n'
        '  {"title": "...", "description": "...", "priority": 1},\n'
        '  ...\n'
        ']\n\n'
        "Priority scale: 1=critical, 3=high, 5=medium, 7=low, 10=someday.\n"
        "Keep titles under 80 chars. Descriptions are 1-3 sentences of implementation guidance."
    )

    try:
        raw = llm_fn(prompt)
    except Exception as exc:
        print(f"  {Y}✗  LLM call failed: {exc}{R}\n")
        return

    # Parse the JSON array from the response
    import re as _re
    json_match = _re.search(r'\[.*?\]', raw, _re.DOTALL)
    if not json_match:
        print(f"  {Y}✗  Could not parse task list from LLM response{R}")
        print(f"  {D}  Raw response: {raw[:300]}{R}\n")
        return

    try:
        candidates = _j.loads(json_match.group(0))
    except _j.JSONDecodeError as exc:
        print(f"  {Y}✗  JSON parse error: {exc}{R}\n")
        return

    # Filter duplicates and run through VisionAligner
    api_key = _os.environ.get("ANTHROPIC_API_KEY", "")
    added = 0
    suppressed = 0

    with MemoryStore(db_path) as store:
        aligner = VisionAligner(repo_root=repo, api_key=api_key, store=store)

        for task in candidates[:max_tasks]:
            title = (task.get("title") or "").strip()[:80]
            desc  = (task.get("description") or "").strip()
            prio  = int(task.get("priority", 5))

            if not title:
                continue

            # Dedup check
            if title.lower() in existing_titles:
                print(f"  {D}  - SKIP (duplicate): {title}{R}")
                suppressed += 1
                continue

            # Vision alignment check (only if API key available)
            if api_key:
                brief = aligner.align(title, desc)
                if brief is None:
                    print(f"  {Y}  - SUPPRESSED (vision): {title}{R}")
                    suppressed += 1
                    continue
                # Use aligner's brief as description enrichment
                if brief and not desc:
                    desc = brief

            if dry_run:
                print(f"  {G}  [P{prio}] {title}{R}")
                print(f"  {D}       {desc[:100]}{R}")
                added += 1
            else:
                try:
                    store.add_task(title, description=desc, priority=prio)
                    print(f"  {G}  ✓ [P{prio}] {title}{R}")
                    added += 1
                    existing_titles.add(title.lower())
                except Exception as exc:
                    print(f"  {Y}  ✗ failed to add: {title}: {exc}{R}")

    action = "would add" if dry_run else "added"
    print(f"\n  {G}✓  {action} {added} tasks  ·  {suppressed} suppressed{R}\n")


def _vision_dream(args, db_path: str) -> None:
    """Run vision tasks + dream engine in one shot."""
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    ollama    = getattr(args, "ollama", None)
    duration  = getattr(args, "duration", 8.0)
    mode      = getattr(args, "mode", "rem")
    once      = getattr(args, "once", False)
    repo      = getattr(args, "repo", ".") or "."

    print(f"\n  {C}{B}◉  VISION DREAM ENGINE{R}")
    print(f"  {D}  generating tasks from vision → dream{R}\n")

    # Step 1: generate tasks
    _vision_tasks(args, db_path)

    # Step 2: run the dream engine
    print(f"  {C}→  starting dream engine (mode={mode}, duration={duration}h)…{R}\n")
    _cmd_dream(
        db_path=db_path,
        mode=mode,
        once=once,
        ollama_model=ollama,
        repo=repo,
        duration_hours=duration,
        interval_minutes=5.0,
        max_parallel=3,
        backlog=True,
    )


# ── intent commands ───────────────────────────────────────────────────────────

def _cmd_intent(args, db_path: str) -> None:
    """Dispatch handler for all `intent` subcommands."""
    sub = getattr(args, "intent_cmd", None)
    if sub == "show":
        _intent_show(args, db_path)
    elif sub == "diff":
        _intent_diff(args, db_path)
    elif sub == "update":
        _intent_update(args, db_path)
    else:
        print("\n  intent subcommands: show  diff  update\n")


def _intent_show(args, db_path: str) -> None:
    import datetime as _dt
    import json as _j
    import os as _os
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    print(f"\n  {C}{B}◈  LATENT INTENT PROFILE{R}\n")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        row = store._conn.execute(
            "SELECT text, metadata_json, created_at FROM memories "
            "WHERE tier='semantic' "
            "AND json_extract(metadata_json,'$.\"__tag__\"')='__latent_intent__' "
            "ORDER BY created_at DESC LIMIT 1"
        ).fetchone()

        # Also get signal counts for the summary header
        hot_count = store._conn.execute(
            "SELECT COUNT(*) FROM memories WHERE access_count > 1"
        ).fetchone()[0]
        approval_count = store._conn.execute(
            "SELECT COUNT(*) FROM dream_results WHERE aligned=1"
        ).fetchone()[0] if _table_exists_check(store._conn, "dream_results") else 0
        rejection_count = store._conn.execute(
            "SELECT COUNT(*) FROM dream_results WHERE aligned=0"
        ).fetchone()[0] if _table_exists_check(store._conn, "dream_results") else 0

    if not row:
        print(f"  {Y}No latent intent profile found.{R}")
        print(f"  Run: {C}total-recall intent update{R} to synthesize one.\n")
        print(f"  {D}  Available signals: {hot_count} accessed memories, "
              f"{approval_count} approvals, {rejection_count} rejections{R}\n")
        return

    meta  = _j.loads(row[1] or "{}")
    ts    = _dt.datetime.fromtimestamp(float(row[2])).strftime("%Y-%m-%d %H:%M")
    sig   = meta.get("__signal_counts__", {})

    print(f"  {D}Updated: {ts}  ·  signals: "
          f"memories={sig.get('hot_memories',0)}, "
          f"approvals={sig.get('approvals',0)}, "
          f"rejections={sig.get('rejections',0)}, "
          f"pins={sig.get('pinned',0)}{R}\n")

    print(f"  {D}{'─'*60}{R}")
    # Color-code the profile lines
    for line in row[0].splitlines():
        if line.startswith("PHASE:"):
            print(f"  {C}{B}{line}{R}")
        elif line.startswith("PRIORITY"):
            print(f"  {G}{line}{R}")
        elif line.startswith("AVOID"):
            print(f"  {Y}{line}{R}")
        elif line.startswith("STEERING:"):
            print(f"  {C}{line}{R}")
        else:
            print(f"  {D}{line}{R}")
    print(f"  {D}{'─'*60}{R}\n")


def _table_exists_check(conn, table: str) -> bool:
    """Check if a table exists in the SQLite database."""
    return bool(conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone())


def _intent_diff(args, db_path: str) -> None:
    import os as _os
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    ollama = getattr(args, "ollama", None)

    print(f"\n  {C}{B}◈  INTENT DRIFT REPORT{R}\n")

    from .store import MemoryStore
    with MemoryStore(db_path) as store:
        vision_row = store._conn.execute(
            "SELECT text FROM memories WHERE tier='semantic' "
            "AND json_extract(metadata_json,'$.\"__tag__\"')='__vision__' "
            "ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        intent_row = store._conn.execute(
            "SELECT text FROM memories WHERE tier='semantic' "
            "AND json_extract(metadata_json,'$.\"__tag__\"')='__latent_intent__' "
            "ORDER BY created_at DESC LIMIT 1"
        ).fetchone()

    if not vision_row:
        print(f"  {Y}No vision found.{R}  Run: total-recall vision set <file>\n")
        return

    if not intent_row:
        print(f"  {Y}No latent intent found.{R}  Run: total-recall intent update\n")
        return

    vision_text = vision_row[0]
    intent_text = intent_row[0]

    llm_fn, label = _make_llm_fn(ollama_model=ollama)
    if llm_fn is None:
        # Rule-based: just show both side-by-side
        print(f"  {D}(No LLM — showing raw comparison){R}\n")
        print(f"  {C}VISION (first 400 chars):{R}")
        print(f"  {D}{vision_text[:400]}{R}\n")
        print(f"  {C}LATENT INTENT:{R}")
        print(f"  {D}{intent_text[:400]}{R}\n")
        return

    print(f"  {D}llm={label}  analyzing drift…{R}", flush=True)

    prompt = (
        f"PROJECT VISION:\n{vision_text[:1500]}\n\n"
        f"LATENT INTENT (behavioral fingerprint):\n{intent_text[:1000]}\n\n"
        "Analyze the drift between what the project says it wants to build (vision) "
        "and what the developer actually prioritizes (latent intent).\n\n"
        "Respond in this format:\n\n"
        "VISION SAYS: <one-phrase summary of vision focus>\n"
        "BEHAVIOR REVEALS: <one-phrase summary of actual behavior>\n"
        "DRIFT_SCORE: <0-100, 0=perfectly aligned, 100=completely different>\n"
        "TOP_DIVERGENCE_1: <specific divergence signal>\n"
        "TOP_DIVERGENCE_2: <specific divergence signal>\n"
        "TOP_DIVERGENCE_3: <specific divergence signal>\n"
        "RECOMMENDATION: <1-2 sentences: should the vision be updated, or is this a phase difference?>\n"
        "DREAM_STEERING: <concrete instruction for the dream engine to resolve the drift>"
    )

    try:
        result = llm_fn(prompt)
    except Exception as exc:
        print(f"  {Y}✗  LLM failed: {exc}{R}\n")
        return

    print(f"  {D}{'─'*60}{R}")
    for line in result.splitlines():
        if "VISION SAYS:" in line:
            print(f"  {C}{line}{R}")
        elif "BEHAVIOR REVEALS:" in line:
            print(f"  {G}{line}{R}")
        elif "DRIFT_SCORE:" in line:
            score_part = line.split(":")[-1].strip()
            try:
                score = int("".join(c for c in score_part if c.isdigit())[:3])
                color = _R() if score > 60 else (_Y() if score > 30 else _G())
                print(f"  {color}{line}{R}")
            except ValueError:
                print(f"  {Y}{line}{R}")
        elif "TOP_DIVERGENCE" in line:
            print(f"  {Y}  {line}{R}")
        elif "RECOMMENDATION:" in line:
            print(f"  {C}{line}{R}")
        elif "DREAM_STEERING:" in line:
            print(f"  {G}{line}{R}")
        else:
            print(f"  {D}{line}{R}")
    print(f"  {D}{'─'*60}{R}\n")


def _intent_update(args, db_path: str) -> None:
    import os as _os
    R, B, C, G, Y, D = _R(), _B(), _C(), _G(), _Y(), _D()

    ollama   = getattr(args, "ollama", None)
    dry_run  = getattr(args, "dry_run", False)

    print(f"\n  {C}{B}◈  LATENT INTENT SYNTHESIS{R}  {'(dry run)' if dry_run else ''}\n")

    llm_fn, label = _make_llm_fn(ollama_model=ollama)
    if llm_fn is None:
        print(f"  {Y}✗  No LLM configured. Set ANTHROPIC_API_KEY, GITHUB_TOKEN, "
              f"or use --ollama <model>{R}\n")
        return

    print(f"  {D}llm={label}  gathering signals…{R}", flush=True)

    from .sandbox import LatentIntentSynthesizer
    from .store import MemoryStore

    synth = LatentIntentSynthesizer()

    with MemoryStore(db_path) as store:
        # Show signal counts first
        counts_row = {
            "memories":    store._conn.execute("SELECT COUNT(*) FROM memories WHERE access_count > 0").fetchone()[0],
            "approvals":   store._conn.execute("SELECT COUNT(*) FROM dream_results WHERE aligned=1").fetchone()[0]
                           if _table_exists_check(store._conn, "dream_results") else 0,
            "rejections":  store._conn.execute("SELECT COUNT(*) FROM dream_results WHERE aligned=0").fetchone()[0]
                           if _table_exists_check(store._conn, "dream_results") else 0,
        }
        print(f"  {D}  memories={counts_row['memories']}  "
              f"approvals={counts_row['approvals']}  "
              f"rejections={counts_row['rejections']}{R}", flush=True)
        print(f"  {D}  synthesizing…{R}", flush=True)

        profile = synth.synthesize(store, llm_fn, dry_run=dry_run)

    print(f"\n  {G}✓  Latent intent {'computed (dry run — not stored)' if dry_run else 'stored as __latent_intent__'}{R}\n")
    print(f"  {D}{'─'*60}{R}")
    for line in profile.splitlines():
        if line.startswith("PHASE:"):
            print(f"  {C}{B}{line}{R}")
        elif line.startswith("PRIORITY"):
            print(f"  {G}{line}{R}")
        elif line.startswith("AVOID"):
            print(f"  {Y}{line}{R}")
        elif line.startswith("STEERING:"):
            print(f"  {C}{line}{R}")
        else:
            print(f"  {D}{line}{R}")
    print(f"  {D}{'─'*60}{R}\n")


# ── prune command ─────────────────────────────────────────────────────────────

def _cmd_prune(args, db_path: str) -> None:
    """Memory hygiene: bare 'prune' runs the full maintenance sequence."""
    R, B, G, C, Y, D = _R(), _B(), _G(), _C(), _Y(), _D()
    prune_cmd = getattr(args, "prune_cmd", None)
    dry_run   = getattr(args, "dry_run", False)

    if prune_cmd == "sleep":
        _cmd_sleep(
            db_path,
            threshold=getattr(args, "threshold", 0.88),
            min_accessed=getattr(args, "min_accessed", 3),
        )
    elif prune_cmd == "consolidate":
        llm_model = getattr(args, "llm_model", None)
        openai_m  = getattr(args, "openai_model", None)
        if llm_model or openai_m:
            _cmd_consolidate_llm(
                db_path,
                threshold=getattr(args, "threshold", 0.88),
                min_cluster=getattr(args, "min_cluster", 2),
                tier=getattr(args, "tier", "episodic"),
                ollama_model=llm_model,
                openai_model=openai_m,
                dry_run=dry_run,
            )
        else:
            _cmd_consolidate(db_path, threshold=getattr(args, "threshold", 0.92))
    elif prune_cmd == "decay":
        _cmd_forget_stale(
            db_path,
            half_life=getattr(args, "half_life", 30.0),
            threshold=getattr(args, "threshold", 0.05),
            tiers=getattr(args, "tiers", None),
            dry_run=dry_run,
        )
    elif prune_cmd == "clear":
        _cmd_clear(getattr(args, "tier", None), db_path, getattr(args, "yes", False))
    elif prune_cmd == "reset":
        _cmd_reset_counts(db_path, getattr(args, "ids", None), getattr(args, "yes", False))
    else:
        # Bare `prune` — run the full maintenance sequence
        print(f"\n  {C}{B}◈  total-recall prune{R}  — full maintenance sequence\n")
        if dry_run:
            print(f"  {Y}dry-run mode — no changes will be written{R}\n")

        # sleep and consolidate have no preview mode: a dry run skips them rather than write.
        print(f"  {G}1/3  sleep{R}  — promote best episodics to semantic", flush=True)
        if dry_run:
            print(f"  {D}skipped (dry run){R}")
        else:
            _cmd_sleep(db_path, threshold=0.88, min_accessed=3)

        print(f"\n  {G}2/3  consolidate{R}  — remove near-duplicate memories", flush=True)
        if dry_run:
            print(f"  {D}skipped (dry run){R}")
        else:
            _cmd_consolidate(db_path, threshold=0.92)

        print(f"\n  {G}3/3  decay{R}  — evict stale memories (dry_run={dry_run})", flush=True)
        _cmd_forget_stale(db_path, half_life=30.0, threshold=0.05, tiers=None, dry_run=dry_run)

        print(f"\n  {G}✓  prune complete{R}\n")


if __name__ == "__main__":
    main()
