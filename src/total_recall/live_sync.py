"""
total_recall/live_sync.py — Live Sync Daemon
============================================
Watches a directory for file changes and keeps the Total Recall memory
store in sync, surgically — no graph rebalancing, ~10 ms per file update.

How it works
------------
  1. watchdog.Observer monitors file-system events in a background thread.
  2. Events are debounced (default 500 ms) to absorb rapid saves (e.g.
     auto-formatters that write a file 3× in 200 ms).
  3. On MODIFY/CREATE: MD5 the file. If the hash is unchanged, skip.
  4. On MODIFY: DELETE old chunks by source_path metadata, then re-index.
  5. On CREATE: index the new file.
  6. On DELETE/MOVE-FROM: remove chunks for that path.

Because Total Recall uses no graph index, steps 4–6 are two SQL statements
(DELETE + INSERT) — typically <10 ms for a 500-line file, regardless of
how large the total corpus is.

Chunking strategies
-------------------
  "file"      — one chunk per file.  Best for config files, short docs.
  "lines"     — sliding window over lines (default 50 lines, 10 overlap).
                Good general-purpose strategy for any text file.
  "functions" — Python function/class boundaries via the stdlib `ast`
                module.  Falls back to "lines" for non-Python files or
                files that don't parse.

Quick start (CLI)
-----------------
  # Index and watch a Python project:
  python -m total_recall.live_sync ./myproject --db memory.db

  # Watch only Python files, split at function boundaries:
  python -m total_recall.live_sync ./myproject --db memory.db \\
      --exts .py --strategy functions

  # Watch multiple dirs, skip the initial scan:
  python -m total_recall.live_sync ./src ./docs --db memory.db --no-initial

Quick start (Python API)
------------------------
  from total_recall import MemoryStore
  from total_recall.live_sync import LiveSyncDaemon

  store  = MemoryStore("memory.db")
  daemon = LiveSyncDaemon(store, watch_paths=["./myproject"])
  daemon.initial_index()   # one-time full scan
  daemon.start()           # background thread — non-blocking
  # ... your agent runs here ...
  daemon.stop()

  # Check what happened while it was running:
  stats = daemon.watch_stats()
  print(stats)
  # {'files_indexed': 63, 'chunks_added': 847, 'updates': 12, 'deletions': 2}
"""

from __future__ import annotations

import ast
import hashlib
import logging
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

log = logging.getLogger("total_recall.live_sync")

# ── Defaults ──────────────────────────────────────────────────────────────────

# Directories that are almost never worth indexing
_DEFAULT_IGNORE_DIRS: frozenset[str] = frozenset({
    ".git", ".hg", ".svn",
    "node_modules", "__pycache__", ".venv", "venv", "env",
    ".mypy_cache", ".pytest_cache", ".ruff_cache",
    "dist", "build", "target", ".next", ".nuxt", "out",
    ".DS_Store",
})

_DEFAULT_EXTS: list[str] = [
    ".py", ".ts", ".tsx", ".js", ".jsx",
    ".md", ".txt", ".rst",
    ".go", ".rs", ".rb", ".java", ".c", ".cpp", ".h",
    ".toml", ".yaml", ".yml", ".json",
]


# ── Lazy watchdog import ───────────────────────────────────────────────────────

def _require_watchdog():
    try:
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer
        return Observer, FileSystemEventHandler
    except ImportError:
        raise ImportError(
            "watchdog is required for LiveSyncDaemon.\n"
            "  pip install watchdog"
        )


# ── Chunkers ──────────────────────────────────────────────────────────────────

