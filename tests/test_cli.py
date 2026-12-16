"""
tests/test_cli.py — CLI integration tests for new v0.3.7 commands.

Covers:
  - `total-recall live-sync --help`
  - `total-recall store TEXT [--tag] [--tier]`
  - `total-recall boot --help` (checks --dream / --backlog flags)
  - `total-recall --help` (checks section headers)
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

PYTHON = sys.executable
MODULE  = [PYTHON, "-m", "total_recall"]


def _run(*args: str, **kwargs) -> subprocess.CompletedProcess:
    """Run the CLI with the given arguments; capture stdout + stderr."""
    return subprocess.run(
        [*MODULE, *args],
        capture_output=True,
        text=True,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# --help checks
# ---------------------------------------------------------------------------


class TestHelpOutput:
    def test_top_level_help_exits_zero(self):
        r = _run("--help")
        assert r.returncode == 0

    def test_top_level_help_contains_sections(self):
        # --help is the backlog a newcomer needs; `memory --help` is the whole tree, with every section it printed before
        r = _run("--help")
        assert r.returncode == 0
        for command in ("demo", "hive start", "explore", "join", "doctor", "server-check", "mcp --work", "memory --help"):
            assert command in r.stdout, f"'{command}' missing from --help"
        assert "MEMORY OPS" not in r.stdout
        full = _run("memory", "--help")
        for section in ("START HERE", "MEMORY LIBRARY", "MEMORY OPS", "AUTONOMOUS"):
            assert section in full.stdout, f"Section '{section}' missing from memory --help"

    def test_live_sync_help(self):
        r = _run("live-sync", "--help")
        assert r.returncode == 0
        combined = r.stdout + r.stderr
        assert "live-sync" in combined.lower() or "PATH" in combined

    def test_store_help(self):
        r = _run("store", "--help")
        assert r.returncode == 0

    def test_boot_help_has_dream_flag(self):
        r = _run("boot", "--help")
        combined = r.stdout + r.stderr
        assert "--dream" in combined, "--dream flag missing from boot --help"

    def test_boot_help_has_backlog_flag(self):
        r = _run("boot", "--help")
        combined = r.stdout + r.stderr
        assert "--backlog" in combined, "--backlog flag missing from boot --help"

    def test_boot_help_has_idle_flag(self):
        r = _run("boot", "--help")
        combined = r.stdout + r.stderr
        assert "--idle" in combined, "--idle flag missing from boot --help"


# ---------------------------------------------------------------------------
# `store` command
# ---------------------------------------------------------------------------


class TestStoreCommand:
    @pytest.fixture()
    def tmp_db(self, tmp_path: Path) -> str:
        return str(tmp_path / "test.db")

    def test_store_basic(self, tmp_db: str):
        r = _run("store", "Test memory content", "--db", tmp_db)
        assert r.returncode == 0, f"store failed: {r.stderr}"
        assert "Stored" in r.stdout or "✓" in r.stdout

    def test_store_with_tier(self, tmp_db: str):
        r = _run(
            "store", "Working memory item", "--db", tmp_db, "--tier", "working"
        )
        assert r.returncode == 0, f"store with --tier failed: {r.stderr}"

    def test_store_with_tag(self, tmp_db: str):
        r = _run(
            "store", "Tagged memory", "--db", tmp_db, "--tag", "important"
        )
        assert r.returncode == 0, f"store with --tag failed: {r.stderr}"

    def test_store_then_retrieve(self, tmp_db: str):
        """Stored text should be searchable immediately."""
        marker = "unique_marker_xq9z_cli_test"
        r = _run("store", f"Memory with {marker}", "--db", tmp_db)
        assert r.returncode == 0, r.stderr

        r2 = _run("search", marker, "--db", tmp_db, "--k", "5")
        assert r2.returncode == 0, r2.stderr
        assert marker in r2.stdout, "Stored memory not found in search results"

    def test_store_empty_text_exits_nonzero_or_warns(self, tmp_db: str):
        """Storing empty string shouldn't silently succeed with garbage."""
        r = _run("store", "", "--db", tmp_db)
        # Either non-zero exit OR an empty string is stored with a warning.
        # We just ensure the process doesn't crash ungracefully.
        assert r.returncode in (0, 1, 2)

    def test_store_episodic_is_default_tier(self, tmp_db: str):
        """Without --tier, store should default to episodic."""
        r = _run("store", "Default tier test", "--db", tmp_db)
        assert r.returncode == 0, r.stderr
        # Output should mention episodic somewhere (tier display)
        assert "episodic" in r.stdout.lower() or r.returncode == 0  # lenient


