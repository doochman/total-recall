"""Tests for tools/nightshift.py. Tiny fake suites, no real repos, no network. Imports only the tool (not the total_recall package)."""
import importlib.util
import json
import subprocess
import textwrap
import time
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("nightshift", Path(__file__).resolve().parent.parent / "tools" / "nightshift.py")
ns = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ns)

SCHEMA_KEYS = {"schema", "night", "started", "finished", "host", "status", "preflight", "totals", "tokens_used", "suites"}
PRE_OK = lambda settings, suites, state_dir=None: {"ok": True, "disk_free_gb": 99.0, "docker": True, "hive": True, "notes": []}  # noqa: E731


def make_repo(tmp_path, name="repo"):
    """A real tiny git repo with an origin/main ref (a bare clone as origin), so the worktree code is exercised for real."""
    origin = tmp_path / f"{name}-origin.git"
    work = tmp_path / name
    run = lambda *a, cwd=None: subprocess.run(a, cwd=cwd, check=True, capture_output=True)  # noqa: E731
    run("git", "init", "-q", "--bare", "-b", "main", str(origin))
    run("git", "clone", "-q", str(origin), str(work))
    (work / "hello.txt").write_text("hi\n")
    run("git", "-C", str(work), "add", ".")
    run("git", "-C", str(work), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    run("git", "-C", str(work), "push", "-q", "origin", "HEAD:main")
    run("git", "-C", str(work), "fetch", "-q", "origin")
    return work


def toml_value(v):
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k} = {toml_value(x)}" for k, x in v.items()) + " }"
    return json.dumps(v)  # json strings, numbers and booleans (true/false) are valid TOML


def write_cfg(tmp_path, suites, extra=""):
    body = f'[nightshift]\nmin_free_gb = 1\nscratch_dir = "{tmp_path}/wt"\n{extra}\n'
    for s in suites:
        body += "\n[[suite]]\n" + "\n".join(f"{k} = {toml_value(v)}" for k, v in s.items()) + "\n"
    p = tmp_path / "nightshift.toml"
    p.write_text(body)
    return p


def go(tmp_path, suites, only=(), **kw):
    cfg = ns.load_config(write_cfg(tmp_path, suites, kw.pop("extra", "")))
    kw.setdefault("preflight_fn", PRE_OK)
    kw.setdefault("fetch", False)
    return ns.run_night(cfg, list(only), tmp_path / "state", night="2026-12-14", log=lambda *_: None, **kw)


# ---- config
def test_config_parses_suites_and_defaults(tmp_path):
    cfg = ns.load_config(write_cfg(tmp_path, [{"id": "a", "repo": "/x", "command": "true", "timeout": 5, "parser": "pytest-summary",
                                                "rerun_on_red": False, "env": {"K": "v"}}]))
    s = cfg["suites"][0]
    assert (s["id"], s["timeout"], s["parser"], s["rerun_on_red"], s["env"], s["ref"]) == ("a", 5, "pytest-summary", False, {"K": "v"}, "origin/main")
    assert cfg["settings"]["min_free_gb"] == 1 and cfg["settings"]["hive_url"].startswith("http")


@pytest.mark.parametrize("suite,msg", [
    ({"repo": "/x", "command": "true"}, "'id' is required"),
    ({"id": "a", "repo": "/x", "command": "true", "parser": "tap"}, "parser"),
    ({"id": "a", "repo": "/x", "command": "true", "timeout": 0}, "timeout"),
])
def test_config_rejects_bad_suites(tmp_path, suite, msg):
    with pytest.raises(ns.ConfigError, match=msg):
        ns.load_config(write_cfg(tmp_path, [suite]))


def test_config_rejects_duplicate_ids_and_unknown_only(tmp_path):
    s = {"id": "a", "repo": "/x", "command": "true"}
    with pytest.raises(ns.ConfigError, match="twice"):
        ns.load_config(write_cfg(tmp_path, [s, s]))
    cfg = ns.load_config(write_cfg(tmp_path, [s]))
    with pytest.raises(ns.ConfigError, match="unknown suite"):
        ns.pick_suites(cfg["suites"], ["nope"])


