"""Export of a Hive and restore into an empty one: same cards, comments, revisions and attachment hashes."""
import hashlib
import sqlite3

import pytest

from total_recall import backup, task_files, task_notes


def _hive(tmp_path, name="live"):
    d = tmp_path / name
    d.mkdir()
    db = str(d / "hive.db")
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'todo', "
                 "priority INTEGER NOT NULL DEFAULT 10, branch TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL, metadata_json TEXT NOT NULL DEFAULT '{}')")
    conn.execute("CREATE TABLE task_revisions (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, at REAL, title TEXT, description TEXT, editor TEXT)")
    for i in range(3):
        conn.execute("INSERT INTO tasks(id, title, created_at, updated_at) VALUES(?,?,?,?)", (f"t{i}", f"card {i}", 1.0, 1.0))
        conn.execute("INSERT INTO task_revisions(task_id, at, title, description, editor) VALUES(?,?,?,?,?)", (f"t{i}", 1.0, "old", "", "me"))
    conn.commit()
    conn.close()
    task_notes.add(db, "t0", "first", "tester")
    task_notes.add(db, "t1", "second", "tester", kind="evidence")
    task_files.add(db, "t0", "a.png", b"\x89PNG-one", "shot")
    task_files.add(db, "t1", "b.png", b"\x89PNG-one", "same bytes on a second card")
    task_files.add(db, "t2", "c.txt", b"two", "")
    return db


def test_export_restores_into_a_fresh_hive_with_the_same_content(tmp_path):
    db = _hive(tmp_path)
    out = backup.export(db, tmp_path / "exports")
    assert out.name.startswith("hive-export-")

    fresh = tmp_path / "fresh" / "hive.db"
    m = backup.restore(out, str(fresh))
    assert m["tables"]["tasks"] == 3 and m["tables"]["task_comments"] == 2 and m["tables"]["task_revisions"] == 3
    assert m["tables"]["task_attachments"] == 3
    assert backup._counts(fresh) == backup._counts(__import__("pathlib").Path(db))
    # the attachment hashes (two rows share one file) and the bytes behind them survive
    live_att = {a["sha256"] for t in ("t0", "t1", "t2") for a in task_files.list_for(db, t)}
    new_att = {a["sha256"] for t in ("t0", "t1", "t2") for a in task_files.list_for(str(fresh), t)}
    assert live_att == new_att and len(new_att) == 2
    for sha in new_att:
        meta = next(a for t in ("t0", "t1", "t2") for a in task_files.list_for(str(fresh), t) if a["sha256"] == sha)
        _, data = task_files.read(str(fresh), meta["id"])
        assert hashlib.sha256(data).hexdigest() == sha
    conn = sqlite3.connect(str(fresh))
    assert [r[0] for r in conn.execute("SELECT title FROM tasks ORDER BY id")] == ["card 0", "card 1", "card 2"]
    conn.close()


def test_restore_refuses_a_hive_that_is_not_empty(tmp_path):
    db = _hive(tmp_path)
    out = backup.export(db, tmp_path / "exports")
    with pytest.raises(backup.BackupError):
        backup.restore(out, db)


def test_restore_refuses_a_tampered_export(tmp_path):
    db = _hive(tmp_path)
    out = backup.export(db, tmp_path / "exports")
    sha = next(iter((out / "attachments").iterdir()))
    sha.write_bytes(b"tampered")
    with pytest.raises(backup.BackupError):
        backup.restore(out, str(tmp_path / "fresh" / "hive.db"))
    assert not (tmp_path / "fresh" / "hive.db").exists()


def test_only_the_newest_fourteen_are_kept(tmp_path):
    db = _hive(tmp_path)
    dest = tmp_path / "exports"
    for i in range(16):
        d = dest / f"hive-export-20260101T0000{i:02d}Z"
        d.mkdir(parents=True)
        (d / "manifest.json").write_text("{}")
    backup.export(db, dest)
    left = sorted(p.name for p in dest.iterdir())
    assert len(left) == 14
    # The three oldest go. Compare whole names: the new export is named by the clock, so its seconds can end in 00Z too.
    assert not {f"hive-export-20260101T0000{i:02d}Z" for i in range(3)} & set(left)
