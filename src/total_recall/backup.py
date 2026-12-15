"""Export and restore of the Hive: one dated folder holding a consistent copy of the database, the attachment files and a manifest.

An export is ``<dest>/hive-export-<UTC stamp>/`` with ``hive.db`` (taken with SQLite's online backup, so a running Hive is safe),
``attachments/<sha256>`` (every file a card carries, copied by content hash) and ``manifest.json`` (per-table row counts and the sha256
of the database and of every attachment). ``restore`` refuses a non-empty target, checks every hash first, then copies back and
re-counts. Plain sqlite and the filesystem, like task_files.py; usable as ``python -m total_recall.backup export|restore``.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

KEEP = 14
PREFIX = "hive-export-"


class BackupError(RuntimeError):
    """The export or restore was refused; the message says why."""


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _counts(db: Path) -> dict[str, int]:
    conn = sqlite3.connect(str(db))
    try:
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        out: dict[str, int] = {}
        for n in names:
            try:  # virtual (FTS) tables may need modules this build lacks; they are rebuilt, not counted
                out[n] = conn.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0]
            except sqlite3.DatabaseError:
                continue
        return out
    finally:
        conn.close()


def prune(dest: str | Path, keep: int = KEEP) -> list[str]:
    """Delete all but the newest ``keep`` exports under ``dest``; returns the names removed."""
    dirs = sorted(p for p in Path(dest).glob(PREFIX + "*") if (p / "manifest.json").is_file())
    gone = dirs[:-keep] if keep > 0 else dirs
    for p in gone:
        shutil.rmtree(p)
    return [p.name for p in gone]


def export(db_path: str, dest: str | Path, keep: int = KEEP) -> Path:
    """Write a dated export of the Hive at ``db_path`` under ``dest`` and keep the newest ``keep``. Returns the export folder."""
    src = Path(db_path)
    if not src.is_file():
        raise BackupError(f"no database at {src}")
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    out = dest / (PREFIX + stamp)
    n = 1
    while out.exists():
        n += 1
        out = dest / f"{PREFIX}{stamp}-{n}"
    work = dest / (out.name + ".part")
    (work / "attachments").mkdir(parents=True)
    try:
        s, d = sqlite3.connect(str(src), timeout=30), sqlite3.connect(str(work / "hive.db"))
        try:
            s.backup(d)
        finally:
            d.close()
            s.close()
        # Attachments are listed in the copy, so the files match the rows even if a card is attached to mid-export.
        conn = sqlite3.connect(str(work / "hive.db"))
        try:
            try:
                shas = sorted({r[0] for r in conn.execute("SELECT sha256 FROM task_attachments")})
            except sqlite3.OperationalError:
                shas = []
        finally:
            conn.close()
        root = src.resolve().parent / "attachments"
        missing = []
        for sha in shas:
            if (root / sha).is_file():
                shutil.copy2(root / sha, work / "attachments" / sha)
            else:
                missing.append(sha)
        manifest: dict[str, Any] = {
            "format": 1, "created_at": time.time(), "source": str(src),
            "db_sha256": _sha(work / "hive.db"), "tables": _counts(work / "hive.db"),
            "attachments": {sha: _sha(work / "attachments" / sha) for sha in shas if sha not in missing},
            "attachments_missing": missing,
        }
        (work / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
        work.rename(out)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    prune(dest, keep)
    return out


def verify(export_dir: str | Path) -> dict[str, Any]:
    """Check an export against its manifest; raises BackupError on any difference. Returns the manifest."""
    d = Path(export_dir)
    try:
        m = json.loads((d / "manifest.json").read_text())
    except (OSError, ValueError) as e:
        raise BackupError(f"{d} is not an export: {e}") from e
    if _sha(d / "hive.db") != m["db_sha256"]:
        raise BackupError("hive.db does not match its manifest hash")
    for sha, want in m["attachments"].items():
        p = d / "attachments" / sha
        if not p.is_file() or _sha(p) != want:
            raise BackupError(f"attachment {sha} is missing or altered")
    return m


def restore(export_dir: str | Path, db_path: str) -> dict[str, Any]:
    """Load an export into an empty Hive at ``db_path`` (no database, and no attachments folder content). Returns the manifest."""
    d, target = Path(export_dir), Path(db_path)
    m = verify(d)
    if target.exists():
        raise BackupError(f"{target} already exists; restore only loads an empty Hive")
    att = target.resolve().parent / "attachments"
    if att.exists() and any(att.iterdir()):
        raise BackupError(f"{att} is not empty; restore only loads an empty Hive")
    target.parent.mkdir(parents=True, exist_ok=True)
    att.mkdir(parents=True, exist_ok=True)
    shutil.copy2(d / "hive.db", target)
    for sha in m["attachments"]:
        shutil.copy2(d / "attachments" / sha, att / sha)
    if _counts(target) != m["tables"]:
        raise BackupError("row counts after restore differ from the manifest")
    if any(_sha(att / sha) != want for sha, want in m["attachments"].items()):
        raise BackupError("attachment hashes after restore differ from the manifest")
    return m


def main(argv: list[str] | None = None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    usage = "usage: python -m total_recall.backup export <db> <dest-dir> [keep] | restore <export-dir> <db> | verify <export-dir>"
    try:
        if len(a) >= 3 and a[0] == "export":
            print(export(a[1], a[2], int(a[3]) if len(a) > 3 else KEEP))
        elif len(a) == 3 and a[0] == "restore":
            m = restore(a[1], a[2])
            print(f"restored {sum(m['tables'].values())} rows in {len(m['tables'])} tables, {len(m['attachments'])} attachments")
        elif len(a) == 2 and a[0] == "verify":
            verify(a[1])
            print("ok")
        else:
            print(usage)
            return 2
    except BackupError as e:
        print(f"refused: {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