def test_the_example_config_file_parses():
    cfg = ns.load_config(Path(__file__).resolve().parent.parent / "nightshift.toml")
    # the order of the night: cheapest first, the long rotated regress last
    assert [s["id"] for s in ns.pick_suites(cfg["suites"], [])] == ["tr-tests", "app-tests", "app-regress"]
    by = {s["id"]: s for s in cfg["suites"]}
    assert by["app-regress"]["rotate"] == {"parts": 4, "env": "ONLY", "makefile": "Makefile", "var": "PRODUCTS"}
    assert by["tr-tests"]["parser"] == "pytest-summary"
    assert len(cfg["host_only"]) == 1 and cfg["host_only"][0]["suite"] == "app-tests"


def test_your_own_config_comes_before_the_example(tmp_path, monkeypatch):
    monkeypatch.setenv("TR_NIGHTSHIFT_CONFIG", str(tmp_path / "mine.toml"))
    assert ns.default_config() == str(tmp_path / "mine.toml")
    monkeypatch.delenv("TR_NIGHTSHIFT_CONFIG")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert ns.default_config().endswith("nightshift.toml") and str(tmp_path) not in ns.default_config()
    (tmp_path / ".config" / "total-recall").mkdir(parents=True)
    (tmp_path / ".config" / "total-recall" / "nightshift.toml").write_text("")
    assert ns.default_config() == str(tmp_path / ".config" / "total-recall" / "nightshift.toml")


# ---- preflight
def test_preflight_refuses_below_disk_minimum():
    p = ns.preflight({"min_free_gb": 15, "hive_url": "x", "scratch_dir": "~"}, [], disk_fn=lambda _: 12.3, docker_fn=lambda: True, hive_fn=lambda _: True)
    assert p["ok"] is False and p["disk_free_gb"] == 12.3 and "refused" in p["notes"][0]


def test_preflight_passes_and_reports_docker_hive():
    p = ns.preflight({"min_free_gb": 15, "hive_url": "x", "scratch_dir": "~"}, [{"id": "d", "needs_docker": True}],
                     disk_fn=lambda _: 40, docker_fn=lambda: False, hive_fn=lambda _: False)
    assert p["ok"] is True and p["docker"] is False and p["hive"] is False and any("blocked: d" in n for n in p["notes"])


def test_a_refused_night_writes_a_blocked_summary_and_runs_nothing(tmp_path):
    repo = make_repo(tmp_path)
    low = lambda settings, suites, state_dir=None: {"ok": False, "disk_free_gb": 3.0, "docker": True, "hive": True, "notes": ["disk"]}  # noqa: E731
    s = go(tmp_path, [{"id": "a", "repo": str(repo), "command": "touch RAN"}], preflight_fn=low)
    assert s["status"] == "blocked" and s["suites"][0]["status"] == "blocked"
    assert not list((tmp_path / "wt").glob("*")) and (tmp_path / "state/2026-12-14/summary.json").exists()


def test_docker_down_blocks_only_docker_suites(tmp_path):
    repo = make_repo(tmp_path)
    nodocker = lambda settings, suites, state_dir=None: {"ok": True, "disk_free_gb": 50, "docker": False, "hive": True, "notes": []}  # noqa: E731
    s = go(tmp_path, [{"id": "d", "repo": str(repo), "command": "true", "needs_docker": True}, {"id": "p", "repo": str(repo), "command": "true"}], preflight_fn=nodocker)
    assert [e["status"] for e in s["suites"]] == ["blocked", "green"]


# ---- flaky classification and the real run path
def test_classify():
    assert ns.classify(True, None) == "green"
    assert ns.classify(False, True) == "flaky"
    assert ns.classify(False, False) == "red"
    assert ns.classify(False, None) == "red"


def test_red_then_green_is_flaky(tmp_path):
    repo = make_repo(tmp_path)
    # the marker lives outside the worktree (the worktree is removed between attempts only at the end, but be explicit)
    marker = tmp_path / "marker"
    cmd = f"if [ -e {marker} ]; then exit 0; else touch {marker}; echo 'FAILED t.py::test_x - boom'; exit 1; fi"
    s = go(tmp_path, [{"id": "f", "repo": str(repo), "command": cmd, "parser": "pytest-summary"}])
    e = s["suites"][0]
    assert e["status"] == "flaky" and e["attempts"] == 2 and e["flaky"][0]["id"] == "t.py::test_x"
    assert s["status"] == "green" and s["totals"]["flaky"] == 1  # flaky-only is not a red night (study, section 6)


