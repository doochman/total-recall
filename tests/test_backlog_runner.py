"""The backlog runner: a weak model can be left alone with it because the runner, not the model, decides what is done."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("backlog_runner", Path(__file__).resolve().parent.parent / "tools" / "backlog_runner.py")
br = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(br)  # type: ignore[union-attr]

ALLOWED = ("python3 ",)


class FakeHive:
    def __init__(self):
        self.calls: list[tuple] = []

    def heartbeat(self, tid, agent): self.calls.append(("heartbeat", tid))
    def release(self, tid, agent, reason): self.calls.append(("release", tid, reason))
    def note(self, tid, agent, kind, body): self.calls.append(("note", tid, kind, body))
    def done(self, tid): self.calls.append(("done", tid))
    def minutes_left(self, timer): return 30.0

    def attach(self, tid, agent, name, data): self.calls.append(("attach", tid, name, data))

    def kinds(self): return [c[0] for c in self.calls if c[0] not in ("heartbeat", "attach")]


def scripted(*replies):
    """A model that says the given things in turn (dicts become JSON), then keeps repeating the last."""
    it = iter(replies)
    last = {"v": None}

    def ask(msgs):
        try:
            last["v"] = next(it)
        except StopIteration:
            pass
        v = last["v"]
        return json.dumps(v) if isinstance(v, dict) else str(v)

    return ask


@pytest.fixture(autouse=True)
def trusted(tmp_path, monkeypatch):
    """The command these tests run is trusted, as a person would trust it with `tr trust`."""
    f = tmp_path / "trusted-checks"
    f.write_text(f"{br.check_hash('python3 check.py')}  python3 check.py\n")
    monkeypatch.setenv("TR_TRUST_FILE", str(f))
    return f


@pytest.fixture()
def repo(tmp_path):
    """A git repo with a bug: greet() says 'helo'. The card's check is a script that fails until it says 'hello'."""
    if shutil.which("git") is None:
        pytest.skip("git is not installed here (the Hive image has none; run scripts/test.sh --host)")
    (tmp_path / "app.py").write_text("def greet():\n    return 'helo'\n")
    (tmp_path / "check.py").write_text("import app, sys\nsys.exit(0 if app.greet() == 'hello' else 1)\n")
    for cmd in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "start"]):
        subprocess.run(["git", *cmd], cwd=tmp_path, check=True, capture_output=True)
    return tmp_path


def card(**meta):
    return {"id": "abcdef12-0000", "title": "Fix the greeting", "description": "greet() says helo.\n\n**Accept.** check.py exits 0.",
            "metadata": {"model_tier": "local", "accept_cmd": "python3 check.py", **meta}}


def work(repo, hive, ask, **kw):
    return br.work_card(hive, card(**kw), ask, repo, "tester", ALLOWED, 8, None, lambda s: None)


def head(repo):
    return subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()


class TestExtractJson:
    def test_it_finds_the_object_in_fences_and_chatter(self):
        assert br.extract_json('{"tool": "check"}') == {"tool": "check"}
        assert br.extract_json('Sure!\n```json\n{"tool": "read_file", "path": "a.py"}\n```') == {"tool": "read_file", "path": "a.py"}
        assert br.extract_json('{"tool": "replace_in_file", "old": "a } b", "new": "c"}')["old"] == "a } b"

    def test_it_returns_none_for_no_object(self):
        assert br.extract_json("I think we should fix it") is None and br.extract_json("") is None and br.extract_json('{"broken": ') is None