def chunk_file(
    path: Path,
    strategy: str = "lines",
    window: int = 50,
    overlap: int = 10,
) -> list[str]:
    """Split *path* into text chunks. Returns a list of non-empty strings."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if not text.strip():
        return []

    if strategy == "file":
        return [text]

    if strategy == "functions" and path.suffix == ".py":
        chunks = _chunk_python_functions(text)
        if chunks:
            return chunks
        # Fall back to "lines" if AST parsing fails

    # Default: sliding window over lines
    lines = text.splitlines()
    step  = max(1, window - overlap)
    chunks = []
    for i in range(0, max(1, len(lines) - overlap), step):
        block = "\n".join(lines[i : i + window]).strip()
        if block:
            chunks.append(block)
    return chunks


def _chunk_python_functions(source: str) -> list[str]:
    """
    Split a Python source file into searchable chunks:

    1. **Module header** — everything before the first top-level definition
       (imports, module docstring, module-level constants like ``_CAPACITY``).
       Capped at 60 lines to avoid one giant header chunk.
    2. **Top-level functions / async functions** — each as one chunk.
    3. **Top-level classes** — two kinds of chunks:
       a. Class header: ``class Foo:`` definition + docstring + class-level
          attributes, up to the first method (capped at 30 lines).
       b. Each method: prefixed with ``# class Foo`` so searches like
          "MemoryStore search" find the right method.

    Methods are NOT added as part of the full class body to avoid
    double-indexing (a 700-line class chunk + each of 15 methods separately).
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    lines  = source.splitlines()
    chunks: list[str] = []

    # ── 1. Module header (imports, constants, module docstring) ──────────────
    top_starts = [
        node.lineno - 1
        for node in ast.iter_child_nodes(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    if top_starts:
        first_def = min(top_starts)
        if first_def > 0:
            header = "\n".join(lines[:min(first_def, 60)]).strip()
            if header:
                chunks.append(header)

    # ── 2 & 3. Top-level definitions ─────────────────────────────────────────
    for node in ast.iter_child_nodes(tree):
        start = node.lineno - 1
        end   = getattr(node, "end_lineno", start + 20)

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            block = "\n".join(lines[start:end]).strip()
            if block:
                chunks.append(block)

        elif isinstance(node, ast.ClassDef):
            class_name = node.name
            # Collect direct methods
            methods = [
                n for n in ast.iter_child_nodes(node)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            if methods:
                # Class header: up to the first method (capped at 30 lines)
                first_method_line = min(m.lineno - 1 for m in methods)
                header_end = min(first_method_line, start + 30)
                header = "\n".join(lines[start:header_end]).strip()
                if header:
                    chunks.append(header)
                # Each method prefixed with its class name for context
                for m in methods:
                    ms = m.lineno - 1
                    me = getattr(m, "end_lineno", ms + 20)
                    method_src = "\n".join(lines[ms:me]).strip()
                    if method_src:
                        chunks.append(f"# class {class_name}\n{method_src}")
            else:
                # Pure dataclass / enum — index the whole body
                block = "\n".join(lines[start:end]).strip()
                if block:
                    chunks.append(block)

    return chunks


# ── MD5 hash ──────────────────────────────────────────────────────────────────

def _md5(path: Path) -> str:
    h = hashlib.md5()
    try:
        h.update(path.read_bytes())
    except OSError:
        return ""
    return h.hexdigest()


# ── Auto-context (Symbiotic Translation Layer — Channel 3) ────────────────────

def _auto_context(chunk: str, path: Path) -> str:
    """
    Heuristic plain-English conceptual tag for a code chunk.

    No LLM required.  Extraction priority:
      Python   → function/class signature + first docstring line
      Markdown → first heading or opening sentence
      Other    → first non-comment meaningful line

    Returns a ≤120-character string, e.g.:
      "decode_token(token) — Verifies and decodes a JWT bearer token"
      "class MemoryStore — SQLite-backed hybrid memory store"
      "## Architecture — Memory tiers and data flow"
    """
    stripped = chunk.strip()
    if not stripped:
        return ""

    if path.suffix == ".py":
        # _chunk_python_functions prefixes methods with "# class Foo"
        lines = stripped.splitlines()
        class_prefix = ""
        code_body = stripped
        if lines and lines[0].startswith("# class "):
            class_prefix = lines[0][len("# class "):].strip()
            code_body = "\n".join(lines[1:]).strip()

        try:
            tree = ast.parse(code_body)
        except SyntaxError:
            for line in stripped.splitlines():
                ln = line.strip()
                if ln and not ln.startswith(("#", '"""', "'''")):
                    return ln[:120]
            return stripped[:120]

        module_doc = ast.get_docstring(tree)
        for node in ast.iter_child_nodes(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                doc      = ast.get_docstring(node)
                raw_args = [a.arg for a in node.args.args if a.arg not in ("self", "cls")]
                sig_args = ", ".join(raw_args[:3]) + ("\u2026" if len(raw_args) > 3 else "")
                prefix   = f"{class_prefix}." if class_prefix else ""
                sig      = f"{prefix}{node.name}({sig_args})"
                if doc:
                    first = doc.strip().split("\n")[0].strip()[:80]
                    return f"{sig} \u2014 {first}"[:120]
                return sig[:120]
            elif isinstance(node, ast.ClassDef):
                doc = ast.get_docstring(node)
                if doc:
                    first = doc.strip().split("\n")[0].strip()[:80]
                    return f"class {node.name} \u2014 {first}"
                return f"class {node.name}"

        if module_doc:
            return module_doc.strip().split("\n")[0].strip()[:120]

        for line in stripped.splitlines():
            ln = line.strip()
            if ln and not ln.startswith(("#", '"""', "'''")):
                return ln[:120]

    elif path.suffix in (".md", ".rst", ".tex"):
        for line in stripped.splitlines():
            ln = line.strip()
            if ln.startswith("#"):
                return ln.lstrip("# ").strip()[:120]
            if ln and not ln.startswith(("-", "*", "=", "\\\\", "|", "<!--")):
                return ln[:120]

    else:
        for line in stripped.splitlines():
            ln = line.strip()
            if ln and not ln.startswith(("//", "#", "/*", "*", "<!--", "--", ";")):
                return ln[:120]

    return stripped.split("\n")[0][:120]


# ── Stats ─────────────────────────────────────────────────────────────────────

@dataclass
class SyncStats:
    files_indexed: int = 0   # files successfully indexed (initial scan + updates)
    chunks_added:  int = 0   # total chunks stored
    updates:       int = 0   # files re-indexed after a save
    deletions:     int = 0   # files removed from the index
    errors:        int = 0   # indexing errors
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def as_dict(self) -> dict:
        return {
            "files_indexed": self.files_indexed,
            "chunks_added":  self.chunks_added,
            "updates":       self.updates,
            "deletions":     self.deletions,
            "errors":        self.errors,
        }


# ── LiveSyncDaemon ────────────────────────────────────────────────────────────

class LiveSyncDaemon:
    """
    Watches directories and keeps a MemoryStore in sync.

    Parameters
    ----------
    store        : total_recall.store.MemoryStore instance
    watch_paths  : directories or files to monitor
    exts         : file extensions to index (e.g. ['.py', '.ts', '.md'])
                   ``None`` → use _DEFAULT_EXTS
    ignore_dirs  : directory names to skip (e.g. {'node_modules', '.git'})
                   ``None`` → use _DEFAULT_IGNORE_DIRS
    strategy     : chunking strategy — 'file', 'lines', or 'functions'
    debounce_s   : seconds to wait after the last event before re-indexing
    tier         : memory tier to write to ('working', 'episodic', 'semantic')
    window       : lines per chunk when strategy='lines'
    overlap      : overlapping lines between consecutive chunks
    verbose      : if True, log every chunk stored
    """

    def __init__(
        self,
        store,
        watch_paths: list[str | Path],
        exts: list[str] | None = None,
        ignore_dirs: set[str] | None = None,
        strategy: str = "lines",
        debounce_s: float = 0.5,
        tier: str = "auto",
        window: int = 50,
        overlap: int = 10,
        verbose: bool = False,
    ) -> None:
        Observer, _ = _require_watchdog()

        self._store       = store
        self._watch_paths = [Path(p).resolve() for p in watch_paths]
        self._exts        = {e.lower() for e in (exts or _DEFAULT_EXTS)}
        self._ignore_dirs = ignore_dirs if ignore_dirs is not None else _DEFAULT_IGNORE_DIRS
        self._strategy    = strategy
        self._debounce    = debounce_s
        self._tier        = tier
        self._window      = window
        self._overlap     = overlap
        self._verbose     = verbose

        # path → last-indexed MD5 hash
        self._hashes: dict[str, str] = {}
        # debounce buffer: path → timestamp of most recent event
        self._pending: dict[str, float] = {}
        self._lock   = threading.Lock()

        self._observer = Observer()
        self._running  = False
        self._stats    = SyncStats()

    # ── Public interface ───────────────────────────────────────────────────────

    def start(self) -> None:
        """Start background file-watching threads (non-blocking)."""
        Observer, _ = _require_watchdog()
        handler = _make_event_handler(self)
        for p in self._watch_paths:
            if p.is_dir():
                self._observer.schedule(handler, str(p), recursive=True)
            elif p.is_file():
                self._observer.schedule(handler, str(p.parent), recursive=False)

        self._running = True
        self._observer.start()
        self._flush_thread = threading.Thread(
            target=self._flush_loop, daemon=True, name="live_sync_flush",
        )
        self._flush_thread.start()
        log.info("LiveSyncDaemon started — watching %d path(s)", len(self._watch_paths))

    def stop(self) -> None:
        """Gracefully shut down the daemon and flush any pending events."""
        self._running = False
        # Process anything still pending
        with self._lock:
            remaining = list(self._pending.keys())
            self._pending.clear()
        for p in remaining:
            self._index_file(Path(p))
        self._observer.stop()
        self._observer.join()
        log.info("LiveSyncDaemon stopped")

    def initial_index(self, progress: bool = True) -> int:
        """
        Walk all watched paths and index every matching file.

        Returns the total number of chunks added.  Call this once before
        ``start()`` to seed the store with existing content.

        If *progress* is True (default), print a single overwriting line that
        updates the file/chunk count in-place — much cleaner than one line per
        file.  Pass progress=False to suppress all output.
        """
        total = 0
        file_count = 0
        _is_tty = sys.stdout.isatty()
        for root in self._watch_paths:
            for path in (root.rglob("*") if root.is_dir() else [root]):
                if path.is_file() and self._should_index(path):
                    n = self._index_file(path, is_initial=True)
                    total += n
                    if n > 0:
                        file_count += 1
                        if progress:
                            if _is_tty:
                                print(
                                    f"  Scanning… {file_count} files, {total} chunks\r",
                                    end="", flush=True,
                                )
                            # Non-tty (piped / logged): stay silent until done.
        if progress:
            # Clear the \r line on tty; emit a concise summary either way.
            pad = " " * 40  # overwrite any remnant of the scan line
            print(f"  Indexed {file_count} files → {total} chunks.{pad}")
        log.info("initial_index complete: %d files, %d chunks", file_count, total)
        return total

    def watch_stats(self) -> dict:
        """Return a snapshot of sync activity since the daemon was created."""
        return self._stats.as_dict()

    def run(self, progress: bool = True) -> int:
        """
        Convenience method: run ``initial_index()`` then ``start()`` in one call.

        This is the typical startup pattern::

            daemon = LiveSyncDaemon(store, ["/my/project"])
            daemon.run()   # seeds the store and begins watching

        Returns the total number of chunks indexed during the initial scan.
        Equivalent to: n = daemon.initial_index(); daemon.start(); return n
        """
        n = self.initial_index(progress=progress)
        self.start()
        return n

    # ── Internal ──────────────────────────────────────────────────────────────

    def _should_index(self, path: Path) -> bool:
        # Extension filter
        if path.suffix.lower() not in self._exts:
            return False
        # Ignore directories anywhere in the path
        for part in path.parts:
            if part in self._ignore_dirs:
                return False
        return True

    def _on_event(self, path_str: str, deleted: bool = False) -> None:
        """Called by the watchdog handler on any relevant FS event."""
        path = Path(path_str).resolve()
        if not self._should_index(path):
            return
        if deleted:
            n = self._delete_path(path)
            if n:
                with self._stats._lock:
                    self._stats.deletions += 1
                _print_event("✕", path, self._watch_paths, f"removed {n} chunks")
        else:
            with self._lock:
                self._pending[str(path)] = time.monotonic()

    def _flush_loop(self) -> None:
        """Background thread: flush debounced pending paths."""
        while self._running:
            time.sleep(0.1)
            now = time.monotonic()
            with self._lock:
                ready = [p for p, t in self._pending.items()
                         if now - t >= self._debounce]
                for p in ready:
                    del self._pending[p]
            for p in ready:
                self._index_file(Path(p), is_update=True)

    def _index_file(
        self,
        path: Path,
        is_initial: bool = False,
        is_update: bool = False,
    ) -> int:
        """
        (Re-)index a single file. Returns number of chunks stored.

        Skips the file if its MD5 hash is unchanged since last indexing.
        """
        if not path.exists():
            self._delete_path(path)
            return 0

        new_hash = _md5(path)
        if new_hash == self._hashes.get(str(path)):
            return 0  # content unchanged — skip

        t0 = time.monotonic()
        old_count = self._delete_path(path)  # remove stale chunks first

        chunks = chunk_file(
            path,
            strategy=self._strategy,
            window=self._window,
            overlap=self._overlap,
        )
        n = 0
        for i, chunk in enumerate(chunks):
            meta = {
                "source_path":  str(path),
                "chunk_index":  i,
                "chunk_count":  len(chunks),
                "file_hash":    new_hash,
                "auto_context": _auto_context(chunk, path),
            }
            try:
                self._store.store(chunk, tier=self._tier, metadata=meta)
                n += 1
                if self._verbose:
                    log.debug("  stored chunk %d/%d of %s", i + 1, len(chunks), path.name)
            except Exception as exc:
                log.warning("chunk %d/%d of %s: %s", i + 1, len(chunks), path.name, exc)
                with self._stats._lock:
                    self._stats.errors += 1

        self._hashes[str(path)] = new_hash
        elapsed_ms = (time.monotonic() - t0) * 1000

        with self._stats._lock:
            self._stats.chunks_added  += n
            self._stats.files_indexed += 1
            if is_update:
                self._stats.updates += 1

        if is_update and n > 0:
            change = f"{old_count} → {n} chunks" if old_count else f"{n} chunks"
            _print_event("~", path, self._watch_paths, f"{change}  ({elapsed_ms:.0f} ms)")

        return n

    def _delete_path(self, path: Path) -> int:
        """
        Bulk-delete all memory entries whose ``source_path`` metadata matches
        *path*.  Runs two SQL statements in a single transaction — O(chunks)
        not O(corpus).  Typically <5 ms regardless of corpus size.

        Returns the number of entries deleted.
        """
        path_str = str(path)
        deleted  = 0
        try:
            conn = self._store._conn
            # Use json_extract for reliable matching regardless of JSON key order
            # or special characters in the path (more robust than LIKE on JSON string).
            rows = conn.execute(
                "SELECT id FROM memories "
                "WHERE json_extract(metadata_json, '$.source_path') = ?",
                (path_str,),
            ).fetchall()
            if rows:
                ids = [r[0] for r in rows]
                ph  = ",".join("?" * len(ids))
                conn.execute(f"DELETE FROM memories     WHERE id IN ({ph})", ids)
                conn.execute(f"DELETE FROM memories_fts WHERE id IN ({ph})", ids)
                conn.commit()
                deleted = len(ids)
        except Exception as exc:
            log.warning("Failed to delete chunks for %s: %s", path, exc)
        self._hashes.pop(path_str, None)
        if deleted:
            log.debug("deleted %d chunks for %s", deleted, path.name)
        return deleted


# ── Event handler factory ─────────────────────────────────────────────────────

def _make_event_handler(daemon: LiveSyncDaemon):
    """
    Return a watchdog FileSystemEventHandler that forwards events to *daemon*.

    Using a factory instead of a static class means we import
    FileSystemEventHandler only when watchdog is actually available, and we
    properly inherit from it without runtime __class__ mutation.
    """
    _, FileSystemEventHandler = _require_watchdog()

    class _Handler(FileSystemEventHandler):
        def on_modified(self, event):
            if not event.is_directory:
                daemon._on_event(event.src_path)

        def on_created(self, event):
            if not event.is_directory:
                daemon._on_event(event.src_path)

        def on_deleted(self, event):
            if not event.is_directory:
                daemon._on_event(event.src_path, deleted=True)

        def on_moved(self, event):
            if not event.is_directory:
                daemon._on_event(event.src_path, deleted=True)
                daemon._on_event(event.dest_path)

    return _Handler()


# ── Display helpers ───────────────────────────────────────────────────────────

def _rel(path: Path, roots: list[Path]) -> str:
    """Return *path* relative to the nearest *root*, or the full path."""
    for root in roots:
        try:
            return str(path.relative_to(root))
        except ValueError:
            pass
    return str(path)


def _print_event(symbol: str, path: Path, roots: list[Path], note: str) -> None:
    ts = time.strftime("%H:%M:%S")
    print(f"  [{ts}] {symbol} {_rel(path, roots)}  {note}", flush=True)


# ── CLI ───────────────────────────────────────────────────────────────────────

def _cli():
    import argparse
    import textwrap

    parser = argparse.ArgumentParser(
        prog="python -m total_recall.live_sync",
        description=(
            "Total Recall Live Sync — watches a directory and keeps your "
            "memory store up to date automatically."
        ),
        epilog=textwrap.dedent("""\
            examples:
              # Index a Python project and watch for changes:
              python -m total_recall.live_sync ./myproject --db memory.db

              # Watch only Python files, split at function/class boundaries:
              python -m total_recall.live_sync ./myproject --db memory.db \\
                  --exts .py --strategy functions

              # Watch multiple directories at once:
              python -m total_recall.live_sync ./src ./docs --db memory.db

              # Skip the initial scan (only pick up new changes):
              python -m total_recall.live_sync ./myproject --db memory.db --no-initial

              # Store in the 'episodic' tier instead of 'semantic':
              python -m total_recall.live_sync ./myproject --db memory.db --tier episodic
        """),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "paths", nargs="+",
        metavar="PATH",
        help="Directories (or individual files) to watch. Can be relative or absolute.",
    )
    parser.add_argument(
        "--db", default="total_recall.db",
        metavar="FILE",
        help="SQLite database file for Total Recall. Created if it does not exist. "
             "(default: total_recall.db)",
    )
    parser.add_argument(
        "--exts", nargs="+",
        metavar="EXT",
        default=_DEFAULT_EXTS,
        help="File extensions to index (e.g. --exts .py .ts .md). "
             f"Default: {' '.join(_DEFAULT_EXTS)}",
    )
    parser.add_argument(
        "--strategy", default="lines",
        choices=["file", "lines", "functions"],
        help=(
            "How to split files into chunks. "
            "'file' = one chunk per file; "
            "'lines' = sliding windows of --window lines (default); "
            "'functions' = Python function/class definitions (Python files only)."
        ),
    )
    parser.add_argument(
        "--tier", default="auto",
        choices=["auto", "working", "episodic", "semantic"],
        help=(
            "Memory tier to store chunks in. "
            "'auto' (default) = classify by file type (code → working, "
            "prose → episodic; semantic is reserved for sleep() promotion). "
            "'working' = short-term scratchpad. "
            "'episodic' = medium-term, ~6× compressed. "
            "'semantic' = long-term, ~17× compressed."
        ),
    )
    parser.add_argument(
        "--window", type=int, default=50,
        metavar="N",
        help="Lines per chunk when --strategy=lines. (default: 50)",
    )
    parser.add_argument(
        "--overlap", type=int, default=10,
        metavar="N",
        help="Overlap lines between consecutive chunks. (default: 10)",
    )
    parser.add_argument(
        "--ignore-dirs", nargs="+",
        metavar="DIR",
        default=sorted(_DEFAULT_IGNORE_DIRS),
        help=(
            "Directory names to skip entirely (not paths — just the name). "
            f"Default: {' '.join(sorted(_DEFAULT_IGNORE_DIRS))}"
        ),
    )
    parser.add_argument(
        "--no-initial", action="store_true",
        help=(
            "Skip the initial full-index scan on startup and only pick up "
            "changes that happen while the daemon is running."
        ),
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Log every chunk stored (very noisy for large repos).",
    )
    parser.add_argument(
        "--quiet", "-q", action="store_true",
        help="Suppress per-file progress lines. Only show summary on exit.",
    )
    parser.add_argument(
        "--hive-url", default="",
        metavar="URL",
        help=(
            "Forward file changes to a Hive Mind server instead of writing "
            "directly to a local SQLite database.  "
            "Example: --hive-url http://hive.corp.local:8000  "
            "Auth token is read from the HIVE_TOKEN environment variable."
        ),
    )
    parser.add_argument(
        "--client-id", default="",
        metavar="ID",
        help=(
            "Label for this machine in Hive Mind server logs.  "
            "Defaults to USER@HOSTNAME."
        ),
    )

    args = parser.parse_args()

    log_level = logging.DEBUG if args.verbose else logging.WARNING
    logging.basicConfig(level=log_level, format="%(asctime)s [%(name)s] %(message)s")

    # ── Banner ──────────────────────────────────────────────────────────────
    paths_display = ", ".join(args.paths)
    exts_display  = " ".join(args.exts)
    if not args.quiet:
        print(f"""
  ╔══════════════════════════════════════════════════════════╗
  ║         Total Recall — Live Sync                         ║
  ╚══════════════════════════════════════════════════════════╝
  Database  : {args.db}
  Watching  : {paths_display}
  Extensions: {exts_display}
  Strategy  : {args.strategy}  (window={args.window}, overlap={args.overlap})
  Tier      : {args.tier}
""")

    # ── Boot the store/client and daemon ────────────────────────────────────
    sys.path.insert(0, str(Path(__file__).parent.parent))

    hive_url = args.hive_url or os.environ.get("HIVE_URL", "")

    if hive_url:
        # ── Hive mode: forward to remote server ────────────────────────────
        from total_recall.hive_client import HiveClient
        store = HiveClient(
            hive_url  = hive_url,
            client_id = args.client_id,
        )
        if not args.quiet:
            online = "online" if store.is_online() else "OFFLINE (buffering locally)"
            print(f"  Hive URL  : {hive_url}  [{online}]")
            print(f"  Client ID : {store._client_id}\n")
    else:
        # ── Local mode: write directly to SQLite ────────────────────────────
        from total_recall.store import MemoryStore
        store = MemoryStore(args.db)
    daemon = LiveSyncDaemon(
        store,
        watch_paths = args.paths,
        exts        = args.exts,
        ignore_dirs = set(args.ignore_dirs),
        strategy    = args.strategy,
        tier        = args.tier,
        window      = args.window,
        overlap     = args.overlap,
        verbose     = args.verbose,
    )

    # ── Initial scan ─────────────────────────────────────────────────────────
    if not args.no_initial:
        if not args.quiet:
            print("  Initial index scan…")
        n = daemon.initial_index(progress=not args.quiet)
        if not args.quiet:
            print(f"\n  Done — {n} chunks indexed.\n")

    # ── Watch ─────────────────────────────────────────────────────────────────
    daemon.start()
    if not args.quiet:
        print("  Watching for changes — Ctrl+C to stop.\n")

    def _shutdown(sig=None, frame=None):
        if not args.quiet:
            print("\n  Shutting down…")
        daemon.stop()
        s = daemon.watch_stats()
        print(
            f"\n  Session summary\n"
            f"    Files indexed : {s['files_indexed']}\n"
            f"    Chunks stored : {s['chunks_added']}\n"
            f"    Live updates  : {s['updates']}\n"
            f"    Deletions     : {s['deletions']}\n"
            f"    Errors        : {s['errors']}\n"
        )
        sys.exit(0)

    signal.signal(signal.SIGTERM, _shutdown)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        _shutdown()


if __name__ == "__main__":
    _cli()