def test_red_then_red_is_red_and_green_is_green(tmp_path):
    repo = make_repo(tmp_path)
    s = go(tmp_path, [{"id": "r", "repo": str(repo), "command": "echo 'FAILED a/b.py::test_one[3] - nope'; exit 1", "parser": "pytest-summary"},
                      {"id": "g", "repo": str(repo), "command": "cat hello.txt"}])
    r, g = s["suites"]
    assert (r["status"], r["attempts"]) == ("red", 2) and g["status"] == "green" and g["attempts"] == 1
    assert r["failures"][0]["fingerprint"] == "r|a/b.py|test_one" and r["failures"][0]["result"] == "failed_twice"
    assert s["status"] == "red" and s["totals"] == {"suites": 2, "green": 1, "red": 1, "flaky": 0, "skipped": 0, "blocked": 0}


def test_no_rerun_when_disabled(tmp_path):
    repo = make_repo(tmp_path)
    s = go(tmp_path, [{"id": "r", "repo": str(repo), "command": "exit 1", "rerun_on_red": False}])
    assert s["suites"][0]["attempts"] == 1 and s["suites"][0]["status"] == "red"


def test_pytest_summary_counts_decide_green(tmp_path):
    repo = make_repo(tmp_path)
    s = go(tmp_path, [{"id": "p", "repo": str(repo), "parser": "pytest-summary", "rerun_on_red": False,
                       "command": "echo '= 2 failed, 120 passed, 3 skipped in 4.20s ='; exit 0"}])
    assert s["suites"][0]["counts"] == {"passed": 120, "failed": 2, "skipped": 3, "quarantined": 0}
    assert s["suites"][0]["status"] == "red"  # exit 0 but failures counted: not green


# ---- summary schema and files
def test_summary_has_the_schema_keys_and_files(tmp_path):
    repo = make_repo(tmp_path)
    s = go(tmp_path, [{"id": "g", "repo": str(repo), "command": "echo hi"}])
    assert SCHEMA_KEYS <= set(s) and s["schema"] == "nightshift/1" and s["tokens_used"] == 0
    assert {"ok", "disk_free_gb", "docker", "hive", "notes"} <= set(s["preflight"])
    assert {"suites", "green", "red", "flaky", "skipped", "blocked"} <= set(s["totals"])
    e = s["suites"][0]
    assert {"id", "repo", "sha", "branch", "command", "status", "started", "seconds", "attempts", "log"} <= set(e)
    d = tmp_path / "state/2026-12-14"
    assert json.loads((d / "summary.json").read_text()) == s and (d / "g.log").read_text().strip() == "hi" and (d / "resources.json").exists()
    assert not list((tmp_path / "wt").glob("*")), "the worktree must be removed"
    out = subprocess.run(["git", "-C", str(repo), "worktree", "list"], capture_output=True, text=True).stdout
    assert out.count("\n") == 1


def test_the_suite_runs_in_a_clean_worktree_at_origin_main(tmp_path):
    repo = make_repo(tmp_path)
    (repo / "dirty.txt").write_text("uncommitted")
    s = go(tmp_path, [{"id": "w", "repo": str(repo), "command": "test -f hello.txt && test ! -e dirty.txt && git rev-parse --short=8 HEAD"}])
    assert s["suites"][0]["status"] == "green"
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short=8", "origin/main"], capture_output=True, text=True).stdout.strip()
    assert s["suites"][0]["sha"] == sha and sha in (tmp_path / "state/2026-12-14/w.log").read_text()


def test_compared_to_last_green(tmp_path):
    repo = make_repo(tmp_path)
    prev = tmp_path / "state/2026-12-13"
    prev.mkdir(parents=True)
    (prev / "summary.json").write_text(json.dumps({"night": "2026-12-13", "suites": [{"id": "c", "status": "green", "sha": "abc12345"}]}))
    s = go(tmp_path, [{"id": "c", "repo": str(repo), "command": "echo 'FAILED x.py::test_y'; exit 1", "parser": "pytest-summary"}])
    assert s["suites"][0]["compared_to_last_green"] == {"sha": "abc12345", "night": "2026-12-13", "new_failures": 1, "still_failing": 0, "fixed": 0}


