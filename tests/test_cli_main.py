"""The `total-recall` command (src/total_recall/__main__.py), run in-process.

Every test calls ``main()`` with a patched ``sys.argv`` so coverage sees it. HOME, the default
database and the secrets file all point into ``tmp_path``; no test opens a network connection
(an autouse guard refuses AF_INET connects), starts a server (``uvicorn.run`` and the MCP stdio
loop are replaced by recorders) or reads the keyboard (``input`` answers from a list, else EOF).
The memory library runs on the dependency-free trigram embedder (TOTAL_RECALL_OFFLINE=1).
"""
from __future__ import annotations

import argparse
import importlib.metadata
import io
import json
import re
import socket
import sqlite3
import subprocess
import sys
import time
import types
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest

import total_recall
from total_recall import __main__ as tr_main

ROOT = Path(__file__).resolve().parent.parent

# ── the command tree ─────────────────────────────────────────────────────────

COMMANDS: list[tuple[str, ...]] = [
    (),
    ("init",), ("boot",), ("live-sync",), ("serve",), ("mcp",), ("stats",), ("status",),
    ("search",), ("ask",), ("clear",), ("consolidate",), ("forget",), ("store-file",),
    ("store",), ("export",), ("import",), ("warmup",), ("recent",), ("recall",), ("update",),
    ("delete",), ("pin",), ("unpin",), ("tags",), ("find-dupes",), ("reset-counts",),
    ("sleep",), ("decay",), ("consolidate-llm",), ("demo",), ("join",), ("doctor",), ("notify",), ("trello",), ("webhooks",), ("server-check",), ("explore",), ("hive-server",),
    ("hive-status",), ("morning-report",), ("approve",), ("reject",), ("backlog-run",),
    ("log-prompt",),
    ("task",), ("task", "add"), ("task", "list"), ("task", "done"), ("task", "reject"),
    ("task", "update"), ("task", "rm"),
    ("dream",), ("dream", "backlog"), ("dream", "approve"), ("dream", "reject"),
    ("dream", "report"), ("dream", "log"), ("dream", "log", "show"), ("dream", "log", "stats"),
    ("dream", "log", "interpret"), ("dream", "prompt"),
    ("dream-log",), ("dream-log", "show"), ("dream-log", "stats"), ("dream-log", "interpret"),
    ("secret",), ("secret", "set"), ("secret", "get"), ("secret", "delete"), ("secret", "list"),
    ("vision",), ("vision", "set"), ("vision", "show"), ("vision", "history"),
    ("vision", "check"), ("vision", "tasks"), ("vision", "dream"),
    ("intent",), ("intent", "show"), ("intent", "update"), ("intent", "diff"),
    ("prune",), ("prune", "sleep"), ("prune", "consolidate"), ("prune", "decay"),
    ("prune", "clear"), ("prune", "reset"),
    ("hive",), ("hive", "start"), ("hive", "status"),
]

LLM_ENV = ("ANTHROPIC_API_KEY", "GITHUB_TOKEN", "OPENAI_API_KEY", "TOTAL_RECALL_LLM_API_KEY",
           "TOTAL_RECALL_LLM_BASE_URL", "TOTAL_RECALL_OLLAMA_MODEL", "TOTAL_RECALL_OLLAMA_URL",
           "HIVE_URL", "HIVE_TOKEN", "HIVE_SECRET", "HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN",
           "RFC_MEMORY_DB", "TOTAL_RECALL_EXPLORER_TOKEN")


@dataclass
class Result:
    code: int
    out: str
    err: str

    @property
    def text(self) -> str:
        return self.out + self.err


