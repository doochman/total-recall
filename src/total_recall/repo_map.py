"""
total_recall/repo_map.py — Repo-map builder (importable core).

Walks a directory, extracts top-level Python symbol signatures, and
upserts one working-tier entry per file into a MemoryStore.  Also writes
a semantic-tier index entry so the map is discoverable by search.

This module is the canonical implementation.  tools/build_repo_map.py
and the get_repo_map MCP tool both delegate here.  It is also called
automatically by `total-recall boot` so agents are oriented immediately.

Kill switch: TOTAL_RECALL_REPO_MAP=off  — suppresses the auto-build in
  `boot` without affecting explicit calls or the MCP tool.
"""
from __future__ import annotations

import ast
import os
import textwrap
import time
from pathlib import Path

__all__ = ["build_repo_map", "walk_repo", "IGNORE_DIRS", "pagerank_files"]

# ── Configurable constants ────────────────────────────────────────────────────

IGNORE_DIRS: frozenset[str] = frozenset({
    ".git", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache",
    "node_modules", "dist", "build", ".tox", ".eggs",
})
_PYTHON_EXTS      = frozenset({".py"})
_OTHER_EXTS       = frozenset({".md", ".toml", ".cfg", ".ini", ".yaml", ".yml", ".json"})
_MAX_SYMBOLS      = 30    # cap top-level symbols per file
_MAX_HEADER_CHARS = 400   # chars of header text for non-Python files


# ── Symbol extraction ─────────────────────────────────────────────────────────

def _extract_signatures(path: Path) -> list[str]:
    try:
        source = path.read_text(encoding="utf-8", errors="replace")
        tree   = ast.parse(source, filename=str(path))
    except SyntaxError:
        return ["<syntax error>"]
    except Exception:  # noqa: BLE001
        return []

    sigs: list[str] = []
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pfx  = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            sigs.append(f"{pfx} {node.name}({_fmt_args(node.args)})")
        elif isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases) if node.bases else ""
            sigs.append(f"class {node.name}({bases})" if bases else f"class {node.name}")
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    pfx = "async def" if isinstance(child, ast.AsyncFunctionDef) else "def"
                    sigs.append(f"  {pfx} {child.name}({_fmt_args(child.args)})")
        if len(sigs) >= _MAX_SYMBOLS:
            sigs.append("  ...")
            break
    return sigs


def _fmt_args(args: ast.arguments) -> str:
    parts: list[str] = []
    for i, a in enumerate(args.posonlyargs + args.args):
        parts.append(a.arg)
        if i == len(args.posonlyargs) - 1 and args.posonlyargs:
            parts.append("/")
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

def _build_entry(rel_path: str, abs_path: Path) -> str:
    lines: list[str] = [f"FILE: {rel_path}"]
    suffix = abs_path.suffix.lower()

    if suffix in _PYTHON_EXTS:
        sigs = _extract_signatures(abs_path)
        lines.append("SYMBOLS:")
        lines.extend(f"  {s}" for s in sigs) if sigs else lines.append("  (no symbols)")
    else:
        try:
            header = abs_path.read_text(encoding="utf-8", errors="replace")
            header = header[:_MAX_HEADER_CHARS].strip()
            if header:
                lines.append("HEADER:")
                lines.append(textwrap.indent(header, "  "))
        except Exception:  # noqa: BLE001
            pass
    return "\n".join(lines)


# ── Walker ────────────────────────────────────────────────────────────────────

def walk_repo(root: Path) -> list[tuple[str, Path]]:
    """Return (rel_path, abs_path) for every tracked file under root."""
    tracked: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in sorted(dirnames)
            if d not in IGNORE_DIRS and not d.endswith(".egg-info")
        ]
        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            if fpath.suffix.lower() in (_PYTHON_EXTS | _OTHER_EXTS):
                tracked.append((str(fpath.relative_to(root)), fpath))
    return tracked


# ── Public API ────────────────────────────────────────────────────────────────

# ── Public API ────────────────────────────────────────────────────────────────

# ── PageRank ──────────────────────────────────────────────────────────────────

def _module_map(files: list[tuple[str, Path]]) -> dict[str, str]:
    """Return {dotted.module.name: rel_path} for every Python file in files."""
    result: dict[str, str] = {}
    for rel, abs_path in files:
        if abs_path.suffix.lower() != ".py":
            continue
        parts = Path(rel).with_suffix("").parts
        # strip leading src/ (common editable-install layout)
        if parts and parts[0] == "src":
            parts = parts[1:]
        module = ".".join(parts)
        result[module] = rel
        # __init__ → package name also resolves to the same file
        if parts and parts[-1] == "__init__":
            result[".".join(parts[:-1])] = rel
    return result


