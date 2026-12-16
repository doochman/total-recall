"""scripts/leave-desk writes the remote-control unit: worktree mode only inside a git repository, or claude exits at once
and systemd restarts it for ever (found 2026-12-13 after 2,698 restarts)."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
from pathlib import Path

_path = str(Path(__file__).resolve().parent.parent / "scripts" / "leave-desk")
_loader = importlib.machinery.SourceFileLoader("leave_desk", _path)
_spec = importlib.util.spec_from_loader("leave_desk", _loader)
ld = importlib.util.module_from_spec(_spec)
_loader.exec_module(ld)


def test_session_mode_outside_a_git_repository(tmp_path):
    assert ld.spawn_mode(tmp_path) == "session"


def test_worktree_mode_inside_a_git_repository(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert ld.spawn_mode(tmp_path) == "worktree"


def test_the_unit_carries_the_mode(tmp_path):
    unit = ld.UNIT_REMOTE.format(work=tmp_path, home=tmp_path, claude="claude", spawn=ld.spawn_mode(tmp_path))
    assert "remote-control --spawn session --name desk" in unit


# ---- the night shift units and the doctor's view of them
def test_the_night_shift_units_are_written_not_enabled_and_idempotent(tmp_path):
    calls = []
    run_fn = lambda cmd, timeout=15: calls.append(cmd) or (0, "")  # noqa: E731
    units = tmp_path / "units"
    first = ld.install_nightshift(units=units, root=Path("/opt/tr"), home=Path("/home/x"), py="/usr/bin/python3", run_fn=run_fn, state=tmp_path / "state")
    assert sorted(first) == ["total-recall-early-riser.service", "total-recall-early-riser.timer", "total-recall-nightshift.service", "total-recall-nightshift.timer"]
    assert calls == [["systemctl", "--user", "daemon-reload"]], "reloads, and never enables or starts anything"
    assert ld.install_nightshift(units=units, root=Path("/opt/tr"), home=Path("/home/x"), py="/usr/bin/python3", run_fn=run_fn, state=tmp_path / "state") == []
    assert len(calls) == 1 and (tmp_path / "state").is_dir()
    night = (units / "total-recall-nightshift.service").read_text()
    assert "ExecStart=/usr/bin/systemd-inhibit" in night and "/usr/bin/python3 /opt/tr/tools/nightshift.py --post" in night and "Type=oneshot" in night
    assert "SuccessExitStatus=1 4" in night and "/snap/bin" in night.split("PATH=")[1].splitlines()[0]
    timer = (units / "total-recall-nightshift.timer").read_text()
    assert "OnCalendar=*-*-* 01:30:00" in timer and "Persistent=true" in timer and "Unit=total-recall-nightshift.service" in timer and "WantedBy=timers.target" in timer
    early = (units / "total-recall-early-riser.service").read_text()
    assert "tools/early_riser.py --wait-minutes 90 --alarm" in early and "total-recall-loopd.service" in early
    assert "OnCalendar=*-*-* 04:00:00" in (units / "total-recall-early-riser.timer").read_text()
    for name in ("total-recall-nightshift.service", "total-recall-early-riser.service"):
        assert "{" not in (units / name).read_text(), "an unfilled placeholder"


def test_the_install_command_prints_the_enable_line_and_enables_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ld, "UNITS", tmp_path / "u")
    monkeypatch.setattr(ld, "NIGHTSHIFT_STATE", tmp_path / "s")
    calls = []
    monkeypatch.setattr(ld, "run", lambda cmd, timeout=15: calls.append(cmd) or (0, ""))
    monkeypatch.setattr(ld.sys, "argv", ["leave-desk", "install-nightshift"])
    assert ld.main() == 0
    out = capsys.readouterr().out
    assert "NOT enabled" in out and "systemctl --user enable --now total-recall-nightshift.timer total-recall-early-riser.timer" in out
    assert not any("enable" in c or "start" in c for c in calls)


def write_night(state, night, status, **totals):
    d = state / night
    d.mkdir(parents=True)
    (d / "summary.json").write_text(json.dumps({"night": night, "status": status, "totals": totals}))


def test_last_night_is_green_red_blocked_or_missing(tmp_path):
    from datetime import date
    today = date(2026, 12, 15)
    assert ld.nightshift_last(tmp_path / "none", today)["status"] == "missing"
    write_night(tmp_path, "2026-12-13", "green", suites=3, green=3)
    write_night(tmp_path, "2026-12-14", "red", suites=3, green=2, red=1)
    last = ld.nightshift_last(tmp_path, today)
    assert (last["status"], last["night"], last["age_days"]) == ("red", "2026-12-14", 1) and "1 red" in last["detail"]
    (tmp_path / "2026-12-15").mkdir()
    assert ld.nightshift_last(tmp_path, today)["status"] == "missing", "a night folder with no summary yet (running, or killed) is missing"
    write_night(tmp_path, "2026-12-16", "blocked", suites=2, blocked=2)
    assert ld.nightshift_last(tmp_path, today)["status"] == "blocked"


def checks_with(tmp_path, monkeypatch, installed, enabled, nights, today):
    units = tmp_path / "units"
    units.mkdir(exist_ok=True)
    for u in installed:
        (units / u).write_text("x")
    monkeypatch.setattr(ld, "UNITS", units)
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    for n, st in nights:
        write_night(state, n, st, suites=1, green=1 if st == "green" else 0, red=1 if st == "red" else 0)
    return {c[0]: c for c in ld.nightshift_checks(state, today, run_fn=lambda cmd, timeout=15: (0, "enabled" if cmd[-1] in enabled else "disabled"))}


def test_the_doctor_reports_the_timers_and_the_last_night(tmp_path, monkeypatch):
    from datetime import date
    today = date(2026, 12, 15)
    both = ["total-recall-nightshift.timer", "total-recall-early-riser.timer"]
    (tmp_path / "a").mkdir()
    c = checks_with(tmp_path / "a", monkeypatch, [], [], [], today)
    assert c["night shift (01:30)"][1] == "amber" and "install-nightshift" in c["night shift (01:30)"][3]
    (tmp_path / "b").mkdir()
    c = checks_with(tmp_path / "b", monkeypatch, both, [], [], today)
    assert "not enabled" in c["night shift (01:30)"][2] and "systemctl --user enable --now" in c["night shift (01:30)"][3]
    (tmp_path / "c").mkdir()
    c = checks_with(tmp_path / "c", monkeypatch, both, both, [("2026-12-14", "green")], today)
    assert c["night shift (01:30)"][1] == "green" and "2026-12-14 green" in c["night shift (01:30)"][2] and c["early riser (04:00)"][1] == "green"
    (tmp_path / "d").mkdir()
    c = checks_with(tmp_path / "d", monkeypatch, both, both, [("2026-12-14", "red")], today)
    assert c["night shift (01:30)"][1] == "amber" and "red" in c["night shift (01:30)"][2]
    (tmp_path / "e").mkdir()
    c = checks_with(tmp_path / "e", monkeypatch, both, both, [("2026-12-14", "blocked")], today)
    assert c["night shift (01:30)"][1] == "red" and "blocked" in c["night shift (01:30)"][2]
    (tmp_path / "f").mkdir()
    c = checks_with(tmp_path / "f", monkeypatch, both, both, [], today)
    assert c["night shift (01:30)"][1] == "amber" and "first night has not come yet" in c["night shift (01:30)"][2]
    (tmp_path / "g").mkdir()
    c = checks_with(tmp_path / "g", monkeypatch, both, both, [("2026-12-12", "green")], today)
    assert c["night shift (01:30)"][1] == "red" and "no summary for last night" in c["night shift (01:30)"][2], "enabled, and the newest night is three days old"


def test_install_prsync_writes_one_unit_enables_nothing_and_is_idempotent(tmp_path):
    calls = []
    wrote = ld.install_prsync(units=tmp_path, root=tmp_path / "repo", home=tmp_path, py="/usr/bin/python3", run_fn=lambda c, *a: calls.append(c) or (0, ""))
    unit = (tmp_path / "total-recall-prsync.service").read_text()
    assert wrote == ["total-recall-prsync.service"] and "tools/pr_sync.py --every 300" in unit
    assert all("enable" not in c for c in calls)
    assert ld.install_prsync(units=tmp_path, root=tmp_path / "repo", home=tmp_path, py="/usr/bin/python3", run_fn=lambda c, *a: (0, "")) == []


# ---- a board's own GitHub account (card b3e6d7e9)
def test_the_doctor_checks_each_boards_github_account(monkeypatch):
    secret = "gho_DOCTORTOKEN"
    calls = []
    remotes = {"/r/tr": "origin\tgit@github-personal:doochman/total-recall.git (fetch)\n", "/r/cc": "origin\thttps://github.com/org/cc.git (push)\n",
               "/r/nas": "nas\t/mnt/nas/x.git (fetch)\n"}

    def gh(cmd, env=None, timeout=15):
        calls.append((cmd, env))
        if cmd[:2] == ["git", "-C"]:
            return 0, remotes.get(cmd[2], "")
        if cmd[:3] == ["gh", "auth", "token"]:
            return (0, secret) if cmd[-1] in ("doochman", "worker") else (1, "no oauth token found")
        if cmd[:2] == ["gh", "api"]:
            assert env == {"GH_TOKEN": secret}
            return (0, "true") if cmd[2] == "repos/doochman/total-recall" else (0, "false")
        raise AssertionError(cmd)

    entries = {"total-recall": {"path": "/r/tr", "gh_user": "doochman"}, "cc": {"path": "/r/cc", "gh_user": "worker"},
               "other": {"path": "/r/tr", "gh_user": "nobody"}, "nas": {"path": "/r/nas", "gh_user": "doochman"}, "plain": "/r/tr", "no-user": {"path": "/r/tr"}}
    c = {x[0]: x for x in ld.gh_identity_checks(entries, run_fn=gh)}
    assert set(c) == {"GitHub as doochman (total-recall)", "GitHub as worker (cc)", "GitHub as nobody (other)", "GitHub as doochman (nas)"}
    assert c["GitHub as doochman (total-recall)"][1] == "green" and "doochman/total-recall" in c["GitHub as doochman (total-recall)"][2]
    assert c["GitHub as worker (cc)"][1] == "red" and "may not push" in c["GitHub as worker (cc)"][2] and "write access" in c["GitHub as worker (cc)"][3]
    assert c["GitHub as nobody (other)"][1] == "red" and "gh auth login" in c["GitHub as nobody (other)"][3]
    assert c["GitHub as doochman (nas)"][1] == "red" and "remote" in c["GitHub as doochman (nas)"][3]
    assert all(secret not in " ".join(x) for x in c.values()), "the token is never in the doctor's output"
    assert ld.gh_identity_checks({"plain": "/r/tr"}, run_fn=gh) == []
