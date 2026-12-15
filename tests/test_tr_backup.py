"""scripts/tr-backup: a copy counts as a backup only when it opens, passes the integrity check and is recent."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sqlite3
import time
from pathlib import Path

import pytest


@pytest.fixture()
def trb(tmp_path, monkeypatch):
    path = str(Path(__file__).resolve().parent.parent / "scripts" / "tr-backup")
    loader = importlib.machinery.SourceFileLoader("tr_backup", path)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("tr_backup", loader))
    loader.exec_module(mod)
    monkeypatch.setattr(mod, "DEST", tmp_path / "backups")
    return mod


def _run(dest: Path, name: str, age_hours: float, sound: bool = True) -> Path:
    run = dest / name
    run.mkdir(parents=True)
    if sound:
        conn = sqlite3.connect(run / "total_recall.db")
        conn.execute("CREATE TABLE tasks(id TEXT)"); conn.execute("CREATE TABLE memories(id TEXT)")
        conn.execute("INSERT INTO tasks VALUES ('a')"); conn.commit(); conn.close()
    else:
        (run / "total_recall.db").write_bytes(b"not a database at all" * 100)
    (run / "manifest.json").write_text(json.dumps({"taken_at": time.time() - age_hours * 3600}))
    return run


def test_no_backup_is_a_failure(trb):
    with pytest.raises(SystemExit) as e:
        trb.check()
    assert "no backup" in str(e.value)


def test_a_recent_sound_backup_passes(trb, capsys):
    _run(trb.DEST, "hive-20260101-000000", 1)
    trb.check()
    assert "1 cards" in capsys.readouterr().out


def test_a_stale_backup_fails_and_says_to_look_at_the_timer(trb):
    _run(trb.DEST, "hive-20260101-000000", 30)
    with pytest.raises(SystemExit) as e:
        trb.check()
    assert "older than" in str(e.value) and "timer" in str(e.value)


def test_a_backup_that_does_not_open_fails(trb):
    _run(trb.DEST, "hive-20260101-000000", 1, sound=False)
    with pytest.raises(SystemExit) as e:
        trb.check()
    assert "does not open" in str(e.value)


def test_the_newest_is_the_one_checked_and_a_partial_run_is_ignored(trb, capsys):
    _run(trb.DEST, "hive-20260101-000000", 40)
    _run(trb.DEST, "hive-20260102-000000", 2)
    (trb.DEST / "hive-20260103-000000.partial").mkdir()
    trb.check()
    assert "hive-20260102-000000" in capsys.readouterr().out


# ── what is kept: the newest five, and always a copy about a week old ─────────────────────────────────────────────
def _daily(trb, days, now, monkeypatch):
    """Simulate a daily timer for ``days`` days: each day mark the new copy as the real backup does, then prune."""
    monkeypatch.setattr(trb.time, "time", lambda: now)
    for d in range(days):
        at = now - (days - 1 - d) * 86400
        found = trb.runs()
        weekly = trb.mark_weekly(found, at)
        run = trb.DEST / time.strftime("hive-%Y%m%d-%H%M%S", time.gmtime(at))
        run.mkdir(parents=True)
        (run / "manifest.json").write_text(json.dumps({"taken_at": at, "weekly": weekly}))
        trb.prune()
        ages = sorted((at - m["taken_at"]) / 86400 for _, m in trb.runs())
        if d >= 8:   # once a week of history exists, a copy 6 to 14 days old is always there
            assert any(6 <= a <= 14 for a in ages), (d, ages)
        assert len(ages) <= trb.KEEP + trb.WEEKS


def test_a_month_of_daily_backups_keeps_five_and_always_one_from_last_week(trb, monkeypatch):
    monkeypatch.setattr(trb, "KEEP", 5)
    monkeypatch.setattr(trb, "WEEKS", 2)
    trb.DEST.mkdir(parents=True)
    _daily(trb, 40, 2_000_000_000.0, monkeypatch)
    found = trb.runs()
    assert len(found) in (6, 7) and sum(1 for _, m in found if m.get("weekly")) == 2   # 6 when the newest weekly is among the five


def test_backups_from_before_weekly_copies_keep_their_oldest(trb, monkeypatch):
    for i, age in enumerate((120, 96, 72, 48, 24, 2)):
        _run(trb.DEST, f"hive-2026010{i}-000000", age)
    found = trb.runs()
    assert trb.mark_weekly(found, time.time()) is False         # the oldest (5 days) is now the weekly copy: not a week yet
    trb.prune()
    names = [p.name for p, _ in trb.runs()]
    assert names[0] == "hive-20260100-000000" and len(names) == 6


def test_list_says_what_is_kept(trb, capsys):
    _run(trb.DEST, "hive-20260101-000000", 30)
    trb.listing(as_json=True)
    out = json.loads(capsys.readouterr().out)
    assert out["keep"] == trb.KEEP and out["backups"][0]["name"] == "hive-20260101-000000" and out["backups"][0]["tasks"] is None


# ── a copy off this machine ($TR_BACKUP_COPY_TO) ──────────────────────────────────────────────────────────────────────
def test_the_copy_command_follows_the_scheme(trb, tmp_path):
    run = tmp_path / "hive-20261215-034000"
    assert trb.copy_command(run, "gs://b/tr") == ["gcloud", "storage", "cp", "--recursive", str(run), "gs://b/tr/"]
    assert trb.copy_command(run, "s3://b/tr")[-1] == "s3://b/tr/hive-20261215-034000"
    assert trb.copy_command(run, "b2:b/tr") == ["rclone", "copy", str(run), "b2:b/tr/hive-20261215-034000"]


def test_a_copied_backup_passes_check_and_an_uncopied_one_fails(trb, monkeypatch, capsys):
    import subprocess
    run = _run(trb.DEST, "hive-20261215-034000", 1)
    monkeypatch.setattr(trb, "COPY_TO", "gs://b/tr")
    with pytest.raises(SystemExit) as e:
        trb.check()
    assert "not copied to gs://b/tr" in str(e.value)
    seen = []
    trb.copy_off(run, runner=lambda cmd, **k: seen.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    assert seen[0][:3] == ["gcloud", "storage", "cp"]
    trb.check()
    assert "copied to gs://b/tr/hive-20261215-034000" in capsys.readouterr().out


def test_a_failed_copy_keeps_the_backup_and_says_so(trb):
    import subprocess
    run = _run(trb.DEST, "hive-20261215-034000", 1)
    with pytest.raises(SystemExit) as e:
        trb.copy_off(run, "gs://b/tr", runner=lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "AccessDenied"))
    assert "is here, but the copy to gs://b/tr failed: AccessDenied" in str(e.value)
    assert run.exists() and not (run / "copied.json").exists()
