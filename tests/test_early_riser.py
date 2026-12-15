"""tools/early_riser.py: what can be tested without spending a token: the prompt, the summary it insists on, how it asks loopd, the direct command, the alarm."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"


def load(name):
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


er = load("early_riser")
loopd = load("loopd")


@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    """Never the live Hive, the live loopd or the real scratch folder."""
    monkeypatch.setattr(er, "HIVE", "http://127.0.0.1:9")
    monkeypatch.setattr(er, "LOOPD_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(er, "LOOPD_STATE", tmp_path / "loopd")
    monkeypatch.setattr(er, "SCRATCH", tmp_path / "scratch")


def make_night(tmp_path, night="2026-12-14", **kw):
    d = tmp_path / "state" / night
    d.mkdir(parents=True)
    (d / "summary.json").write_text(json.dumps({"schema": "nightshift/1", "night": night, "status": "red", "suites": [], **kw}))
    return tmp_path / "state"


# ---- the prompt
def test_the_prompt_is_the_recipe_with_the_night_filled_in_and_fits_loopd():
    p = er.build_prompt("2026-12-14", Path("/home/x/.local/state/total-recall/nightshift/2026-12-14/summary.json"), "abc12345")
    assert len(p) <= er.PROMPT_MAX == loopd.PROMPT_MAX and len(er.recipe_text()) < 3600
    assert "{night}" not in p and "{summary}" not in p and "{card}" not in p
    for must in ("/home/x/.local/state/total-recall/nightshift/2026-12-14/summary.json", "abc12345", 'Morning brief 2026-12-14', "--kind handover", "At most 5 card changes",
                 "Never push, merge, deploy", "edit or write any file", "only the runner closes night cards", "schema must be \"nightshift/1\"",
                 "NEEDS YOU", "I RE-RANKED", "WHAT RAN", "CHANGED SINCE LAST GREEN", "KNOWN, NOT NEW", "Not proven", "Suspect commit"):
        assert must in p, must
    assert not p.startswith("<!--") and "---" not in p.splitlines()[0]


def test_without_a_card_id_the_agent_is_told_how_to_find_it():
    assert "tr-board find NIGHT SHIFT" in er.build_prompt("2026-12-14", Path("/s"), "")


def test_a_recipe_that_outgrows_loopd_is_refused_loudly(monkeypatch):
    monkeypatch.setattr(er, "recipe_text", lambda: "x" * 5000)
    with pytest.raises(ValueError, match="at most 4000"):
        er.build_prompt("2026-12-14", Path("/s"))


# ---- the summary it insists on
def test_it_refuses_when_there_is_no_summary(tmp_path):
    with pytest.raises(er.Refused, match="no summary.json for the night 2026-12-14"):
        er.load_summary(tmp_path, "2026-12-14")
    assert er.main(["--state-dir", str(tmp_path), "--night", "2026-12-14"]) == 3


def test_it_refuses_a_file_it_does_not_understand(tmp_path):
    d = tmp_path / "2026-12-14"
    d.mkdir()
    (d / "summary.json").write_text("{nope")
    with pytest.raises(er.Refused, match="cannot be read"):
        er.load_summary(tmp_path, "2026-12-14")
    (d / "summary.json").write_text(json.dumps({"schema": "nightshift/9"}))
    with pytest.raises(er.Refused, match="nightshift/9"):
        er.load_summary(tmp_path, "2026-12-14")
    (d / "summary.json").write_text("[1]")
    with pytest.raises(er.Refused):
        er.load_summary(tmp_path, "2026-12-14")


def test_the_summary_path_is_the_state_folder_night_summary(tmp_path):
    assert er.summary_path(tmp_path, "2026-12-14") == tmp_path / "2026-12-14" / "summary.json"


def test_it_waits_for_a_night_that_is_still_running():
    clock = {"t": 0.0, "slept": []}
    present = {"n": 0}

    def fake_sleep(s):
        clock["t"] += s
        clock["slept"].append(s)

    import tempfile
    with tempfile.TemporaryDirectory() as d:
        state = Path(d)
        (state / "n").mkdir()

        def sleep(s):
            fake_sleep(s)
            present["n"] += 1
            if present["n"] == 3:
                (state / "n" / "summary.json").write_text("{}")
        assert er.wait_for_summary(state, "n", 90, sleep=sleep, now=lambda: clock["t"]) is True and len(clock["slept"]) == 3
        (state / "n" / "summary.json").unlink()
        clock["t"] = 0
        assert er.wait_for_summary(state, "n", 1, sleep=fake_sleep, now=lambda: clock["t"], every=30) is False and clock["t"] == 60


# ---- main, with nothing started
def test_print_prompt_starts_nothing(tmp_path, capsys, monkeypatch):
    state = make_night(tmp_path)
    monkeypatch.setattr(er, "start_via_loopd", lambda *a, **k: pytest.fail("started"))
    monkeypatch.setattr(er, "start_direct", lambda *a, **k: pytest.fail("started"))
    assert er.main(["--state-dir", str(state), "--night", "2026-12-14", "--print-prompt"]) == 0
    assert "Morning brief 2026-12-14" in capsys.readouterr().out


def test_dry_run_says_how_it_would_start_and_writes_nothing(tmp_path, capsys, monkeypatch):
    state = make_night(tmp_path)
    monkeypatch.setattr(er, "start_via_loopd", lambda *a, **k: pytest.fail("started"))
    monkeypatch.setattr(er, "start_direct", lambda *a, **k: pytest.fail("started"))
    assert er.main(["--state-dir", str(state), "--night", "2026-12-14", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "via direct" in out and "no loopd token" in out and "20 minutes, 3 USD" in out
    assert not (state / "2026-12-14" / "early-riser.json").exists()


def test_it_goes_through_loopd_when_loopd_can_take_it_and_records_it(tmp_path, monkeypatch, capsys):
    state = make_night(tmp_path)
    monkeypatch.setattr(er, "loopd_can_take_it", lambda *a, **k: (True, "ok"))
    sent = []
    monkeypatch.setattr(er, "start_via_loopd", lambda prompt, **k: sent.append(prompt) or {"id": "p1", "state": "queued", "card": "c1"})
    monkeypatch.setattr(er, "start_direct", lambda *a, **k: pytest.fail("loopd was there"))
    assert er.main(["--state-dir", str(state), "--night", "2026-12-14"]) == 0
    assert len(sent) == 1 and "Morning brief 2026-12-14" in sent[0]
    rec = json.loads((state / "2026-12-14" / "early-riser.json").read_text())
    assert rec["via"] == "loopd" and rec["prompt"] == "p1" and rec["minutes"] == 20 and rec["budget_usd"] == 3 and rec["schema"] == "early-riser/1"


def test_it_falls_back_to_a_direct_run_and_never_when_loopd_was_demanded(tmp_path, monkeypatch):
    state = make_night(tmp_path)
    monkeypatch.setattr(er, "start_direct", lambda prompt, sd: {"pid": 77, "log": "/x.log"})
    assert er.main(["--state-dir", str(state), "--night", "2026-12-14"]) == 0
    assert json.loads((state / "2026-12-14" / "early-riser.json").read_text())["via"] == "direct"
    assert er.main(["--state-dir", str(state), "--night", "2026-12-14", "--via", "loopd"]) == 4


# ---- loopd
def test_loopd_must_answer_hold_a_token_and_cap_prompts_at_20_minutes(tmp_path):
    ok, why = er.loopd_can_take_it(request=lambda *a, **k: pytest.fail("no token: do not even ask"))
    assert not ok and "no loopd token" in why
    (tmp_path / "loopd").mkdir()
    (tmp_path / "loopd" / "token").write_text("secret-token\n")
    calls = []

    def status(prompts):
        def req(method, url, token="", body=None, timeout=10):
            calls.append((method, url, token))
            return {"prompts": prompts}
        return req
    good = {"on": True, "minutes": 20, "projects": ["command-center", "total-recall"]}
    assert er.loopd_can_take_it(request=status(good))[0] is True and calls[0][:2] == ("GET", er.LOOPD_URL + "/api/status") and calls[0][2] == "secret-token"
    assert "turned off" in er.loopd_can_take_it(request=status({**good, "on": False}))[1]
    assert "more than 20" in er.loopd_can_take_it(request=status({**good, "minutes": 60}))[1]
    assert "project total-recall" in er.loopd_can_take_it(request=status({**good, "projects": ["command-center"]}))[1]

    def dead(*a, **k):
        raise OSError("refused")
    assert "does not answer" in er.loopd_can_take_it(request=dead)[1]


def test_the_loopd_request_names_the_project_the_tier_and_carries_the_token(tmp_path):
    (tmp_path / "loopd").mkdir()
    (tmp_path / "loopd" / "token").write_text("secret-token\n")
    seen = {}

    def req(method, url, token="", body=None, timeout=10):
        seen.update(method=method, url=url, token=token, body=body)
        return {"id": "p9", "state": "queued", "card": "c"}
    assert er.start_via_loopd("the prompt", request=req)["id"] == "p9"
    assert seen == {"method": "POST", "url": er.LOOPD_URL + "/api/prompt", "token": "secret-token", "body": {"text": "the prompt", "project": "total-recall", "tier": "capable"}}


def test_loopd_would_accept_this_prompt():
    """loopd's own checks, called for real with the real prompt: not empty, within its limit, a known project and tier."""
    assert len(er.build_prompt("2026-12-14", Path("/s/summary.json"), "c1")) <= loopd.PROMPT_MAX
    # which projects loopd runs is this computer's configuration (repos.json); the early riser checks that at run time
    assert "capable" in loopd.MODEL and loopd.PROMPT_MINUTES == er.MINUTES and loopd.PROMPT_BUDGET == er.BUDGET_USD