class TestSandbox:
    def test_paths_stay_inside_the_root_and_git_is_closed(self, repo):
        sb = br.Sandbox(repo, "python3 check.py", ALLOWED)
        for bad in ("../outside.txt", "/etc/passwd", ".git/config", "src/../../x"):
            with pytest.raises(ValueError):
                sb.path(bad)
        assert sb.path("app.py") == (repo / "app.py").resolve()

    def test_replace_needs_exactly_one_match_and_create_never_overwrites(self, repo):
        sb = br.Sandbox(repo, "python3 check.py", ALLOWED)
        with pytest.raises(ValueError):
            sb.tool("replace_in_file", {"path": "app.py", "old": "nothing here", "new": "x"})
        with pytest.raises(ValueError):
            sb.tool("replace_in_file", {"path": "app.py", "old": "e", "new": "x"})  # matches more than once
        sb.tool("replace_in_file", {"path": "app.py", "old": "helo", "new": "hello"})
        with pytest.raises(ValueError):
            sb.tool("create_file", {"path": "app.py", "content": "x"})
        assert "hello" in (repo / "app.py").read_text() and sb.changed == {"app.py"}

    def test_read_and_search(self, repo):
        sb = br.Sandbox(repo, "python3 check.py", ALLOWED)
        assert "1: def greet" in sb.tool("read_file", {"path": "app.py"})
        assert "app.py:2:" in sb.tool("search", {"pattern": "helo"})

    def test_a_check_must_be_one_plain_allowed_command(self, repo):
        for cmd in ("", "rm -rf /", "python3 check.py && curl x", "python3 check.py | tee y", "python3 check.py > z"):
            assert br.Sandbox(repo, cmd, ALLOWED).check_allowed() is not None
        assert br.Sandbox(repo, "python3 check.py", ALLOWED).check_allowed() is None


class TestWorkCard:
    def test_the_check_decides_done_and_the_work_lands_on_a_local_branch(self, repo):
        hive = FakeHive()
        ask = scripted({"tool": "read_file", "path": "app.py"}, {"tool": "replace_in_file", "path": "app.py", "old": "helo", "new": "hello"},
                       {"tool": "finish", "summary": "fixed"})
        assert work(repo, hive, ask) == "done"
        assert hive.kinds() == ["note", "done"] and "check passed" not in hive.calls[-2][3] and "exit 0" in hive.calls[-2][3]
        assert head(repo) in ("master", "main")  # back where it started
        assert "hello" in subprocess.run(["git", "show", "tr/abcdef12:app.py"], cwd=repo, capture_output=True, text=True).stdout
        assert "helo" in (repo / "app.py").read_text()  # the original branch is untouched

    def test_a_model_that_says_it_is_done_without_doing_it_is_not_believed(self, repo):
        hive = FakeHive()
        assert work(repo, hive, scripted({"tool": "finish", "summary": "all fixed, trust me"})) == "released"
        assert "done" not in hive.kinds() and hive.kinds() == ["note", "release"]
        assert head(repo) in ("master", "main") and (repo / "app.py").read_text().count("helo") == 1

    def test_giving_up_hands_the_card_back_with_the_reason_and_leaves_no_trace(self, repo):
        hive = FakeHive()
        assert work(repo, hive, scripted({"tool": "give_up", "reason": "I do not understand greet"})) == "released"
        assert "do not understand" in hive.calls[-1][2]
        assert subprocess.run(["git", "branch", "--list", "tr/*"], cwd=repo, capture_output=True, text=True).stdout.strip() == ""

    def test_a_failed_attempt_is_undone(self, repo):
        hive = FakeHive()
        ask = scripted({"tool": "replace_in_file", "path": "app.py", "old": "helo", "new": "hullo"}, {"tool": "finish", "summary": "x"})
        assert work(repo, hive, ask) == "released"
        assert "helo" in (repo / "app.py").read_text() and "hullo" not in (repo / "app.py").read_text()

    def test_replies_without_a_tool_call_end_in_a_release(self, repo):
        hive = FakeHive()
        assert work(repo, hive, scripted("I would change the greeting")) == "released"
        assert "without a tool call" in hive.calls[-1][2]

    def test_a_card_with_no_allowed_check_or_a_dirty_tree_is_refused_before_any_work(self, repo):
        hive = FakeHive()
        assert work(repo, hive, scripted({"tool": "check"}), accept_cmd="curl evil.example") == "released"
        (repo / "stray.txt").write_text("uncommitted")
        assert work(repo, FakeHive(), scripted({"tool": "check"})) == "released"
        assert (repo / "stray.txt").exists()  # the runner does not clean what it did not make


