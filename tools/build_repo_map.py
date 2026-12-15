"""
tools/build_repo_map.py — Thin CLI wrapper around total_recall.repo_map.

The canonical implementation lives in src/total_recall/repo_map.py.
This script is kept for convenience when running outside the package:

    python tools/build_repo_map.py [ROOT_DIR] [--pagerank]

Defaults ROOT_DIR to the current working directory.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
from total_recall.repo_map import build_repo_map  # noqa: E402

if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Build total-recall repo map")
    p.add_argument("root", nargs="?", default=None, help="Root directory (default: cwd)")
    p.add_argument(
        "--pagerank", action="store_true",
        help="Sort entries by PageRank (most-imported files first)",
    )
    args = p.parse_args()
    n = build_repo_map(args.root, verbose=True, pagerank=args.pagerank)
    print(f"Done. {n} file entries stored.")

import ast
import os
import sys
import textwrap
import time
from pathlib import Path

# Allow running as a script from the repo root.
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
from total_recall.store import MemoryStore  # noqa: E402

# ── Configurable constants ───────────────────────────────────────────────────

_IGNORE_DIRS = {
    ".git", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache",
    "node_modules", "dist", "build", ".tox", ".eggs", "*.egg-info",
    "benchmarks/results",
}
_PYTHON_EXTS = {".py"}
_OTHER_TRACKED_EXTS = {".md", ".toml", ".cfg", ".ini", ".yaml", ".yml", ".json"}
_MAX_SYMBOLS_PER_FILE = 30          # cap per file to keep entries compact
_MAX_OTHER_FILE_CHARS = 400         # max chars of header text for non-Python files


# ── Symbol extraction ─────────────────────────────────────────────────────────

def _extract_signatures(path: Path) -> list[str]:
    """Return top-level function/class/async-def signature lines from a Python file."""
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source, filename=str(path))
    except SyntaxError:
        return ["<syntax error>"]
    except Exception:  # noqa: BLE001
        return []

    sigs: list[str] = []
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            args = _format_args(node.args)
            sigs.append(f"{prefix} {node.name}({args})")
        elif isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases) if node.bases else ""
            sigs.append(f"class {node.name}({bases})" if bases else f"class {node.name}")
            # Include direct methods as indented entries
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    pfx = "async def" if isinstance(child, ast.AsyncFunctionDef) else "def"
                    args = _format_args(child.args)
                    sigs.append(f"  {pfx} {child.name}({args})")
        if len(sigs) >= _MAX_SYMBOLS_PER_FILE:
            sigs.append("  ...")
            break
    return sigs


def _format_args(args: ast.arguments) -> str:
    """Format function argument list compactly, omitting type annotations."""
    parts: list[str] = []
    # positional-only, regular, *args, keyword-only, **kwargs
    all_args = args.posonlyargs + args.args
    for i, a in enumerate(all_args):
        if i == len(args.posonlyargs) - 1 and args.posonlyargs:
            parts.append(a.arg)
            parts.append("/")
        else:
            parts.append(a.arg)
    if args.vararg:
        parts.append(f"*{args.vararg.arg}")
    elif args.kwonlyargs:
        parts.append("*")
    for a in args.kwonlyargs:
        parts.append(a.arg)
    if args.kwarg:
        parts.append(f"**{args.kwarg.arg}")
    return ", ".join(parts)


# ── Entry builder ─────────────────────────────────────────────────────────────

def _build_entry(rel_path: str, path: Path, root: Path) -> str:
    """Return a compact text entry for the repo map."""
    suffix = path.suffix.lower()
    lines: list[str] = [f"FILE: {rel_path}"]

    if suffix in _PYTHON_EXTS:
        sigs = _extract_signatures(path)
        if sigs:
            lines.append("SYMBOLS:")
            lines.extend(f"  {s}" for s in sigs)
        else:
            lines.append("  (no top-level symbols)")
    else:
        # For non-Python files include the first few hundred chars as context.
        try:
            header = path.read_text(encoding="utf-8", errors="replace")
            header = header[:_MAX_OTHER_FILE_CHARS].strip()
            if header:
                lines.append("HEADER:")
                lines.append(textwrap.indent(header, "  "))
        except Exception:  # noqa: BLE001
            pass

    return "\n".join(lines)


# ── Walker ────────────────────────────────────────────────────────────────────

def _should_skip(name: str) -> bool:
    return name in _IGNORE_DIRS or name.endswith(".egg-info")


def walk_repo(root: Path) -> list[tuple[str, Path]]:
    """Yield (rel_path, abs_path) for every tracked file under root."""
    tracked: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in sorted(dirnames) if not _should_skip(d)]
        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            suffix = fpath.suffix.lower()
            if suffix in _PYTHON_EXTS or suffix in _OTHER_TRACKED_EXTS:
                rel = str(fpath.relative_to(root))
                tracked.append((rel, fpath))
    return tracked


# ── Main ──────────────────────────────────────────────────────────────────────

def build_repo_map(root_dir: str | Path | None = None, db_path: str | None = None) -> int:
    """
    Walk root_dir, build per-file entries, and upsert them into total-recall.

    Returns the number of entries stored.
    """
    root = Path(root_dir or os.getcwd()).resolve()
    store = MemoryStore(db_path) if db_path else MemoryStore()

    files = walk_repo(root)
    print(f"Building repo map for {root} ({len(files)} tracked files)…")

    stored = 0
    for rel_path, abs_path in files:
        entry = _build_entry(rel_path, abs_path, root)
        store.store(
            entry,
            metadata={
                "tag": "repo_map",
                "file_path": rel_path,
                "root": str(root),
                "built_at": time.time(),
            },
            tier="working",
        )
        stored += 1

    # Store a summary index entry in the semantic tier so it's findable.
    all_paths = "\n".join(f"  {r}" for r, _ in files)
    index_entry = (
        f"REPO MAP INDEX (root={root}, files={len(files)}, "
        f"built={time.strftime('%Y-%m-%d %H:%M', time.localtime())}):\n{all_paths}"
    )
    store.store(
        index_entry,
        metadata={"tag": "repo_map_index", "root": str(root), "built_at": time.time()},
        tier="semantic",
    )

    print(f"Stored {stored} file entries + 1 index entry.")
    return stored


if __name__ == "__main__":
    root = sys.argv[1] if len(sys.argv) > 1 else None
    build_repo_map(root)