@pytest.fixture(autouse=True)
def _sandbox(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TOTAL_RECALL_DB", str(tmp_path / "default.db"))
    monkeypatch.setenv("TOTAL_RECALL_OFFLINE", "1")
    monkeypatch.setenv("TOTAL_RECALL_SECRETS_FILE", str(tmp_path / "secrets.enc"))
    monkeypatch.setenv("TOTAL_RECALL_REPO_MAP", "off")
    for k in LLM_ENV:
        monkeypatch.delenv(k, raising=False)

    real_connect = socket.socket.connect

    def _no_network(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6):
            raise OSError(f"network disabled in tests: {address!r}")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", _no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", lambda self, address: 111)   # every port is free

    def _no_keyboard(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", _no_keyboard)
    monkeypatch.setattr(tr_main.signal, "signal", lambda *a, **k: None)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def cli(capsys, monkeypatch):
    def run(*argv, stdin: str | None = None, answers: list[str] | None = None) -> Result:
        monkeypatch.setattr(sys, "argv", ["total-recall", *map(str, argv)])
        if stdin is not None:
            monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        if answers is not None:
            it = iter(answers)

            def _answer(prompt=""):
                print(prompt, end="")
                try:
                    return next(it)
                except StopIteration:
                    raise EOFError from None

            monkeypatch.setattr("builtins.input", _answer)
        code = 0
        try:
            tr_main.main()
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        got = capsys.readouterr()
        assert "Traceback" not in got.out + got.err
        return Result(code, got.out, got.err)

    return run


@pytest.fixture
def db(tmp_path) -> str:
    return str(tmp_path / "mem.db")


def count(db_path: str, where: str = "") -> int:
    with sqlite3.connect(db_path) as c:
        return c.execute(f"SELECT COUNT(*) FROM memories {where}").fetchone()[0]


def stored_id(res: Result) -> str:
    m = re.search(r"id: ([0-9a-f-]{36})", res.out)
    assert m, res.out
    return m.group(1)


def age(db_path: str, days: float, where: str = "") -> None:
    ts = time.time() - days * 86400
    with sqlite3.connect(db_path) as c:
        c.execute(f"UPDATE memories SET created_at=?, last_accessed_at=? {where}", (ts, ts))


# ── 1. every parser answers --help ───────────────────────────────────────────

@pytest.mark.parametrize("path", COMMANDS, ids=lambda p: " ".join(p) or "top")
def test_every_command_answers_help(cli, path):
    r = cli(*path, "--help")
    assert r.code == 0
    assert "usage: total-recall" in r.out


def test_the_help_list_is_the_whole_command_tree(monkeypatch):
    """A command added to the parser without a --help smoke above fails here."""
    seen: dict = {}

    class _Stop(Exception):
        pass

    def _capture(self, *a, **k):
        seen["parser"] = self
        raise _Stop

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", _capture)
    monkeypatch.setattr(sys, "argv", ["total-recall"])
    with pytest.raises(_Stop):
        tr_main.main()

    def walk(p, prefix):
        yield prefix
        for act in p._actions:
            if isinstance(act, argparse._SubParsersAction):
                for name, child in act.choices.items():
                    yield from walk(child, (*prefix, name))

    assert set(walk(seen["parser"], ())) == set(COMMANDS)


def test_version(cli):
    r = cli("--version")
    assert r.code == 0 and r.out.startswith("total-recall ")


@pytest.mark.parametrize("argv, needle", [
    (("no-such-command",), "invalid choice"),
    (("search",), "required: query"),
    (("search", "x", "--k", "many"), "invalid int value"),
    (("recall",), "required"),
    (("delete",), "one of the arguments"),
    (("task", "list", "--status", "someday"), "invalid choice"),
    (("boot", ".", "--strategy", "paragraphs"), "invalid choice"),
    (("mcp",), "mcp needs --work"),
])
def test_bad_flags_exit_2_with_usage(cli, argv, needle):
    r = cli(*argv)
    assert r.code == 2
    assert "usage:" in r.err and needle in r.err


# ── 2. the memory library, end to end ────────────────────────────────────────

def test_store_search_recall_update_pin_tags(cli, db):
    r = cli("store", "Decided to use Postgres for the ledger service", "--tag", "decision",
            "--tier", "semantic", "--db", db)
    assert r.code == 0 and "Stored" in r.out and "tag=decision" in r.out
    pg = stored_id(r)
    jwt = stored_id(cli("store", "The auth service signs JWT tokens with RS256 keys",
                        "--tag", "auth", "--db", db))
    r = cli("store", "-", "--db", db, stdin="piped note about the redis cache eviction policy\n")
    assert r.code == 0 and "redis cache" in r.out
    assert count(db) == 3

    r = cli("search", "Postgres ledger", "--db", db)
    assert r.code == 0 and "SEARCH" in r.out and "Postgres" in r.out
    r = cli("search", "Postgres ledger", "--tag", "decision", "--rrf", "--db", db)
    assert "Postgres" in r.out and "RS256" not in r.out
    r = cli("search", "Postgres", "--tag", "nope", "--tier", "semantic", "--db", db)
    assert "No results" in r.out and "--tier semantic" in r.out

    r = cli("ask", "which database for the ledger", "--db", db)
    assert r.code == 0 and "ASK" in r.out and "Postgres" in r.out
    r = cli("ask", "anything", "--dreams", "--db", db)
    assert "No relevant memories" in r.out

    r = cli("recent", "--db", db)
    assert "RECENT" in r.out and "3 memories" in r.out
    r = cli("recent", "--tag", "decision", "--since", "1h", "--db", db)
    assert "1 memory" in r.out and "Postgres" in r.out
    r = cli("recent", "--since", "soon", "--all", "--db", db)
    assert "unrecognised --since" in r.err and r.code == 0

    r = cli("warmup", "--db", db)
    assert r.code == 0 and "WARMUP" in r.out
    r = cli("warmup", "--min-accessed", "99", "--db", db)
    assert "No memories meet" in r.out

    r = cli("recall", pg, "--db", db)
    assert r.code == 0 and pg in r.out and "Postgres for the ledger" in r.out
    assert "Postgres" in cli("recall", pg[:8], "--db", db).out          # a short id works too

    r = cli("update", pg, "Decided to use SQLite for the ledger service", "--db", db)
    assert r.code == 0 and "Memory updated" in r.out
    assert "SQLite for the ledger" in cli("recall", pg, "--db", db).out

    assert "pinned" in cli("pin", jwt, "--db", db).out
    assert "PINNED" in cli("recall", jwt, "--db", db).out
    assert "unpinned" in cli("unpin", jwt, "--db", db).out
    assert "PINNED" not in cli("recall", jwt, "--db", db).out

    r = cli("tags", "--db", db)
    assert r.code == 0 and "decision" in r.out and "auth" in r.out
    r = cli("tags", "--user-only", "--tier", "semantic", "--db", db)
    assert "decision" in r.out and "auth" not in r.out
    r = cli("tags", "--user-only", "--tier", "working", "--db", db)
    assert "No user tags found" in r.out


def test_export_then_import_into_a_fresh_db_keeps_the_count(cli, db, tmp_path):
    for text in ("alpha: the billing job runs nightly at two",
                 "beta: deploys go through the staging gate first",
                 "gamma: the search index is rebuilt every sunday"):
        cli("store", text, "--db", db)
    out = tmp_path / "dump.json"
    r = cli("export", "--db", db, "-o", out)
    assert r.code == 0 and "Exported 3 memories" in r.out
    assert len(json.loads(out.read_text())) == 3
    r = cli("export", "--db", db)
    assert len(json.loads(r.out)) == 3

    fresh = str(tmp_path / "fresh.db")
    r = cli("import", out, "--db", fresh)
    assert r.code == 0 and "3 imported" in r.out
    assert count(fresh) == count(db) == 3
    r = cli("import", out, "--db", fresh)                               # again: all near-dupes
    assert count(fresh) == 3 and "skipped" in r.out


def test_forget_asks_first_and_spares_pinned_memories(cli, db):
    keep = stored_id(cli("store", "kafka topic retention is seven days", "--db", db))
    cli("store", "kafka consumer lag alert fires above ten thousand", "--db", db)
    cli("store", "kafka broker disk is one terabyte", "--db", db)
    cli("pin", keep, "--db", db)

    r = cli("forget", "kafka", "--threshold", "0.0", "--db", db, answers=["n"])
    assert r.code == 0 and "Aborted" in r.out and count(db) == 3
    r = cli("forget", "kafka", "--threshold", "0.0", "--db", db)       # EOF on the prompt
    assert r.code == 0 and count(db) == 3
    r = cli("forget", "kafka", "--threshold", "0.0", "--yes", "--db", db)
    assert "Deleted" in r.out
    assert cli("recall", keep, "--db", db).code == 0                    # the pinned one is still there
    assert count(db) == 1
    r = cli("forget", "kafka", "--threshold", "1.01", "--db", db)
    assert "No memories match" in r.out


def test_delete_by_id_and_by_query(cli, db):
    a = stored_id(cli("store", "the payroll export runs on the first monday", "--db", db))
    cli("store", "grafana dashboards live in the ops folder", "--db", db)

    r = cli("delete", a, "--db", db, answers=["n"])
    assert "Cancelled" in r.out and count(db) == 2
    r = cli("delete", a, "--db", db)                                    # EOF on the prompt
    assert "Cancelled" in r.out and count(db) == 2
    r = cli("delete", a, "--db", db, answers=["y"])
    assert r.code == 0 and "Deleted" in r.out and count(db) == 1
    r = cli("delete", "--query", "grafana dashboards", "--yes", "--db", db)
    assert r.code == 0 and "score=" in r.out and count(db) == 0
    r = cli("delete", "--query", "anything", "--yes", "--db", db)
    assert r.code == 1 and "No memory matched" in r.err


def test_clear_refuses_without_yes(cli, db):
    cli("store", "one working note", "--tier", "working", "--db", db)
    cli("store", "one episodic note about something else", "--tier", "episodic", "--db", db)
    r = cli("clear", "--db", db, answers=["no"])
    assert r.code == 0 and "Aborted" in r.out and count(db) == 2
    r = cli("clear", "--db", db)                                        # EOF on the prompt
    assert r.code == 0 and "Aborted" in r.out and count(db) == 2
    r = cli("clear", "--tier", "working", "--yes", "--db", db)
    assert "Deleted 1" in r.out and count(db) == 1
    r = cli("clear", "--db", db, answers=["y"])
    assert count(db) == 0


def test_stats_and_status(cli, db):
    r = cli("stats", "--db", db)
    assert r.code == 0 and "STATS" in r.out and "No tagged memories" in r.out
    cli("store", "tagged for the stats page", "--tag", "ops", "--db", db)
    r = cli("stats", "--agent", "nobody", "--health", "--db", db)
    assert r.code == 0 and "ops" in r.out
    r = cli("status", "--db", db)
    assert r.code == 0 and "deprecated" in r.out


def test_stats_with_many_old_memories(cli, db):
    """Bug: the '> 4 weeks' hint read buckets['>  4 weeks'] (two spaces) and raised KeyError."""
    from total_recall.store import MemoryStore
    with MemoryStore(db) as s:                       # random words: nothing for the near-dupe check to merge
        for _ in range(60):
            s.store(" ".join(uuid.uuid4().hex for _ in range(6)), tier="semantic")
    assert count(db) > 50
    age(db, 60)
    r = cli("stats", "--db", db)
    assert r.code == 0 and "older than 4 weeks" in r.out


def test_store_file_and_directory(cli, db, tmp_path):
    src = tmp_path / "proj"
    src.mkdir()
    (src / "a.py").write_text("def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n")
    (src / "notes.md").write_text("# Notes\n\nThe ledger closes at midnight UTC.\n")
    r = cli("store-file", src / "notes.md", "--db", db)
    assert r.code == 0 and "STORE-FILE" in r.out and "Stored" in r.out
    (src / "big.py").write_text("x = 1\n" * 400)
    r = cli("store-file", src, "--ext", ".py", "--max-file-bytes", "1000", "--db", db)
    # Bug: the directory branch iterated store_directory()'s {"stored", "skipped"} keys as if they were files.
    assert r.code == 0 and "Ingested 1 files" in r.out and "+ a.py" in r.out
    assert "big.py  (file too large)" in r.out
    r = cli("store", str(src / "a.py"), "--db", db)                      # a path given to store is ingested
    assert "STORE-FILE" in r.out


@pytest.mark.parametrize("argv, needle", [
    (("recall", "00000000-dead-beef-0000-000000000000"), "Memory not found"),
    (("update", "00000000-dead-beef-0000-000000000000", "x"), "Memory not found"),
    (("pin", "00000000-dead-beef-0000-000000000000"), "Memory not found"),
    (("unpin", "00000000-dead-beef-0000-000000000000"), "Memory not found"),
    (("delete", "00000000-dead-beef-0000-000000000000", "--yes"), "Not found"),
    (("store-file", "/no/such/file.txt"), "Not a file or directory"),
    (("import", "/no/such/dump.json"), "File not found"),
    (("live-sync", "/no/such/dir"), "Path not found"),
    (("boot", "/no/such/dir"), "Path not found"),
])
def test_unknown_ids_and_missing_files_exit_1(cli, db, argv, needle):
    r = cli(*argv, "--db", db)
    assert r.code == 1 and needle in r.text


def test_import_of_a_bad_file_and_store_of_nothing(cli, db, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    r = cli("import", bad, "--db", db)
    assert r.code == 1 and "Could not parse" in r.err
    r = cli("store", "--db", db, stdin="   ")
    assert r.code == 1 and "no text provided" in r.err


# ── maintenance: find-dupes, reset-counts, sleep, consolidate, decay, prune ──

def test_find_dupes_and_reset_counts(cli, db):
    for t in ("the build cache lives on the shared nfs volume",
              "rotate the api keys every ninety days"):
        cli("store", t, "--db", db)
    r = cli("find-dupes", "--db", db)
    assert r.code == 0 and "FIND-DUPES" in r.out
    r = cli("find-dupes", "--threshold", "0.0", "--delete", "--db", db, answers=["n"])
    assert r.code == 0 and count(db) == 2
    r = cli("find-dupes", "--threshold", "0.0", "--delete", "--yes", "--db", db)
    assert r.code == 0

    with sqlite3.connect(db) as c:
        c.execute("UPDATE memories SET access_count = 5")
    r = cli("reset-counts", "--db", db, answers=["n"])
    assert "Aborted" in r.out
    r = cli("reset-counts", "--yes", "--db", db)
    assert "Reset" in r.out
    assert count(db, "WHERE access_count > 0") == 0


def test_sleep_promotes_and_decay_evicts(cli, db):
    for t in ("episodic one: the flaky test is in the payments suite",
              "episodic two: the on-call rota changes on thursdays"):
        cli("store", t, "--tier", "episodic", "--db", db)
    with sqlite3.connect(db) as c:
        c.execute("UPDATE memories SET access_count = 4")
    r = cli("sleep", "--db", db)
    assert r.code == 0 and "promoted" in r.out
    assert count(db, "WHERE tier='semantic'") >= 1
    r = cli("sleep", "--db", db)
    assert "Nothing to do" in r.out

    # Bug: decay deleted first and asked "Evict N memories?" afterwards, so "n" deleted too.
    cli("store", "stale working scratch about an old branch", "--tier", "working", "--db", db)
    with sqlite3.connect(db) as c:
        c.execute("UPDATE memories SET access_count = 0")
    age(db, 400, "WHERE tier='working'")
    before = count(db)
    r = cli("decay", "--dry-run", "--db", db)
    assert "Would evict" in r.out and count(db) == before
    r = cli("decay", "--db", db, answers=["n"])
    assert "Aborted" in r.out and count(db) == before
    r = cli("decay", "--db", db, answers=["yes"])
    assert "Evicted" in r.out and count(db) < before
    assert "Nothing stale" in cli("decay", "--db", db).out


def test_consolidate_and_consolidate_llm_without_a_model(cli, db):
    cli("store", "the nightly etl loads the orders table", "--tier", "episodic", "--db", db)
    r = cli("consolidate", "--db", db)
    assert r.code == 0 and "CONSOLIDATE" in r.out
    r = cli("consolidate-llm", "--db", db)
    assert r.code == 0 and "Specify --model" in r.out
    r = cli("consolidate-llm", "--dry-run", "--threshold", "0.99", "--db", db)
    assert r.code == 0 and "No clusters found" in r.out


def test_prune_subcommands(cli, db):
    cli("store", "prune me: a working note", "--tier", "working", "--db", db)
    cli("store", "prune me too: an episodic note about logs", "--tier", "episodic", "--db", db)
    assert cli("prune", "sleep", "--db", db).code == 0
    assert "CONSOLIDATE" in cli("prune", "consolidate", "--db", db).out
    assert "DRY RUN" in cli("prune", "decay", "--dry-run", "--db", db).out
    assert "Reset" in cli("prune", "reset", "--yes", "--db", db).out
    before = count(db)
    r = cli("prune", "clear", "--tier", "working", "--yes", "--db", db)
    assert "Deleted 1" in r.out and count(db) == before - 1


def test_prune_consolidate_with_an_llm_model(cli, db):
    """Bug: prune consolidate --llm passed model= to _cmd_consolidate_llm (TypeError)."""
    cli("store", "a lonely episodic memory", "--tier", "episodic", "--db", db)
    r = cli("prune", "consolidate", "--llm", "llama3", "--dry-run", "--threshold", "0.99", "--db", db)
    assert r.code == 0 and "CONSOLIDATE-LLM" in r.out and "No clusters found" in r.out


def test_bare_prune_dry_run_writes_nothing(cli, db):
    """Bug: bare `prune --dry-run` said 'no changes will be written', then ran sleep + consolidate."""
    for t in ("dup: the release train leaves on tuesday",
              "dup: the release train leaves on tuesday!"):
        cli("store", t, "--tier", "episodic", "--db", db)
    with sqlite3.connect(db) as c:
        c.execute("UPDATE memories SET access_count = 9")
    snapshot = sorted(sqlite3.connect(db).execute("SELECT id, tier FROM memories").fetchall())
    r = cli("prune", "--dry-run", "--db", db)
    assert r.code == 0 and "prune complete" in r.out
    assert sorted(sqlite3.connect(db).execute("SELECT id, tier FROM memories").fetchall()) == snapshot
    r = cli("prune", "--db", db, answers=["n"])                          # the real thing promotes
    assert "prune complete" in r.out and count(db, "WHERE tier='semantic'") >= 1


def test_parent_db_and_dry_run_flags_reach_the_subcommand(cli, db, tmp_path):
    """Bug: a sub-subcommand's own --db/--dry-run default overwrote the parent's, so
    `prune --db X clear` cleared the DEFAULT database and `prune --dry-run decay` deleted."""
    default = tmp_path / "default.db"
    cli("store", "precious note in the default db", "--db", default)
    cli("store", "note in the named db", "--tier", "working", "--db", db)
    age(db, 400)
    r = cli("prune", "--dry-run", "--db", db, "decay")
    assert "DRY RUN" in r.out and count(db) == 1
    cli("prune", "--db", db, "clear", "--yes")
    assert count(db) == 0 and count(str(default)) == 1
    cli("dream", "--db", db, "prompt", "remember", "this", "prompt")
    assert count(db) == 1 and count(str(default)) == 1


# ── 3. the backlog: task ─────────────────────────────────────────────────────

def _task_id(res: Result) -> str:
    m = re.search(r"Task added\s+([0-9a-f]{8})", res.out)
    assert m, res.out
    return m.group(1)


def test_task_lifecycle(cli, db):
    """Uses the 8-character ids add/list print. Bug: done/reject/update/rm wanted the full id,
    which the CLI never shows."""
    assert "No tasks in backlog" in cli("task", "--db", db, "list").out
    a = _task_id(cli("task", "--db", db, "add", "Draft the connection pool", "-p", "1",
                     "-d", "Use the v2 driver; " + "keep it small. " * 10))
    b = _task_id(cli("task", "--db", db, "add", "Refactor auth", "-p", "1"))
    c = _task_id(cli("task", "--db", db, "add", "Write the runbook"))

    r = cli("task", "--db", db, "list")
    assert r.code == 0 and "TASK BACKLOG" in r.out and "Draft the connection pool" in r.out
    assert "P1" in r.out and "P10" in r.out and "dream --once --backlog" in r.out
    assert "Refactor auth" in cli("task", "--db", db, "list", "--status", "todo").out

    assert "Task updated" in cli("task", "--db", db, "update", a, "--status", "needs-review",
                                 "-p", "2", "-d", "new spec").out
    r = cli("task", "--db", db, "list")
    assert "Dream branches ready to review" in r.out
    assert "Task marked done" in cli("task", "--db", db, "done", b).out
    assert "Task rejected" in cli("task", "--db", db, "reject", c, "--reason", "out of scope").out
    assert "[task-rejected] Write the runbook" in cli("recent", "--db", db).out

    from total_recall.store import MemoryStore
    with MemoryStore(db) as s:
        status = {t["title"]: t["status"] for t in s.list_tasks()}
    assert status == {"Draft the connection pool": "needs-review", "Refactor auth": "done",
                      "Write the runbook": "rejected"}
    assert "done" in cli("task", "--db", db, "list", "--status", "done").out

    assert "Aborted" in cli("task", "--db", db, "rm", a, answers=["n"]).out
    assert "Task deleted" in cli("task", "--db", db, "rm", a, answers=["y"]).out
    assert "Task deleted" in cli("task", "--db", db, "rm", b, "--yes").out
    assert "Usage: total-recall task" in cli("task", "--db", db).out


def test_task_priority_zero_is_a_message_not_a_traceback(cli, db):
    """Bug: -p 0 (the help said "lower = sooner") reached task_ops' ValueError as a traceback."""
    r = cli("task", "--db", db, "add", "urgent", "-p", "0")
    assert r.code == 1 and "priority starts at 1" in r.err
    t = _task_id(cli("task", "--db", db, "add", "fine"))
    r = cli("task", "--db", db, "update", t, "-p", "0")
    assert r.code == 1 and "priority starts at 1" in r.err


@pytest.mark.parametrize("sub", [("done",), ("reject",), ("update", "--priority", "1"), ("rm", "--yes")])
def test_task_unknown_id_exits_1(cli, db, sub):
    """Bug: an unknown task id printed 'Task not found' and exited 0."""
    cli("task", "--db", db, "add", "something real")
    r = cli("task", "--db", db, sub[0], "deadbeefcafe", *sub[1:])
    assert r.code == 1 and "Task not found" in r.err


# ── dream, vision, intent, secret (no LLM anywhere) ──────────────────────────

def test_dream_once_sleep_and_rem_without_an_llm(cli, db, tmp_path):
    cli("store", "an episodic memory for the dream cycle", "--tier", "episodic", "--db", db)
    r = cli("dream", "--db", db, "--once", "--mode", "sleep", "--repo", tmp_path)
    assert r.code == 0 and "Sleep cycle complete" in r.out and "backlog=off (no LLM key)" in r.out
    r = cli("dream", "--db", db, "--once", "--repo", tmp_path / "not-a-repo")
    assert r.code == 0 and "DREAM ENGINE" in r.out
    r = cli("dream", "--db", db, "--once", "--mode", "sleep", "--no-backlog")
    assert "backlog=disabled" in r.out


def test_dream_daemon_stops_cleanly_and_marks_its_status_file(cli, db, monkeypatch, tmp_path):
    def _interrupt(_s):
        raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", _interrupt)
    r = cli("dream", "--db", db, "--mode", "sleep", "--idle", "1")
    assert r.code == 0 and "Dream scheduler stopped" in r.out
    status = json.loads((tmp_path / "mem_dream_status.json").read_text())
    assert status["running"] is False and status["state"] == "stopped"


def test_dream_report_log_and_prompt(cli, db):
    r = cli("dream", "--db", db, "prompt", "how", "do", "I", "rotate", "keys", "--session", "s1")
    assert r.code == 0 and "Logged prompt" in r.out
    r = cli("dream", "--db", db, "report", "--hours", "1")
    assert r.code == 0 and "MORNING REPORT" in r.out

    assert "No dream events" in cli("dream", "--db", db, "log", "show").out
    from total_recall.store import MemoryStore
    with MemoryStore(db) as s:
        s.write_dream_event(event_type="sleep_cycle", promoted=2, compacted=1)
        s.write_dream_event(event_type="backlog_run", analyzed=1, detail={"items": ["a card"]})
    r = cli("dream", "--db", db, "log", "show", "--days", "1")
    assert "sleep_cycle" in r.out and "promoted 2" in r.out and "a card" in r.out
    r = cli("dream", "--db", db, "log", "stats")
    assert "Total events" in r.out and "2" in r.out
    r = cli("dream", "--db", db, "log", "interpret")
    assert "No LLM configured" in r.out
    r = cli("dream", "--db", db, "log")                                 # bare `log` means show
    assert "sleep_cycle" in r.out


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                 "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}.items():
        monkeypatch.setenv(k, v)
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    (r / "a.txt").write_text("a\n")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "init")
    for branch in ("dream/one", "dream/two"):
        _git(r, "checkout", "-qb", branch)
        (r / f"{branch[6:]}.txt").write_text("x\n")
        _git(r, "add", ".")
        _git(r, "commit", "-qm", branch)
        _git(r, "checkout", "-q", "-")
    return r


def test_dream_approve_and_reject_on_a_real_repo(cli, db, repo):
    r = cli("dream", "--db", db, "approve", "dream/one", "--repo", repo)
    assert r.code == 0 and "Merged and deleted dream/one" in r.out
    assert (repo / "one.txt").exists()
    r = cli("dream", "--db", db, "reject", "dream/two", "--repo", repo, "--reason", "too big")
    assert r.code == 0 and "Deleted dream/two" in r.out and "Rejection recorded" in r.out
    branches = subprocess.run(["git", "branch"], cwd=repo, capture_output=True, text=True).stdout
    assert "dream/" not in branches
    assert count(db) == 2                                               # one approval, one rejection note


def test_dream_approve_of_a_missing_branch_exits_1(cli, db, repo):
    """Bug: a failed merge printed '✗ git operation failed' and exited 0."""
    r = cli("dream", "--db", db, "approve", "feature/nope", "--repo", repo)
    assert r.code == 1 and "does not start with 'dream/'" in r.out and "git operation failed" in r.err


@pytest.mark.xfail(strict=True, raises=AttributeError,
                   reason="dead: `dream backlog` / `backlog-run` call backlog_runner.run(args), but "
                          "tools/backlog_runner.py only has main(argv) with different flags")
def test_dream_backlog_dry_run(cli, db, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["total-recall", "dream", "--db", db, "backlog", "--dry-run"])
    tr_main.main()


def test_vision_set_show_history_check_tasks(cli, db, tmp_path):
    assert "vision subcommands" in cli("vision", "--db", db).out
    r = cli("vision", "--db", db, "set", "--text", "Build the best ledger.\nFast and boring.")
    assert r.code == 0 and "Vision stored" in r.out
    f = tmp_path / "VISION.md"
    f.write_text("# Vision\n\nA ledger that never loses a cent.\n")
    assert "Vision stored" in cli("vision", "--db", db, "set", f).out
    assert "never loses a cent" in cli("vision", "--db", db, "show").out
    assert cli("vision", "--db", db, "history").code == 0
    assert "Provide a file path" in cli("vision", "--db", db, "set").out
    r = cli("vision", "--db", db, "check", "Make the ledger faster", "--repo", tmp_path)
    assert r.code == 0 and "VISION CHECK" in r.out and "ALIGNED" in r.out
    r = cli("vision", "--db", db, "tasks", "--dry-run")
    assert r.code == 0 and "No LLM configured" in r.out
    r = cli("vision", "--db", db, "dream", "--once", "--mode", "sleep", "--repo", tmp_path)
    assert r.code == 0 and "VISION DREAM ENGINE" in r.out and "Sleep cycle complete" in r.out


def test_vision_set_of_a_missing_file_exits_1(cli, db):
    """Bug: `vision set missing.md` printed 'Cannot read' and exited 0."""
    r = cli("vision", "--db", db, "set", "/no/such/VISION.md")
    assert r.code == 1 and "Cannot read" in r.err


def test_intent_without_an_llm(cli, db):
    assert "intent subcommands" in cli("intent", "--db", db).out
    r = cli("intent", "--db", db, "show")
    assert r.code == 0 and "LATENT INTENT PROFILE" in r.out
    r = cli("intent", "--db", db, "update", "--dry-run")
    assert "No LLM configured" in r.out
    assert "No vision found" in cli("intent", "--db", db, "diff").out
    cli("vision", "--db", db, "set", "--text", "the vision")
    assert "No latent intent found" in cli("intent", "--db", db, "diff").out


def test_secret_set_get_list_delete(cli, tmp_path):
    pytest.importorskip("cryptography")
    assert "Subcommands" in cli("secret").out
    assert "No secrets stored" in cli("secret", "list").out
    r = cli("secret", "set", "demo_token", "abcdefghijkl")
    assert r.code == 0 and "DEMO_TOKEN stored" in r.out
    assert (tmp_path / "secrets.enc").exists()
    assert cli("secret", "get", "demo_token").out.strip() == "abcdefghijkl"
    r = cli("secret", "list")
    assert "DEMO_TOKEN" in r.out and "12 characters" in r.out and "abcd" not in r.out   # nothing of the value, its length only
    assert "deleted" in cli("secret", "delete", "demo_token").out
    assert cli("secret", "get", "demo_token").code == 1
    assert cli("secret", "delete", "demo_token").code == 1


# ── 4. commands that start servers: nothing listens, arguments are checked ───

@pytest.fixture
def served(monkeypatch):
    calls: list[dict] = []
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: calls.append({"app": app, **kw}))
    return calls