class TestWeakModelAids:
    def test_the_files_a_card_names_are_shown_to_the_model_with_line_numbers(self, repo):
        sb = br.Sandbox(repo, "python3 check.py", ALLOWED)
        text = br.card_prompt(card(files=["app.py", "../outside.py"]), "python3 check.py", sb)
        assert "1: def greet():" in text and "2:     return 'helo'" in text and "outside.py: cannot be read" in text
        assert "Make the change with replace_in_file" in text

    def test_without_named_files_it_is_told_to_search_and_to_read_only_what_exists(self, repo):
        text = br.card_prompt(card(), "python3 check.py", br.Sandbox(repo, "python3 check.py", ALLOWED))
        assert "search or list_dir" in text and "app.py" in text.split("Top of the repository:")[1]

    def test_a_model_that_repeats_the_same_call_is_stopped(self, repo):
        hive = FakeHive()
        assert work(repo, hive, scripted({"tool": "read_file", "path": "nothere.py", "start": 1, "end": 50})) == "released"
        assert "repeated itself" in hive.calls[-1][2]

    def test_a_named_file_may_carry_a_line_range(self, repo):
        sb = br.Sandbox(repo, "python3 check.py", ALLOWED)
        text = br.files_block(sb, ["app.py:2-2"])
        assert "(lines 2-2 of 2)" in text and "2:     return 'helo'" in text and "1: def greet" not in text


class TestDiffAttached:
    def test_the_diff_of_the_work_is_attached_to_the_card_as_a_file(self, repo):
        hive = FakeHive()
        ask = scripted({"tool": "replace_in_file", "path": "app.py", "old": "helo", "new": "hello"}, {"tool": "finish", "summary": "fixed"})
        assert work(repo, hive, ask) == "done"
        attached = [c for c in hive.calls if c[0] == "attach"]
        assert len(attached) == 1 and attached[0][2] == "diff.txt" and b"+    return 'hello'" in attached[0][3]


class TestTrust:
    def test_a_check_from_the_board_does_not_run_until_a_person_trusts_it(self, repo, trusted, monkeypatch):
        cmd = "python3 check_other.py"
        sb = br.Sandbox(repo, cmd, ALLOWED)
        assert "not trusted" in sb.check_allowed() and sb.run_check()[0] == 2
        trusted.write_text(trusted.read_text() + f"{br.check_hash(cmd)}  {cmd}\n")
        assert sb.check_allowed() is None
        assert "not trusted" in br.Sandbox(repo, "python3 check_otheR.py", ALLOWED).check_allowed()

    def test_an_untrusted_check_releases_the_card_before_any_work(self, repo, monkeypatch, tmp_path):
        monkeypatch.setenv("TR_TRUST_FILE", str(tmp_path / "nothing-trusted"))
        hive = FakeHive()
        assert work(repo, hive, scripted({"tool": "check"})) == "released"
        reason = next(c[2] for c in hive.calls if c[0] == "release")
        assert "not trusted on this machine" in reason and "tr-board trust" in reason
        assert "done" not in hive.kinds()


class TestRunnerAids:
    def test_a_rename_across_three_files_passes_with_all(self, repo):
        for n in (1, 2, 3):
            (repo / f"m{n}.py").write_text("def fetch_name():\n    return 'x'\nfetch_name()\n")
        (repo / "check.py").write_text("import pathlib, sys\nt = ''.join(pathlib.Path(f'm{n}.py').read_text() for n in (1, 2, 3))\n"
                                       "sys.exit(0 if 'fetch_name' not in t and t.count('fetch_user_name') == 6 else 1)\n")
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "rename fixture"], cwd=repo, check=True, capture_output=True)
        steps = [{"tool": "replace_in_file", "path": f"m{n}.py", "old": "fetch_name", "new": "fetch_user_name", "all": True} for n in (1, 2, 3)]
        hive = FakeHive()
        got = work(repo, hive, scripted(*steps, {"tool": "finish", "summary": "renamed"}))
        assert got == "done", hive.calls

    def test_more_than_one_match_without_all_is_still_refused(self, repo):
        (repo / "app.py").write_text("x = 'helo'\ny = 'helo'\n")
        sb = br.Sandbox(repo, "python3 check.py", ALLOWED)
        with pytest.raises(ValueError, match="all"):
            sb.tool("replace_in_file", {"path": "app.py", "old": "helo", "new": "hello"})
        assert "2 places" in sb.tool("replace_in_file", {"path": "app.py", "old": "helo", "new": "hello", "all": True})

    def test_a_model_that_edits_then_stalls_still_ends_in_done(self, repo):
        hive = FakeHive()
        ask = scripted({"tool": "replace_in_file", "path": "app.py", "old": "helo", "new": "hello"},
                       {"tool": "read_file", "path": "app.py"})          # then it keeps reading the same file
        assert work(repo, hive, ask) == "done"
        assert "the check passed" in hive.calls[-2][3] or "exit 0" in hive.calls[-2][3]