# ---- the direct command
def test_the_direct_command_is_capped_in_money_time_and_tools(tmp_path, monkeypatch):
    started = {}

    class FakeProc:
        pid = 4242

    def popen(cmd, **kw):
        started.update(cmd=cmd, **kw)
        return FakeProc()
    r = er.start_direct("PROMPT", tmp_path / "state", popen=popen)
    cmd = started["cmd"]
    assert cmd[:3] == ["timeout", "--kill-after=30", "20m"] and cmd[3] == "claude" and cmd[4:6] == ["-p", "PROMPT"]
    assert cmd[cmd.index("--max-budget-usd") + 1] == "3" and cmd[cmd.index("--permission-mode") + 1] == "dontAsk" and cmd[cmd.index("--add-dir") + 1] == str(tmp_path / "state")
    assert started["cwd"] == str(er.SCRATCH) and started["env"]["TR_AGENT"] == "early-riser" and r["pid"] == 4242
    settings = json.loads((er.SCRATCH / "settings.json").read_text())["permissions"]
    assert settings["defaultMode"] == "dontAsk" and "Bash(tr-board:*)" in settings["allow"] and "Read" in settings["allow"]
    for banned in ("Edit", "Write", "Bash(git push:*)", "Bash(gh:*)"):
        assert banned in settings["deny"]
    assert not {"Edit", "Write", "Bash(git -C * push*)"} & set(settings["allow"])
    assert all(x.startswith(("Read", "Glob", "Grep", "Bash(tr-board", "Bash(git -C * ")) for x in settings["allow"])