def test_explore_binds_localhost_by_default(cli, db, served):
    cli("store", "something to explore", "--db", db)
    r = cli("explore", "--db", db)
    assert r.code == 0 and "THE BOARD AND THE INBOX" in r.out and "http://localhost:7331/board" in r.out
    [call] = served
    assert (call["host"], call["port"]) == ("127.0.0.1", 7331)
    r = cli("explore", "--db", db, "--host", "0.0.0.0", "--port", "9123", "--force")
    assert (served[-1]["host"], served[-1]["port"]) == ("0.0.0.0", 9123)


def test_explore_of_a_missing_db_creates_it_after_waiting_for_the_hive(cli, tmp_path, served, monkeypatch):
    """`hive start --db X &` then `explore --db X` failed with "Database not found": the Hive makes the file a moment later."""
    monkeypatch.setattr(tr_main, "_DB_WAIT", 0.3)
    db = tmp_path / "new" / "team.db"
    r = cli("explore", "--db", db)
    assert r.code == 0 and "waiting up to 10 s for the Hive" in r.out and "Created" in r.out and served
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0          # the schema the Hive would make


def test_explore_waits_for_the_hive_to_make_the_database(tmp_path, monkeypatch):
    import threading

    from total_recall import migrate
    db = tmp_path / "team.db"

    def hive_starts():
        time.sleep(0.4)
        conn = sqlite3.connect(db)
        migrate.migrate(conn)
        conn.close()

    t = threading.Thread(target=hive_starts)
    t.start()
    assert tr_main._db_ready(str(db), wait=5) == "waited"
    t.join()
    assert tr_main._db_ready(str(db), wait=5) == "ready"                           # there already: opened at once