# ---- timeouts
def test_timeout_kills_the_whole_process_group_and_is_not_rerun(tmp_path):
    repo = make_repo(tmp_path)
    marker = tmp_path / "grandchild-alive"
    cmd = f"(sleep 3; touch {marker}) & sleep 60"
    t0 = time.monotonic()
    s = go(tmp_path, [{"id": "t", "repo": str(repo), "command": cmd, "timeout": 1}])
    e = s["suites"][0]
    assert e["status"] == "timeout" and e["attempts"] == 1 and time.monotonic() - t0 < 30
    assert s["status"] == "red" and "timed out" in (tmp_path / "state/2026-12-14/t.log").read_text()
    time.sleep(3.5)
    assert not marker.exists(), "a child of the command survived the timeout"


def test_night_window_skips_late_suites_and_marks_partial(tmp_path):
    repo = make_repo(tmp_path)
    s = go(tmp_path, [{"id": "a", "repo": str(repo), "command": "true"}], extra="max_night_minutes = 0")
    assert s["suites"][0]["status"] == "skipped" and s["status"] == "partial"


# ---- hive and dry run
def test_dry_run_writes_nothing_and_posts_nothing(tmp_path):
    repo = make_repo(tmp_path)
    lines = []
    cfg = ns.load_config(write_cfg(tmp_path, [{"id": "a", "repo": str(repo), "command": "touch RAN"}]))
    ns.run_night(cfg, [], tmp_path / "state", night="2026-12-14", dry_run=True, preflight_fn=PRE_OK, log=lines.append)
    assert any("would run a" in ln for ln in lines) and not (tmp_path / "state").exists() and not (tmp_path / "wt").exists()


def test_nothing_is_posted_by_default(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(ns, "post_summary", lambda *a, **k: calls.append(a))
    repo = make_repo(tmp_path)
    go(tmp_path, [{"id": "a", "repo": str(repo), "command": "true"}])
    assert calls == []
    go(tmp_path, [{"id": "a", "repo": str(repo), "command": "true"}], post=True)
    assert len(calls) == 1


def test_the_tool_imports_no_model_client():
    src = (Path(__file__).resolve().parent.parent / "tools" / "nightshift.py").read_text()
    for banned in ("import anthropic", "import openai", "claude -p", "from anthropic"):
        assert banned not in src
    assert "claude" not in (Path(__file__).resolve().parent.parent / "tools" / "nightshift_post.py").read_text().replace("Claude", "")


def test_snap_docker_trap_log_goes_through_a_pipe(tmp_path):
    """The child's stdout must be a pipe, not the log file (the snap docker client exits 1 when its stdout is a regular file)."""
    log = tmp_path / "x.log"
    res = ns.run_command("test -p /proc/self/fd/1 && echo pipe || echo notpipe", tmp_path, log, 10)
    assert res["rc"] == 0 and log.read_text().strip() == "pipe"


def test_a_leftover_worktree_from_a_killed_run_is_swept(tmp_path):
    repo = make_repo(tmp_path)
    old = tmp_path / "wt" / "a-2026-12-01"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", "-q", str(old), "origin/main"], check=True)
    go(tmp_path, [{"id": "a", "repo": str(repo), "command": "true"}])
    assert not old.exists()
    assert subprocess.run(["git", "-C", str(repo), "worktree", "list"], capture_output=True, text=True).stdout.count("\n") == 1


def test_the_ref_can_name_another_remote(tmp_path):
    repo = make_repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "gh", str(tmp_path / "repo-origin.git")], check=True)
    subprocess.run(["git", "-C", str(repo), "fetch", "-q", "gh"], check=True)
    s = go(tmp_path, [{"id": "a", "repo": str(repo), "command": "true", "ref": "gh/main"}], fetch=True)
    assert s["suites"][0]["status"] == "green" and s["suites"][0]["fetched"] is True