def _build_import_graph(
    files: list[tuple[str, Path]],
) -> dict[str, list[str]]:
    """
    Return {rel_path: [rel_paths_it_imports]} — intra-project edges only.

    Uses ast.ImportFrom / ast.Import to discover which files reference which.
    """
    mod_map = _module_map(files)
    graph: dict[str, list[str]] = {rel: [] for rel, _ in files}

    for rel, abs_path in files:
        if abs_path.suffix.lower() != ".py":
            continue
        try:
            source = abs_path.read_text(encoding="utf-8", errors="replace")
            tree   = ast.parse(source, filename=str(abs_path))
        except Exception:  # noqa: BLE001
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                target = mod_map.get(node.module)
                if target and target != rel:
                    graph[rel].append(target)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    target = mod_map.get(alias.name)
                    if target and target != rel:
                        graph[rel].append(target)
    return graph


def _run_pagerank(
    graph: dict[str, list[str]],
    *,
    d: float = 0.85,
    iters: int = 30,
) -> dict[str, float]:
    """Standard damped PageRank; returns {rel_path: score}."""
    nodes = list(graph)
    n     = len(nodes)
    if n == 0:
        return {}
    scores: dict[str, float] = {node: 1.0 / n for node in nodes}
    for _ in range(iters):
        new: dict[str, float] = {node: (1 - d) / n for node in nodes}
        for node, targets in graph.items():
            if not targets:
                # dangling node: broadcast evenly
                inc = d * scores[node] / n
                for t in nodes:
                    new[t] += inc
            else:
                share = d * scores[node] / len(targets)
                for t in targets:
                    new[t] += share
        scores = new
    return scores


def pagerank_files(
    files: list[tuple[str, Path]],
) -> dict[str, float]:
    """
    Return PageRank scores keyed by rel_path for every file in files.

    Non-Python files always receive the damping-floor score ~(1-d)/n.
    """
    graph  = _build_import_graph(files)
    return _run_pagerank(graph)


def build_repo_map(
    root_dir: str | Path | None = None,
    db_path: str | None = None,
    *,
    verbose: bool = False,
    pagerank: bool = False,
) -> int:
    """
    Walk root_dir, build per-file entries, and upsert them into MemoryStore.

    Respects the TOTAL_RECALL_REPO_MAP=off kill switch only when called from
    `boot`; direct calls always run.

    Args:
        pagerank: If True, sort files by descending PageRank score (most
                  imported / most central first) and store the score in
                  each entry's metadata.  Controlled by
                  ``TOTAL_RECALL_REPO_MAP_PAGERANK=on`` env var when
                  called from ``boot``.

    Returns the number of file entries stored.
    """
    from total_recall.store import MemoryStore  # late import — avoid circular

    root  = Path(root_dir or os.getcwd()).resolve()
    store = MemoryStore(db_path) if db_path else MemoryStore()
    files = walk_repo(root)

    if verbose:
        print(f"  Building repo map: {root} ({len(files)} files)…")

    pr_scores: dict[str, float] = {}
    if pagerank and files:
        if verbose:
            print("  Computing PageRank…", flush=True)
        pr_scores = pagerank_files(files)
        # sort most-central files first so agents see them at top of map
        files.sort(key=lambda t: pr_scores.get(t[0], 0.0), reverse=True)

    built_at = time.time()
    for rel_path, abs_path in files:
        meta: dict = {
            "tag":      "repo_map",
            "file_path": rel_path,
            "root":      str(root),
            "built_at":  built_at,
        }
        if pagerank and rel_path in pr_scores:
            meta["pagerank"] = round(pr_scores[rel_path], 6)
        store.store(
            _build_entry(rel_path, abs_path),
            metadata=meta,
            tier="working",
        )

    # Semantic-tier index entry (findable by search)
    all_paths = "\n".join(f"  {r}" for r, _ in files)
    store.store(
        (
            f"REPO MAP INDEX (root={root}, files={len(files)}, "
            f"built={time.strftime('%Y-%m-%d %H:%M', time.localtime())}):\n{all_paths}"
        ),
        metadata={"tag": "repo_map_index", "root": str(root), "built_at": built_at},
        tier="semantic",
    )

    if verbose:
        print(f"  Repo map: {len(files)} file entries + 1 index entry stored.")
    return len(files)