def test_explore_of_a_database_it_cannot_create_exits_1(cli, served, monkeypatch):
    monkeypatch.setattr(tr_main, "_DB_WAIT", 0.1)
    r = cli("explore", "--db", "/proc/no-such-place/team.db")
    assert r.code == 1 and "Cannot open or create the database" in r.out and not served


def test_short_help_is_the_backlog_and_memory_help_is_everything(cli):
    r = cli("--help")
    assert r.code == 0 and "usage: total-recall <command>" in r.out
    for needed in ("demo", "hive start", "explore", "join", "doctor", "server-check", "mcp --work", "total-recall memory --help"):
        assert needed in r.out
    for memory in ("prune", "Ebbinghaus", "intent", "TOTAL_RECALL_TEMPORAL", "live-sync"):
        assert memory not in r.out
    assert len(r.out.splitlines()) < 30
    full = cli("memory", "--help")
    assert full.code == 0 and "prune decay" in full.out and "usage: total-recall" in full.out
    assert cli("memory").out == full.out


def test_memory_commands_keep_their_names_and_work_under_memory_too(cli, db):
    assert cli("store", "kept by its old name", "--db", db).code == 0
    assert cli("memory", "store", "and under memory", "--db", db).code == 0
    assert count(db) == 2


def test_explore_help_is_about_the_board(cli):
    r = cli("explore", "--help")
    assert r.code == 0 and "the board and the inbox" in r.out and "Ramanujan" not in r.out and "Memory Explorer" not in r.out