# ---- the silence alarm
@pytest.fixture()
def hive_http(tmp_path):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    with TestClient(make_hive_app(str(tmp_path / "hive.db"))) as client:
        def call(method, path, body=None):
            r = client.request(method, path, json=body)
            assert r.status_code < 400, r.text
            return r.json()
        call.client = client
        yield call


def test_no_night_files_one_top_priority_card_never_two(hive_http):
    a = er.alarm_card("2026-12-14", "no file", http=hive_http)
    b = er.alarm_card("2026-12-14", "no file", http=hive_http)
    assert a and a == b
    t = hive_http("GET", f"/api/tasks/{a}")
    assert t["title"] == "Night shift did not run 2026-12-14" and t["priority"] == 1 and t["metadata"]["nightshift"]["fingerprint"] == "night|missing|2026-12-14"
    assert "**Accept.**" in t["description"] and hive_http.client.get("/api/lint?project=total-recall").json()["errors"] == 0
    assert er.alarm_card("2026-12-15", "no file", http=hive_http) != a


def test_the_alarm_is_filed_only_with_the_flag_and_not_on_a_dry_run(tmp_path, monkeypatch):
    filed = []
    monkeypatch.setattr(er, "alarm_card", lambda night, why, http=None: filed.append(night) or "c1")
    assert er.main(["--state-dir", str(tmp_path), "--night", "2026-12-14"]) == 3 and filed == []
    assert er.main(["--state-dir", str(tmp_path), "--night", "2026-12-14", "--alarm", "--dry-run"]) == 3 and filed == []
    assert er.main(["--state-dir", str(tmp_path), "--night", "2026-12-14", "--alarm"]) == 3 and filed == ["2026-12-14"]


def test_a_standing_card_lookup_that_cannot_reach_the_hive_is_empty_not_an_error():
    assert er.standing_card_id(timeout=1) == ""


def test_the_script_runs_as_a_program(tmp_path):
    state = make_night(tmp_path)
    r = subprocess.run([sys.executable, str(TOOLS / "early_riser.py"), "--state-dir", str(state), "--night", "2026-12-14", "--print-prompt"], capture_output=True, text=True,
                       env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HIVE": "http://127.0.0.1:9", "HOME": str(tmp_path)})
    assert r.returncode == 0 and r.stdout.startswith("You are the Total Recall early riser for the night 2026-12-14")