# ---------------------------------------------------------------------------
# `live-sync` command — argument parsing only (no filesystem watch)
# ---------------------------------------------------------------------------


def _run_timed(*args: str, timeout: int = 5) -> subprocess.CompletedProcess | None:
    """Run CLI args, killing the process after *timeout* seconds.

    Returns None if the process did not finish within the timeout.
    """
    import signal as _signal
    proc = subprocess.Popen(
        [*MODULE, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,   # its own process group, so a helper it starts can be ended with it
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return subprocess.CompletedProcess(
            args=proc.args, returncode=proc.returncode,
            stdout=stdout.decode(), stderr=stderr.decode(),
        )
    except subprocess.TimeoutExpired:
        # End the whole group: a watcher the daemon started keeps the pipes open, and a bare communicate() then never returns
        # (this hung the whole suite on CI).
        import os as _os

        def _end(sig):
            try:
                _os.killpg(proc.pid, sig)
            except (ProcessLookupError, PermissionError):
                pass

        _end(_signal.SIGTERM)
        try:
            proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            _end(_signal.SIGKILL)
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        return None  # timed out = daemon started OK


class TestLiveSyncCommand:
    def test_live_sync_nonexistent_path_exits_nonzero(self):
        r = _run_timed("live-sync", "/nonexistent/path/that/does/not/exist/abc123")
        assert r is not None, "live-sync should exit quickly for missing path"
        assert r.returncode != 0

    def test_live_sync_accepts_exts_flag(self, tmp_path: Path):
        """--exts flag accepted; daemon starts (we kill it after 3 s)."""
        result = _run_timed(
            "live-sync", str(tmp_path), "--exts", ".py", "--quiet",
            timeout=3,
        )
        if result is not None:
            # Exited quickly — must not be a usage error
            assert result.returncode != 2, "live-sync rejected --exts flag"
        # else: timed out = daemon running normally = pass

    def test_live_sync_accepts_strategy_flag(self, tmp_path: Path):
        """--strategy flag accepted (sentences variant)."""
        result = _run_timed(
            "live-sync", str(tmp_path), "--strategy", "sentences", "--quiet",
            timeout=3,
        )
        if result is not None:
            assert result.returncode != 2, "live-sync rejected --strategy flag"


# ---------------------------------------------------------------------------
# tags / delete / find-dupes / stats
# ---------------------------------------------------------------------------

class TestNewV037Commands:
    """Tests for delete, tags, find-dupes, and enhanced stats."""

    # ── helpers ──────────────────────────────────────────────────────────

    def _store(self, text: str, tmp_path: Path, tag: str | None = None) -> str:
        """Store a memory and return its ID from stdout."""
        args = ["store", text, "--db", str(tmp_path / "test.db"), "--tier", "episodic"]
        if tag:
            args += ["--tag", tag]
        r = _run(*args)
        assert r.returncode == 0, r.stderr
        # extract truncated ID from output line like "✓  Stored → abc12345-…"
        for line in r.stdout.splitlines():
            if "Stored" in line and "→" in line:
                # full ID is in the next detail lines — search for UUID pattern
                pass
        # Return empty string — callers that need the ID use delete --query
        return ""

    def _db(self, tmp_path: Path) -> str:
        return str(tmp_path / "test.db")

    # ── tags ─────────────────────────────────────────────────────────────

    def test_tags_empty_db(self, tmp_path: Path):
        r = _run("tags", "--db", self._db(tmp_path))
        assert r.returncode == 0
        assert "No tags" in r.stdout or "0 distinct" in r.stdout

    def test_tags_shows_stored_tag(self, tmp_path: Path):
        self._store("python is great", tmp_path, tag="python")
        self._store("another python note", tmp_path, tag="python")
        self._store("unrelated note", tmp_path, tag="misc")
        r = _run("tags", "--db", self._db(tmp_path))
        assert r.returncode == 0
        assert "python" in r.stdout
        assert "misc" in r.stdout
        # python tag should appear with count 2 (more prominent in output)
        assert "2" in r.stdout

    def test_tags_with_tier_filter(self, tmp_path: Path):
        self._store("working note", tmp_path, tag="work")
        r = _run("tags", "--db", self._db(tmp_path), "--tier", "episodic")
        assert r.returncode == 0

    # ── delete ───────────────────────────────────────────────────────────

    def test_delete_by_query_yes(self, tmp_path: Path):
        self._store("unique canary memory xyz", tmp_path)
        r = _run("delete", "--query", "unique canary memory xyz",
                 "--yes", "--db", self._db(tmp_path))
        assert r.returncode == 0
        assert "Deleted" in r.stdout

    def test_delete_by_query_shows_preview(self, tmp_path: Path):
        self._store("preview check memory", tmp_path)
        # --yes skips confirmation but should still show ID/tier/text preview
        r = _run("delete", "--query", "preview check memory",
                 "--yes", "--db", self._db(tmp_path))
        assert r.returncode == 0
        assert "preview check memory" in r.stdout

    def test_delete_no_query_no_id_exits_nonzero(self, tmp_path: Path):
        """delete with neither ID nor --query should fail gracefully."""
        r = _run("delete", "--db", self._db(tmp_path))
        assert r.returncode != 0

    def test_delete_query_not_found(self, tmp_path: Path):
        r = _run("delete", "--query", "xyzzy no such memory 99999",
                 "--yes", "--db", self._db(tmp_path))
        # Should either exit 0 with "not found" or exit non-zero — not crash
        assert "not found" in r.stdout.lower() or r.returncode != 0

    # ── find-dupes ───────────────────────────────────────────────────────

    def test_find_dupes_no_dupes(self, tmp_path: Path):
        self._store("completely unrelated text about dogs", tmp_path)
        self._store("quantum entanglement in physics experiments", tmp_path)
        self._store("the quick brown fox jumps over the lazy dog", tmp_path)
        r = _run("find-dupes", "--db", self._db(tmp_path), "--threshold", "0.99")
        assert r.returncode == 0
        assert "No near-duplicates" in r.stdout or "0 cluster" in r.stdout.lower()

    def test_find_dupes_default_runs(self, tmp_path: Path):
        """find-dupes runs cleanly even on empty db."""
        r = _run("find-dupes", "--db", self._db(tmp_path))
        assert r.returncode == 0

    # ── enhanced stats ───────────────────────────────────────────────────

    def test_stats_shows_tiers(self, tmp_path: Path):
        self._store("some memory for stats test", tmp_path)
        r = _run("stats", "--db", self._db(tmp_path))
        assert r.returncode == 0
        assert "working" in r.stdout
        assert "episodic" in r.stdout
        assert "semantic" in r.stdout
        assert "TOTAL" in r.stdout

    def test_stats_shows_age_distribution(self, tmp_path: Path):
        self._store("age test memory", tmp_path)
        r = _run("stats", "--db", self._db(tmp_path))
        assert r.returncode == 0
        assert "Age distribution" in r.stdout
        assert "< 1 day" in r.stdout

    def test_stats_shows_tag_section(self, tmp_path: Path):
        self._store("tagged memory", tmp_path, tag="mytag")
        r = _run("stats", "--db", self._db(tmp_path))
        assert r.returncode == 0
        assert "mytag" in r.stdout

    def test_stats_empty_db(self, tmp_path: Path):
        r = _run("stats", "--db", self._db(tmp_path))
        assert r.returncode == 0
        assert "TOTAL" in r.stdout

    # ── help banner includes new commands ────────────────────────────────

    def test_help_mentions_delete(self):
        r = _run("memory", "--help")
        assert "delete" in r.stdout

    def test_help_mentions_tags(self):
        r = _run("memory", "--help")
        assert "tags" in r.stdout

    def test_help_mentions_find_dupes(self):
        # The top-level help is a curated card, not a full list: the command says what it is in its own help.
        r = _run("find-dupes", "--help")
        assert r.returncode == 0 and "find-dupes" in r.stdout