def test_demo_seeds_once_and_serves_on_localhost(cli, tmp_path, served):
    demo_db = tmp_path / "demo" / "demo.db"
    r = cli("demo", "--db", demo_db, "--no-browser")
    assert r.code == 0 and "made-up startup backlog" in r.out
    assert served[-1]["host"] == "127.0.0.1" and served[-1]["port"] == 7331
    with sqlite3.connect(demo_db) as c:
        projects = {json.loads(m)["project"] for (m,) in c.execute("SELECT metadata_json FROM tasks")}
        n = c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
    assert projects == {"web-app", "api"} and n > 0

    with sqlite3.connect(demo_db) as c:
        c.execute("DELETE FROM tasks WHERE rowid = (SELECT MIN(rowid) FROM tasks)")
    cli("demo", "--db", demo_db, "--no-browser")                         # not re-seeded
    with sqlite3.connect(demo_db) as c:
        assert c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == n - 1
    cli("demo", "--db", demo_db, "--no-browser", "--fresh")              # re-seeded
    with sqlite3.connect(demo_db) as c:
        assert c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == n


def test_demo_default_db_lives_under_home(cli, tmp_path, served):
    r = cli("demo", "--no-browser", "--host", "box.local")
    assert "http://box.local:7331/board" in r.out
    assert (tmp_path / "home" / ".local" / "share" / "total-recall" / "demo.db").exists()


