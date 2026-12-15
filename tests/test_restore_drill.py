"""scripts/restore-drill: a backup is proven by restoring it."""
from __future__ import annotations

import io
import json
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DRILL = ROOT / "scripts" / "restore-drill"


def _backup(folder: Path, cards: int = 3, manifest_cards: int | None = None) -> Path:
    folder.mkdir(parents=True)
    conn = sqlite3.connect(folder / "total_recall.db")
    conn.execute("CREATE TABLE tasks (id TEXT)")
    conn.execute("CREATE TABLE memories (id TEXT)")
    conn.executemany("INSERT INTO tasks VALUES (?)", [(str(i),) for i in range(cards)])
    conn.commit()
    conn.close()
    with tarfile.open(folder / "attachments.tar", "w") as t:
        data = b"a screenshot"
        info = tarfile.TarInfo("attachments/abc")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    (folder / "manifest.json").write_text(json.dumps({"tasks": cards if manifest_cards is None else manifest_cards, "memories": 0}))
    return folder


def _run(*args, env=None):
    return subprocess.run([sys.executable, str(DRILL), *args], capture_output=True, text=True, env=env)


def test_a_good_backup_passes(tmp_path):
    r = _run(str(_backup(tmp_path / "hive-1")))
    assert r.returncode == 0 and "PASS" in r.stdout and "attachments: 1 read back whole" in r.stdout


def test_counts_that_do_not_match_fail(tmp_path):
    r = _run(str(_backup(tmp_path / "hive-1", cards=3, manifest_cards=5)))
    assert r.returncode == 1 and "BAD cards match the manifest (5)" in r.stdout


def test_a_broken_store_fails(tmp_path):
    b = _backup(tmp_path / "hive-1")
    (b / "total_recall.db").write_bytes(b"not a database" * 100)
    r = _run(str(b))
    assert r.returncode == 1 and "FAIL" in r.stdout


def test_the_newest_backup_is_found_and_none_fails(tmp_path):
    import os
    env = {**os.environ, "TR_BACKUP_DIR": str(tmp_path)}
    assert _run(env=env).returncode == 1
    _backup(tmp_path / "hive-20261201-034000")
    _backup(tmp_path / "hive-20261215-034000", cards=7)
    r = _run(env=env)
    assert r.returncode == 0 and "hive-20261215-034000" in r.stdout and "cards: 7" in r.stdout