@pytest.fixture
def hive_app(monkeypatch):
    made: list[str] = []
    import total_recall.hive_server as hs

    def _make(db_path, secret=""):
        made.append(db_path)
        return object()

    monkeypatch.setattr(hs, "make_hive_app", _make)
    return made


def test_hive_start_binds_localhost_unless_told(cli, db, served, hive_app):
    """Bug: `hive start` bound 0.0.0.0 by default, with auth off unless HIVE_SECRET is set."""
    r = cli("hive", "start", "--db", db, "--no-browser")
    assert r.code == 0 and "T H E   H I V E" in r.out and "disabled" in r.out
    assert "BOARD" in r.out and "/board" in r.out and "← open this" in r.out and "live-sync" not in r.out and "/mcp/sse" not in r.out
    assert (served[-1]["host"], served[-1]["port"]) == ("127.0.0.1", 8000)
    assert hive_app[-1] == str(Path(db).resolve())
    cli("hive", "start", "--db", db, "--host", "0.0.0.0", "--port", "8123", "--secret", "s3", "--no-browser")
    assert (served[-1]["host"], served[-1]["port"]) == ("0.0.0.0", 8123)
    r = cli("hive-server", "--db", db, "--no-browser", "--log-level", "warning")
    assert "deprecated" in r.out and served[-1]["host"] == "127.0.0.1"
    assert served[-1]["log_level"] == "warning"


def test_hive_start_in_a_missing_directory_exits_1(cli, served, hive_app):
    r = cli("hive", "start", "--db", "/no/such/dir/team.db", "--no-browser")
    assert r.code == 1 and "Database directory not found" in r.err and not served


def test_hive_without_a_subcommand_prints_help(cli):
    r = cli("hive")
    assert r.code == 0 and "hive start" in r.out


@pytest.fixture
def hive_http(monkeypatch):
    import httpx
    seen: list[str] = []
    real = httpx.Client
    state = {"down": False}

    def handler(request):
        seen.append(str(request.url))
        if state["down"]:
            raise httpx.ConnectError("refused", request=request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(200, json={"semantic": {"count": 3}, "episodic": {"count": 2}})

    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return seen, state


def test_hive_status(cli, hive_http):
    seen, state = hive_http
    r = cli("hive", "status")
    assert r.code == 0 and "online" in r.out and "5 total" in r.out
    assert seen[0] == "http://127.0.0.1:8000/health"
    r = cli("hive-status", "--url", "http://hive.example:9000/")
    assert "deprecated" in r.out and seen[-1] == "http://hive.example:9000/api/stats"
    state["down"] = True
    r = cli("hive", "status")
    assert r.code == 1 and "Cannot reach" in r.out


def test_serve_and_no_command_run_the_mcp_stdio_server(cli, monkeypatch):
    ran: list[int] = []

    async def _fake():
        ran.append(1)

    stub = types.ModuleType("total_recall.server")
    stub.run_server = _fake
    monkeypatch.setitem(sys.modules, "total_recall.server", stub)
    monkeypatch.setattr(total_recall, "server", stub, raising=False)
    assert cli("serve").code == 0
    assert cli().code == 0
    assert ran == [1, 1]


MCP_MAJOR = int(importlib.metadata.version("mcp").split(".")[0])


@pytest.mark.xfail(MCP_MAJOR >= 2, raises=AttributeError, strict=True,
                   reason="broken: pyproject allows mcp>=1.0, mcp 2.x has no Server.list_tools(), so "
                          "`total-recall serve` (and bare `total-recall`) die on import; pin mcp<2")
def test_the_mcp_stdio_server_module_imports():
    import total_recall.server as srv
    assert callable(srv.run_server)


def test_mcp_work_list(cli):
    r = cli("mcp", "--work", "--list")
    assert r.code == 0 and len(r.out.split()) >= 3


class _Proc:
    pid = 4242

    def __init__(self, cmd, **kw):
        self.cmd = cmd
        self.terminated = False

    def wait(self):
        return 0

    def terminate(self):
        self.terminated = True


@pytest.fixture
def spawned(monkeypatch):
    procs: list[_Proc] = []

    def _popen(cmd, **kw):
        procs.append(_Proc(cmd, **kw))
        return procs[-1]

    monkeypatch.setattr(tr_main.subprocess, "Popen", _popen)
    monkeypatch.setattr(tr_main.time, "sleep", lambda s: None)
    return procs


def test_boot_starts_live_sync_and_explorer_on_localhost(cli, db, tmp_path, spawned, monkeypatch):
    explored: list[tuple] = []
    monkeypatch.setattr(tr_main, "_cmd_explore", lambda *a, **k: explored.append((a, k)))
    r = cli("boot", tmp_path, "--db", db, "--no-map")
    assert r.code == 0 and "B O O T" in r.out and "http://127.0.0.1:7331" in r.out
    [sync] = spawned
    assert sync.cmd[1:3] == ["-m", "total_recall.live_sync"] and db in sync.cmd and "--quiet" in sync.cmd
    assert sync.terminated
    (args, kw), = explored
    assert args == (db, 7331, "127.0.0.1", False) and kw == {"no_browser": True}


def test_boot_dream_and_index_only(cli, db, tmp_path, spawned, monkeypatch):
    monkeypatch.setattr(tr_main, "_cmd_explore", lambda *a, **k: None)
    monkeypatch.setenv("TOTAL_RECALL_REPO_MAP", "on")
    r = cli("boot", tmp_path, "--db", db, "--no-explore", "--dream", "--idle", "5", "--verbose-sync")
    assert r.code == 0 and "EXPLORER" in r.out and "disabled" in r.out
    sync, dream = spawned
    assert "--quiet" not in sync.cmd
    assert dream.cmd[3:] == ["dream", "--db", db, "--idle", "5.0"]      # no key: no --backlog
    assert sync.terminated and dream.terminated
    cli("boot", tmp_path, "--db", db, "--no-explore", "--no-map", "--dream", "--backlog")
    assert spawned[-1].cmd[-1] == "--backlog"


@pytest.mark.parametrize("strategy, sent", [("functions", "functions"), ("lines", "lines"), ("file", "file"),
                                             ("fixed", "lines"), ("sentences", "lines")])
def test_every_boot_strategy_is_one_live_sync_accepts(cli, db, tmp_path, spawned, monkeypatch, strategy, sent):
    """Bug: boot/live-sync offered --strategy fixed|sentences, which live_sync rejects (the child
    died on a usage error while boot carried on). They are now aliases for lines, with a note."""
    monkeypatch.setattr(tr_main, "_cmd_explore", lambda *a, **k: None)
    r = cli("boot", tmp_path, "--db", db, "--no-map", "--strategy", strategy)
    assert ("not a live-sync strategy" in r.err) == (strategy != sent)
    cmd = spawned[0].cmd

    class _Parsed(Exception):
        pass

    real = argparse.ArgumentParser.parse_args

    def _parse(self, args=None, namespace=None):
        raise _Parsed(real(self, args, namespace))

    from total_recall import live_sync
    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", _parse)
    monkeypatch.setattr(sys, "argv", ["live_sync", *cmd[3:]])
    with pytest.raises(_Parsed) as got:
        live_sync._cli()
    assert got.value.args[0].strategy == sent


def test_live_sync_runs_the_daemon_in_the_foreground(cli, db, tmp_path, spawned):
    r = cli("live-sync", tmp_path, "--db", db, "--quiet", "--no-initial", "--exts", ".py")
    assert r.code == 0 and "L I V E   S Y N C" in r.out
    [proc] = spawned
    assert proc.cmd[-2:] == ["--quiet", "--no-initial"] and ".py" in proc.cmd and proc.terminated


def _wizard(cli, monkeypatch, tmp_path, answers):
    runs: list[list[str]] = []

    def _run(cmd, **kw):
        runs.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", _run)
    return cli("init", answers=answers), runs


def test_init_writes_config_under_home(cli, monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".config" / "Code" / "User").mkdir(parents=True)
    r, runs = _wizard(cli, monkeypatch, tmp_path, ["notes", str(tmp_path / "w.db"), "both"])
    assert r.code == 0 and "Setup complete" in r.out
    cfg = json.loads((home / ".total_recall_config.json").read_text())
    assert cfg == {"version": 1, "db_path": str(tmp_path / "w.db"), "project_type": "notes", "mcp_target": "both"}
    mcp = json.loads((home / ".config" / "Code" / "User" / "mcp.json").read_text())
    assert mcp["servers"]["total-recall"]["env"]["TOTAL_RECALL_DB"] == str(tmp_path / "w.db")
    assert "Claude Desktop config not found" in r.out
    assert runs and runs[0][-1] == "--no-explore"
    r, _ = _wizard(cli, monkeypatch, tmp_path, [])                     # EOF on the first question
    assert r.code == 0 and "Setup complete" not in r.out


@pytest.mark.xfail(strict=True, reason="broken: init's indexing step runs `boot . --no-explore`, which waits "
                                       "on the live-sync watcher forever, so the wizard never finishes")
def test_init_indexing_step_terminates(cli, monkeypatch, tmp_path):
    _, runs = _wizard(cli, monkeypatch, tmp_path, ["code", "", "skip"])
    assert runs[0][3] != "boot"


# ── deprecated aliases still work and say so ────────────────────────────────

@pytest.mark.parametrize("argv, needle", [
    (("morning-report", "--hours", "2", "--db"), "MORNING REPORT"),
    (("dream-log", "--db"), "Dream Log"),                 # --db before the sub-subcommand
    (("log-prompt", "a", "prompt", "--db"), "Logged prompt"),
])
def test_deprecated_aliases_point_at_the_new_command(cli, db, argv, needle):
    extra = ("stats",) if argv[0] == "dream-log" else ()
    r = cli(*argv, db, *extra)
    assert r.code == 0 and "deprecated" in r.out and needle in r.out


def test_deprecated_approve_and_reject(cli, db, repo):
    r = cli("approve", "dream/one", "--repo", repo, "--db", db)
    assert r.code == 0 and "deprecated" in r.out and "Merged" in r.out
    r = cli("reject", "dream/two", "--repo", repo, "--db", db)
    assert r.code == 0 and "deprecated" in r.out and "Deleted dream/two" in r.out
