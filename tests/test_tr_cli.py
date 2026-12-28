"""scripts/tr end to end: every command run in-process against a real Hive (uvicorn on a free port), checked on the Hive afterwards.

The Hive is make_hive_app on a temporary database; tr reaches it over HTTP exactly as it does from a shell. HOME, the work folder,
the repos file and the trust file all point into tmp_path, so nothing here reads or writes the real home directory.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

TR = str(Path(__file__).resolve().parent.parent / "scripts" / "tr")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def hive(tmp_path_factory):
    uvicorn = pytest.importorskip("uvicorn")
    from total_recall.hive_server import make_hive_app

    for k in ("HIVE_SECRET", "HIVE_READ_TOKEN", "HIVE_ADMIN_TOKEN"):
        os.environ.pop(k, None)
    db = tmp_path_factory.mktemp("hive") / "hive.db"
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(make_hive_app(str(db)), host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started, "the Hive did not start"
    yield {"url": f"http://127.0.0.1:{port}", "db": str(db)}
    server.should_exit = True
    thread.join(timeout=10)


class Env:
    """The loaded tr module, a runner for its main(), and a small client for checking the Hive."""

    def __init__(self, tr, url, db, tmp, project):
        self.tr, self.url, self.db, self.tmp, self.p = tr, url, db, tmp, project

    def run(self, *argv, stdin=None):
        """Run `tr *argv` in-process: (exit code, stdout, the exit message or '')."""
        out = io.StringIO()
        old = sys.argv, sys.stdout
        sys.argv, sys.stdout = ["tr", *argv], out
        code, msg = 0, ""
        try:
            self.tr.main()
        except SystemExit as e:
            code, msg = (e.code, "") if isinstance(e.code, int) or e.code is None else (1, str(e.code))
            code = code or 0
        finally:
            sys.argv, sys.stdout = old
        return code, out.getvalue(), msg

    def api(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)

    def card(self, title, project=None, **kw):
        body = {"title": title, "project": project or self.p, "description": kw.pop("description", "**Accept.** it works."),
                "priority": kw.pop("priority", 100), "metadata": kw}
        return self.api("POST", "/api/tasks", body)["id"]

    def get(self, tid):
        return self.api("GET", f"/api/tasks/{tid}")

    def comments(self, tid):
        return self.api("GET", f"/api/tasks/{tid}/comments")["results"]


_n = [0]


@pytest.fixture()
def env(hive, tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("TR_REPO_"):
            monkeypatch.delenv(k)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HIVE", hive["url"])
    monkeypatch.setenv("TR_AGENT", "tester")
    monkeypatch.setenv("TR_WORK", str(tmp_path / "work"))
    monkeypatch.setenv("TR_REPOS_FILE", str(tmp_path / "repos.json"))
    monkeypatch.setenv("TR_TRUST_FILE", str(tmp_path / "trust" / "trusted-checks"))
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@t"), ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@t")):
        monkeypatch.setenv(k, v)
    loader = importlib.machinery.SourceFileLoader("tr_cli_under_test", TR)
    tr = importlib.util.module_from_spec(importlib.util.spec_from_loader("tr_cli_under_test", loader))
    loader.exec_module(tr)
    _n[0] += 1
    return Env(tr, hive["url"], hive["db"], tmp_path, f"proj{_n[0]}")


def sh(*args):
    subprocess.run(args, check=True, capture_output=True)


@pytest.fixture()
def repo(env, monkeypatch):
    origin, checkout = env.tmp / "origin.git", env.tmp / "repo"
    sh("git", "init", "-q", "--bare", "-b", "main", str(origin))
    sh("git", "clone", "-q", str(origin), str(checkout))
    (checkout / "README.md").write_text("hello\n")
    sh("git", "-C", str(checkout), "add", ".")
    sh("git", "-C", str(checkout), "commit", "-qm", "first")
    sh("git", "-C", str(checkout), "push", "-q", "origin", "HEAD:main")
    (env.tmp / "repos.json").write_text(json.dumps({env.p: {"path": str(checkout), "base": "origin/main"}}))
    return checkout


# ── help, unknown commands, a Hive that is down ────────────────────────────────────────────────────────────────


def test_bare_tr_prints_the_usage_and_exits_1(env):
    code, _, msg = env.run()
    assert code == 1 and "tr next <project>" in msg and "tr timer <name>" in msg


@pytest.mark.parametrize("argv", [["help"], ["-h"], ["--help"]])
def test_help_prints_the_usage_and_exits_0(env, argv):
    code, out, _ = env.run(*argv)
    assert code == 0 and "tr next <project>" in out and "tr claim <id>" in out and "6 or more characters" in out


def test_an_unknown_command_is_named_with_the_closest_one(env):
    code, out, msg = env.run("nxet", "p")
    assert code == 1 and out == "" and msg.startswith("unknown command 'nxet': did you mean 'next'?")
    code, _, msg = env.run("no-such-command")
    assert code == 1 and "unknown command 'no-such-command'" in msg


@pytest.mark.parametrize("argv", [["next", "p"], ["show", "abcdef12"], ["list"], ["inbox"], ["note", "abcdef12", "x"], ["timer", "t"]])
def test_a_hive_that_is_down_gives_a_clear_message(env, argv):
    env.tr.H = f"http://127.0.0.1:{_free_port()}"
    code, out, msg = env.run(*argv)
    assert code == 1 and "is not answering" in msg and "Nothing was changed" in msg and out == ""


def test_the_script_turns_missing_arguments_into_the_usage_not_a_traceback(env):
    for argv, want in ((["next"], "tr next <project>"), (["show"], "tr show <id>")):
        r = subprocess.run([sys.executable, TR, *argv], capture_output=True, text=True, env={**os.environ, "HIVE": env.url})
        assert r.returncode == 1 and want in r.stderr and "Traceback" not in r.stderr
    r = subprocess.run([sys.executable, TR, "inbox"], capture_output=True, text=True, env={**os.environ, "HIVE": f"http://127.0.0.1:{_free_port()}"})
    assert r.returncode == 1 and "is not answering" in r.stderr and "Traceback" not in r.stderr


def test_usage_for_a_command_and_the_fallback(env):
    assert env.tr.usage_for("opinion").startswith("usage:\n") and "tr opinion <id> <lens> <text>" in env.tr.usage_for("opinion")
    assert env.tr.usage_for("zzz") == env.tr.__doc__


def test_opts_reads_flags_and_booleans(env):
    flags, rest = env.tr.opts(["a", "--agent", "x", "--open", "b", "--budget", "--apply"])
    assert flags == {"agent": "x", "open": True, "budget": True, "apply": True} and rest == ["a", "b"]


# ── claiming and working a card ────────────────────────────────────────────────────────────────────────────────


def test_next_claims_the_card_and_shows_it(env):
    t = env.card("Export the ledger", priority=10, sprint="S1", model_tier="local", model_why="a small edit", accept_cmd="true", size="S")
    code, out, _ = env.run("next", env.p, "--agent", "bot", "--tier", "local")
    assert code == 0 and "# Export the ledger" in out and "model: local: a small edit" in out
    card = env.get(t)
    assert card["status"] == "in-progress" and card["metadata"]["claimed_by"] == "bot"
    code, _, msg = env.run("next", env.p)
    assert code == 1 and "nothing workable" in msg


def test_next_without_a_project_or_with_a_bad_tier(env):
    with pytest.raises(IndexError):
        env.run("next")
    code, _, msg = env.run("next", env.p, "--tier", "galactic")
    assert code == 1 and msg.startswith("422 POST /api/tasks/next") and "tier must be one of" in msg


def test_note_writes_to_the_timeline_with_a_kind(env):
    t = env.card("Note me")
    assert env.run("note", t[:8], "first", "words") == (0, "noted\n", "")
    assert env.run("note", t[:8], "proof", "--kind", "evidence")[0] == 0
    got = [(c["kind"], c["body"], c["author"]) for c in env.comments(t) if c["kind"] != "event"]
    assert ("note", "first words", "tester") in got and ("evidence", "proof", "tester") in got


def test_note_on_an_unknown_card(env):
    code, _, msg = env.run("note", "ffffffff", "hello")
    assert code == 1 and msg == "no card starts with ffffffff"


def test_done_with_evidence_and_with_an_open_blocker(env):
    t = env.card("Finish me")
    code, out, _ = env.run("done", t[:8], "tests", "pass")
    assert code == 0 and out.startswith("in review: a person accepts it") and "no hand-in note" in out and env.get(t)["status"] == "needs-review"
    assert any(c["kind"] == "evidence" and c["body"] == "tests pass" for c in env.comments(t))
    blocker = env.card("Still open")
    waits = env.card("Waits", blocked_by=[blocker])
    code, out, _ = env.run("done", waits[:8])
    assert code == 0 and f"it still waits for {blocker[:8]}" in out and env.get(waits)["status"] == "needs-review"


def test_done_close_closes_outright_for_the_operator(env):
    t = env.card("Close me")
    env.run("next", env.p, "--agent", "bot")
    code, out, _ = env.run("done", t[:8], "--close", "merged", "by", "hand")
    assert code == 0 and out.startswith("done\n") and env.get(t)["status"] == "done"
    assert any(c["kind"] == "evidence" and c["body"] == "merged by hand" for c in env.comments(t))


def test_done_refuses_a_decision_and_a_person_step_by_name(env):
    d = env.card("Pick one", kind="decide", options=[{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], recommended="a")
    for argv in (("done", d[:8], "I pick a"), ("done", d[:8], "--close")):
        code, _, msg = env.run(*argv)
        assert code == 1 and msg.startswith("A decision is a person's: it waits in their inbox")
    assert env.get(d)["status"] == "todo" and not any("I pick a" in c["body"] for c in env.comments(d))
    y = env.card("Rotate the key", kind="you")
    code, _, msg = env.run("done", y[:8])
    assert code == 1 and "A person step is a person's" in msg and env.get(y)["status"] == "todo"
    code, _, msg = env.run("set", d[:8], "status=done")                    # the Hive refuses the generic route too
    assert code == 1 and msg.startswith("403") and "A decision is a person's" in msg


def test_done_on_a_full_unknown_id(env):
    code, _, msg = env.run("done", "f" * 36)
    assert code == 1 and msg == "no card starts with " + "f" * 36


def test_release_gives_the_card_back_with_the_reason(env):
    t = env.card("Hand back")
    env.run("next", env.p, "--agent", "bot")
    code, out, _ = env.run("release", t[:8], "needs", "a", "decision", "--agent", "bot")
    assert code == 0 and out == "released\n"
    card = env.get(t)
    assert card["status"] == "todo" and not card["metadata"].get("claimed_by")
    assert any(c["kind"] == "question" and "needs a decision" in c["body"] for c in env.comments(t))


def test_release_by_someone_who_does_not_hold_it(env):
    t = env.card("Held by bot")
    env.run("next", env.p, "--agent", "bot")
    code, _, msg = env.run("release", t[:8], "not mine", "--agent", "other")
    assert code == 1 and msg.startswith("409 POST") and env.get(t)["status"] == "in-progress"


# ── reading the backlog ────────────────────────────────────────────────────────────────────────────────────────


def test_list_and_its_filters(env):
    a = env.card("Alpha", priority=1, sprint="S1", badge="no-regret", model_tier="local")
    b = env.card("Bravo", priority=2)
    c = env.card("Charlie blocked", priority=3, blocked_by=[b])
    d = env.card("DECIDE the thing", priority=4, options=[{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], recommended="a")
    e = env.card("Echo done", priority=5)
    env.api("PATCH", f"/api/tasks/{e}", {"status": "done"})
    ids = lambda out: {ln.split()[0] for ln in out.splitlines()}  # noqa: E731
    _, out, _ = env.run("list", env.p)
    assert ids(out) == {x[:8] for x in (a, b, c, d, e)} and out.splitlines()[0].startswith(a[:8]) and "S1 no-regret" in out
    assert ids(env.run("list", env.p, "--sprint", "S1")[1]) == {a[:8]}
    assert ids(env.run("list", env.p, "--badge", "no-regret")[1]) == {a[:8]}
    assert ids(env.run("list", env.p, "--tier", "local")[1]) == {a[:8]}
    assert ids(env.run("list", env.p, "--open")[1]) == {x[:8] for x in (a, b, c, d)}
    assert ids(env.run("list", env.p, "--workable")[1]) == {a[:8], b[:8]}
    assert {a[:8], b[:8]} <= ids(env.run("list")[1])


def test_list_workable_with_a_person_s_token_keeps_the_board(env, monkeypatch):
    """--workable used to ask for every board as well, which a person's token may not: 400 "say which board" (fresh-eyes S19)."""
    from total_recall import people
    a = env.card("Mine", priority=1)
    other = env.card("Elsewhere", project=env.p + "-other")
    env.card("Waits elsewhere", priority=2, blocked_by=[other])
    _, token = people.add_person(env.db, name="Sam", role=people.MAINTAINER, projects=[env.p, "unrelated"])
    monkeypatch.setattr(env.tr, "TOKEN", token)
    code, out, msg = env.run("list", env.p, "--workable")
    assert code == 0 and msg == "" and {ln.split()[0] for ln in out.splitlines()} == {a[:8]}


def test_claim_a_named_card(env):
    a, b = env.card("First", priority=1), env.card("Second", priority=2)
    code, out, _ = env.run("claim", b[:8], "--agent", "bot")
    assert code == 0 and out.startswith("# Second")
    held = env.get(b)
    assert held["status"] == "in-progress" and held["metadata"]["claimed_by"] == "bot" and held["metadata"]["lease_expires"] > time.time()
    assert env.get(a)["status"] == "todo"
    code, _, msg = env.run("claim", b[:8], "--agent", "someone-else")
    assert code == 1 and msg.startswith("409") and "held by bot" in msg
    assert env.run("claim", b[:8], "--agent", "bot")[0] == 0                   # its own claim again: the lease is renewed
    blocker = env.card("Blocker")
    waits = env.card("Waits", blocked_by=[blocker])
    code, out, _ = env.run("claim", waits[:8])
    assert code == 0 and out.startswith(f"warning: it still waits for {blocker[:8]}")
    d = env.card("Pick", kind="decide", options=[{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], recommended="a")
    code, _, msg = env.run("claim", d[:8])
    assert code == 1 and msg.startswith("422") and "person" in msg
    code, _, msg = env.run("claim")
    assert code == 1 and "tr claim <id>" in msg


def test_block_and_unblock_with_short_ids(env):
    t, b1, b2 = env.card("Wind"), env.card("Aiming"), env.card("Turns")
    code, out, _ = env.run("block", t[:8], b1[:6], b2[:8])
    assert code == 0 and out == f"{t[:8]} waits for {b1[:8]}, {b2[:8]}\n" and env.get(t)["metadata"]["blocked_by"] == [b1, b2]
    assert env.run("block", t[:8], b1[:8])[1] == f"{t[:8]} waits for {b1[:8]}, {b2[:8]}\n"        # no duplicates
    assert set(env.get(t)["open_blockers"]) == {b1, b2}
    code, out, _ = env.run("unblock", t[:8], b1[:8])
    assert code == 0 and out == f"{t[:8]} waits for {b2[:8]}\n" and env.get(t)["metadata"]["blocked_by"] == [b2]
    code, _, msg = env.run("unblock", t[:8], b1[:8])
    assert code == 1 and msg == f"{t[:8]} does not wait for {b1[:8]}"
    code, _, msg = env.run("block", t[:8], t[:8])
    assert code == 1 and "cannot wait for itself" in msg
    code, _, msg = env.run("block", t[:8], "abc")
    assert code == 1 and "6 or more characters" in msg
    code, _, msg = env.run("block", t[:8])
    assert code == 1 and "tr block <id>" in msg
    env.run("unblock", t[:8], b2[:8])
    assert env.get(t)["metadata"].get("blocked_by") in ([], None)


def test_find_matches_every_word_in_the_title(env):
    t = env.card("Zebra crossing lights")
    env.card("Zebra stripes")
    _, out, _ = env.run("find", "zebra", "LIGHTS")
    assert out.split()[0] == t[:8] and f"[{env.p}]" in out


def test_show_prints_the_whole_card(env, tmp_path):
    blocker = env.card("The blocker")
    t = env.card("Show everything", sprint="S2", epic="E", kind="decide", blocked_by=[blocker],
                 vision=[{"label": "target", "url": "http://v/x.html"}],
                 options=[{"key": "a", "label": "Option A"}, {"key": "b", "label": "Option B"}], recommended="a")
    after = env.card("After it", blocked_by=[t])
    env.api("POST", f"/api/tasks/{t}/comments", {"author": "ann", "kind": "question", "body": "Which one?"})
    shot = tmp_path / "s.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    env.run("attach", t[:8], str(shot), "the screen")
    code, out, _ = env.run("show", t[:8])
    assert code == 0 and out.startswith(f"# Show everything\n{t}  todo  priority 100")
    assert "sprint=S2" in out and "kind=decide" in out
    assert f"waits for: {blocker[:8]} The blocker" in out and f"unblocks: {after[:8]} After it" in out
    assert "vision: target  http://v/x.html" in out and "option a (recommended): Option A" in out and "option b: Option B" in out
    assert "--- question by ann\nWhich one?" in out and "attached: s.png  the screen" in out
    env.api("POST", f"/api/tasks/{t}/decide", {"choice": "b", "text": "cheaper", "by": "ann"})
    assert "DECIDED: Option B  cheaper" in env.run("show", t)[1]


def test_show_an_unknown_or_too_short_id(env):
    code, _, msg = env.run("show", "ffffffff")
    assert code == 1 and msg == "no card starts with ffffffff"
    for short in ("ab", "eae15"):
        code, _, msg = env.run("show", short)
        assert code == 1 and msg == f"no card {short}: a short id needs 6 or more characters (the first 8 that the board shows work)"


def test_events_lists_the_ledger_of_a_card(env):
    t = env.card("Ledger me")
    env.run("next", env.p, "--agent", "bot")
    env.run("done", t[:8])
    code, out, _ = env.run("events", t[:8])
    assert code == 0 and out.strip() and all(len(ln.split()) >= 4 for ln in out.splitlines())
    code, _, msg = env.run("events", "ffffffff")
    assert code == 1 and "no card starts with ffffffff" in msg


def test_context_prints_the_pack_inside_the_budget(env):
    t = env.card("Pack me", description="**Accept.** the pack names this line.")
    code, out, _ = env.run("context", t[:8], "--budget", "4000")
    assert code == 0 and "the pack names this line" in out
    code, _, msg = env.run("context")
    assert code == 1 and "tr context <id>" in msg
    code, _, msg = env.run("context", t[:8], "--budget", "10")
    assert code == 1 and "budget must be between" in msg


def test_context_with_a_budget_that_is_not_a_number(env):
    t = env.card("Pack me badly")
    code, _, msg = env.run("context", t[:8], "--budget", "lots")
    assert code == 1 and "--budget" in msg


def test_schema_prints_json(env):
    code, out, _ = env.run("schema")
    assert code == 0 and isinstance(json.loads(out), dict)


def test_lint_reports_problems_and_exits_by_errors(env, monkeypatch):
    env.card("Fine card")
    env.card("Bad card", blocked_by=["f" * 36])
    want = env.api("GET", f"/api/lint?project={env.p}")
    code, out, _ = env.run("lint", env.p)
    assert f"{want['cards']} cards, {want['with_problems']} with problems: {want['errors']} errors" in out
    assert code == (1 if want["errors"] else 0) and want["with_problems"] >= 1
    first = want["problems"][0]
    assert f"{first['id'][:8]} [{env.p}]" in out and first["problems"][0]["field"] in out
    monkeypatch.setenv("TR_PROJECTS", "nobody-here")
    assert env.run("lint") == (0, "0 cards, 0 with problems: 0 errors, 0 warnings\n", "")


# ── editing and creating ───────────────────────────────────────────────────────────────────────────────────────


def test_set_edits_top_fields_and_metadata(env):
    t = env.card("Old title", sprint="S1")
    code, out, _ = env.run("set", t[:8], "title=New title", "priority=7", "sprint=null", 'tags=["a","b"]', "size=M", "note={bad")
    assert code == 0 and "New title" in out
    card = env.get(t)
    assert card["title"] == "New title" and card["priority"] == 7 and card["metadata"]["tags"] == ["a", "b"]
    assert card["metadata"]["size"] == "M" and card["metadata"]["note"] == "{bad" and not card["metadata"].get("sprint")


def test_set_with_a_priority_that_is_not_a_number(env):
    t = env.card("Priority words")
    code, _, msg = env.run("set", t[:8], "priority=high")
    assert code == 1 and "priority" in msg and env.get(t)["priority"] == 100


def test_set_an_invalid_status_is_refused(env):
    t = env.card("Bad status")
    code, _, msg = env.run("set", t[:8], "status=nonsense")
    assert code == 1 and msg.startswith("422 PATCH") and env.get(t)["status"] == "todo"


def test_new_creates_a_card(env):
    code, out, _ = env.run("new", env.p, "A brand new card", "sprint=S1", "priority=42", "description=**Accept.** yes")
    assert code == 0 and "A brand new card" in out
    card = env.get(out.split()[0])
    assert card["priority"] == 42 and card["description"] == "**Accept.** yes"
    assert card["metadata"] == {**card["metadata"], "project": env.p, "sprint": "S1", "created_by": "tester"}
    code, out, _ = env.run("new", env.p, "Default priority", "--agent", "bot")
    assert env.get(out.split()[0])["priority"] == 260 and env.get(out.split()[0])["metadata"]["created_by"] == "bot"


def test_boards_new_list_and_archive(env):
    name = f"{env.p}-board"
    code, out, _ = env.run("board", "new", name, "--title", "A board of its own", "--description", "made from the shell")
    assert code == 0 and f"created {name}: A board of its own" in out and f"tr-board new {name}" in out
    code, out, _ = env.run("boards")
    assert code == 0 and name in out and "0 cards" in out.split(name, 1)[1].splitlines()[0] and "made from the shell" in out
    env.card("First card", project=name)
    assert "1 card " in env.run("boards")[1].split(name, 1)[1].splitlines()[0]
    code, out, _ = env.run("board", "archive", name)
    assert code == 0 and "archived" in out and name not in env.run("boards")[1]
    assert name in env.run("boards", "--archived")[1]
    assert "back in the picker" in env.run("board", "unarchive", name)[1]
    code, _, msg = env.run("board", "new", name)
    assert code == 1 and "409" in msg and "already" in msg
    code, _, msg = env.run("board", "new", "Bad Name")
    assert code == 1 and "422" in msg
    code, _, msg = env.run("board", "rename", name)
    assert code == 1 and "tr board new" in msg


def test_board_access_share_and_unshare(env):
    from total_recall import people
    name = f"{env.p}-shared"
    assert env.run("board", "new", name)[0] == 0
    people.add_person(env.db, "Vic Viewer", people.VIEWER, ["elsewhere"], login="vic@x.com")
    code, out, _ = env.run("board", "access", name)
    assert code == 0 and name in out and "vic@x.com" in out.split("could add:", 1)[1]
    code, out, _ = env.run("board", "share", name, "vic@x.com")
    assert code == 0 and "shared with vic@x.com" in out and "Shared with this board" in out
    assert name in people.by_login(env.db, "vic@x.com")["projects"]
    code, out, _ = env.run("board", "unshare", name, "vic@x.com")
    assert code == 0 and "no longer shared with vic@x.com" in out
    assert people.by_login(env.db, "vic@x.com")["projects"] == ["elsewhere"]
    code, _, msg = env.run("board", "share", name, "nobody@x.com")
    assert code == 1 and "422" in msg and "People page" in msg


def test_attach_uploads_the_file(env, tmp_path):
    t = env.card("Attach here")
    f = tmp_path / "notes.txt"
    f.write_text("hello")
    code, out, _ = env.run("attach", t[:8], str(f), "a", "caption")
    assert code == 0 and out.startswith("attached notes.txt: ![a caption](/attachments/")
    got = env.api("GET", f"/api/tasks/{t}/attachments")["results"]
    assert [(a["name"], a["caption"]) for a in got] == [("notes.txt", "a caption")]


def test_attach_a_file_that_does_not_exist(env, tmp_path):
    t = env.card("Attach nothing")
    code, _, msg = env.run("attach", t[:8], str(tmp_path / "missing.png"))
    assert code == 1 and "missing.png" in msg
    assert env.api("GET", f"/api/tasks/{t}/attachments")["results"] == []


# ── the person on the loop ─────────────────────────────────────────────────────────────────────────────────────


def test_decisions_lists_waiting_and_decided(env):
    w = env.card("Pick a colour", kind="decide", options=[{"key": "r", "label": "Red"}, {"key": "g", "label": "Green"}], recommended="g")
    d = env.card("the font")   # a decision from before the Hive refused one without options
    with sqlite3.connect(env.db) as db:
        db.execute("UPDATE tasks SET title = 'DECIDE the font' WHERE id = ?", (d,))
    env.card("Not a decision")
    dd = env.card("Pick a size", kind="decide", options=[{"key": "s", "label": "Small"}, {"key": "l", "label": "Large"}], recommended="s")
    env.api("POST", f"/api/tasks/{dd}/decide", {"choice": "l", "text": "readable"})
    _, out, _ = env.run("decisions", env.p)
    assert f"WAITING  {w[:8]} Pick a colour" in out and "(recommended: g)" in out
    assert f"WAITING  {d[:8]} DECIDE the font" in out and "(recommended: no options yet)" in out
    assert f"decided  {dd[:8]} Pick a size" in out and "->  Large  readable" in out and "Not a decision" not in out


def test_inbox_shows_what_waits_and_who_works(env):
    env.card("Pick one", kind="decide", options=[{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], recommended="a")
    w = env.card("Being worked", priority=1)
    env.run("next", env.p, "--agent", "bot")
    code, out, _ = env.run("inbox", env.p)
    want = env.api("GET", f"/api/inbox?project={env.p}")
    assert code == 0 and out.startswith(f"{len(want['items'])} waiting on you") and len(want["items"]) >= 1
    assert "Pick one" in out and f"WORKING  {w[:8]} Being worked" in out and "bot" in out
    assert env.run("inbox")[0] == 0


def test_groom_lists_the_queue(env):
    env.card("Needs refining", description="")
    want = env.api("GET", f"/api/groom?project={env.p}")["queue"]
    code, out, _ = env.run("groom", env.p)
    assert code == 0 and len(out.splitlines()) == len(want)
    assert all(i["id"][:8] in out for i in want)
    assert env.run("groom")[0] == 0


def test_opinion_posts_through_a_lens(env):
    t = env.card("Opine")
    assert env.run("opinion", t[:8], "UX", "too", "many", "tabs") == (0, "opinion posted\n", "")
    assert any(c["kind"] == "opinion" and c["body"] == "Lens: ux\n\ntoo many tabs" for c in env.comments(t))
    code, _, msg = env.run("opinion", t[:8], "ux")
    assert code == 1 and "tr opinion <id> <lens> <text>" in msg


def _age(env, tid, days):
    conn = sqlite3.connect(env.db)
    conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (time.time() - days * 86400, tid))
    conn.commit()
    conn.close()


def test_shelf_dry_then_apply_and_unshelve(env):
    old = env.card("Forgotten work")
    env.card("Fresh work")
    _age(env, old, 90)
    code, out, _ = env.run("shelf", env.p, "--days", "30")
    assert code == 0 and "would move 1 card(s) to the later shelf (add --apply)" in out and old[:8] in out
    assert not env.get(old)["metadata"].get("shelf")
    code, out, _ = env.run("shelf", env.p, "--apply")
    assert "moved 1 card(s)" in out and env.get(old)["metadata"]["shelf"] == "later"
    assert env.run("unshelve", old[:8]) == (0, "back from the shelf\n", "")
    assert not env.get(old)["metadata"].get("shelf")
    code, _, msg = env.run("shelf", env.p, "--days", "0")
    assert code == 1 and "days must be at least 1" in msg


def test_unshelve_an_unknown_card(env):
    code, _, msg = env.run("unshelve", "ffffffff")
    assert code == 1 and "no card starts with ffffffff" in msg


def test_ladder_prints_levels(env):
    t = env.card("Climb")
    env.run("next", env.p, "--agent", "bot")
    env.run("done", t[:8], "ok")
    code, out, _ = env.run("ladder", env.p)
    want = env.api("GET", f"/api/ladder?project={env.p}")
    assert code == 0 and out.splitlines()[-1].startswith("Levels: ") and len(out.splitlines()) == 2 * len(want["rows"]) + 1
    assert env.run("ladder")[0] == 0


# ── pull requests ──────────────────────────────────────────────────────────────────────────────────────────────


def test_link_and_prs(env):
    t = env.card("Has a PR")
    assert env.run("prs", env.p)[1] == "No open pull request is linked to a card.\n"
    code, out, _ = env.run("link", t[:8], "acme/widgets#12")
    assert code == 0 and out == f"linked: 1 pull request(s) on {t[:8]}\n"
    env.run("link", t[:8], "https://github.com/acme/widgets/pull/13")
    prs = env.get(t)["metadata"]["prs"]
    assert [(p["repo"], p["number"]) for p in prs] == [("acme/widgets", 12), ("acme/widgets", 13)]
    code, out, _ = env.run("prs", env.p)
    assert out.startswith("2 open pull request(s) on cards") and "acme/widgets#12" in out and f"card {t[:8]}" in out
    code, _, msg = env.run("link", t[:8])
    assert code == 1 and "tr link <id>" in msg


# ── timers and reports ─────────────────────────────────────────────────────────────────────────────────────────


def test_timer_start_ask_and_report(env):
    name = f"loop-{env.p}"
    code, out, _ = env.run("timer", name, "50")
    assert code == 0 and out.startswith(f"{name}: 0") and "min left" in out and "EXPIRED" not in out
    assert env.run("timer", name)[1].startswith(f"{name}: ")
    t = env.card("Worked in the loop")
    env.run("next", env.p, "--agent", "tester")
    env.run("done", t[:8])
    code, out, _ = env.run("report", name)
    # handed in for review counts as the loop's finished work, marked as waiting for a person
    assert code == 0 and f"Loop report: {name}" in out and f"`{t[:8]}` Worked in the loop _by tester_ (in review)" in out
    sprint = env.card("Sprint map")
    code, out, _ = env.run("report", name, sprint[:8])
    assert code == 0 and out.startswith("handover written: 1 done")
    assert any(c["kind"] == "handover" and name in c["body"] for c in env.comments(sprint))


def test_timer_that_ran_out_says_stop(env):
    name = f"short-{env.p}"
    env.run("timer", name, "0.0001")
    time.sleep(0.05)
    assert "EXPIRED, stop" in env.run("timer", name)[1]


def test_the_report_names_the_open_pull_requests_that_no_card_does(env):
    """The merge order of one night was only in a chat: a pull request on no card is one that nobody waits for."""
    from total_recall import board_settings, merge_queue

    name = f"loop-{env.p}"
    env.run("timer", name, "5")
    c = env.card("Has its pull request", prs=[{"repo": "o/r", "number": 1, "url": "https://github.com/o/r/pull/1", "state": "green"}])
    assert c
    first = env.run("report", name)[1]
    assert "that no card names" not in first and "GitHub was not asked in the last hour" in first
    prs = [{"repo": "o/r", "number": n, "url": f"https://github.com/o/r/pull/{n}", "title": f"Change {n}", "state": "green", "base": "main", "head": f"b{n}"}
           for n in (1, 2)]
    env.api("POST", "/api/prs", {"repos": ["o/r"], "prs": prs})
    try:
        out = env.run("report", name)[1]
        assert "Open pull requests that no card names (1)" in out and "o/r#2 Change 2" in out and "o/r#1" not in out
        assert "GitHub was not asked" not in out
    finally:
        board_settings.put(env.db, merge_queue.PRS, {}, "test")  # one Hive for the whole file: the next test finds it as new


def test_timer_and_report_failures(env):
    code, _, msg = env.run("timer", "never-started")
    assert code == 1 and msg.startswith("404 GET /api/timers/never-started")
    code, _, msg = env.run("timer", "x", "lots")
    assert code == 1 and msg.startswith("422 POST")
    code, _, msg = env.run("report", "never-started")
    assert code == 1 and "404" in msg


def test_timer_names_with_spaces(env):
    code, out, msg = env.run("timer", "night loop", "30")
    assert code == 0 and out.startswith("night loop: "), msg
    assert env.run("timer", "night loop")[1].startswith("night loop: ")


# ── trust: a person at a terminal ──────────────────────────────────────────────────────────────────────────────


class _Tty(io.StringIO):
    def isatty(self):
        return True


def test_trust_list_when_nothing_is_trusted(env):
    assert env.run("trust", "--list") == (0, "nothing trusted yet\n", "")
    assert env.run("trust")[1] == "nothing trusted yet\n"


def test_trust_refuses_a_card_without_a_check_and_a_pipe(env, monkeypatch):
    bare = env.card("No check")
    code, _, msg = env.run("trust", bare[:8])
    assert code == 1 and "names no check" in msg
    t = env.card("Has a check", accept_cmd="pytest -q tests/x.py")
    monkeypatch.setattr(sys, "stdin", io.StringIO("yes\n"))
    code, out, msg = env.run("trust", t[:8])
    assert code == 1 and "pytest -q tests/x.py" in out and "trust needs a person" in msg
    assert not Path(os.environ["TR_TRUST_FILE"]).exists()


def test_trust_at_a_terminal(env, monkeypatch):
    t = env.card("Trust me", accept_cmd="make check")
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr("builtins.input", lambda prompt="": "no")
    code, _, msg = env.run("trust", t[:8])
    assert code == 1 and msg == "Not trusted." and not Path(os.environ["TR_TRUST_FILE"]).exists()
    monkeypatch.setattr("builtins.input", lambda prompt="": " YES ")
    code, out, _ = env.run("trust", t[:8])
    assert code == 0 and out.endswith("trusted\n") and "    make check" in out
    path = Path(os.environ["TR_TRUST_FILE"])
    lines = path.read_text().splitlines()
    assert len(lines) == 1 and lines[0].endswith("  make check") and oct(path.stat().st_mode)[-3:] == "600"
    assert any(c["author"] == "tr trust" and "make check" in c["body"] for c in env.comments(t))
    assert "make check" in env.run("trust", "--list")[1]


# ── start, where, clean: worktrees ─────────────────────────────────────────────────────────────────────────────


def test_start_no_open_makes_the_tree_and_claims(env, repo):
    t = env.card("Add the export button", description="**Accept.** the button exports a CSV.")
    code, out, _ = env.run("start", t[:8], "--no-open", "--headless", "--model", "sonnet", "--agent", "bot")
    tree = str(env.tmp / "work" / env.p / f"{t[:8]}-add-the-export-button")
    assert code == 0 and out.startswith(f"made {tree} on tr/{t[:8]}-add-the-export-button; claimed for bot")
    assert 'to open it, run: claude -p --model sonnet "<first message' in out
    card = env.get(t)
    assert card["status"] == "in-progress" and card["metadata"]["worktree"] == tree and card["branch"] == f"tr/{t[:8]}-add-the-export-button"
    assert "exports a CSV" in Path(tree, ".tr", "context.md").read_text()
    assert env.run("where", t[:8]) == (0, tree + "\n", "")
    code, out, _ = env.run("start", t[:8], "--no-open", "--agent", "bot")        # the same agent picks its own card up again
    assert out.startswith(f"reusing {tree}") and "to open it, run: claude \"<first" in out
    assert (repo / ".git" / "info" / "exclude").read_text().count(".tr/") == 1


def test_start_opens_claude_in_the_tree(env, repo, monkeypatch):
    t = env.card("Open claude")
    seen = {}
    here = os.getcwd()
    monkeypatch.setattr(env.tr.os, "chdir", lambda p: seen.setdefault("cwd", p))
    monkeypatch.setattr(env.tr.os, "execvp", lambda f, args: seen.setdefault("exec", args))
    try:
        code, _, _ = env.run("start", t[:8], "--model", "opus")
    finally:
        os.chdir(here)
    assert code == 0 and seen["cwd"] == env.get(t)["metadata"]["worktree"]
    assert seen["exec"][:3] == ["claude", "--model", "opus"] and seen["exec"][3].startswith(f"You are working card {t[:8]}")


def test_start_reuses_an_existing_branch(env, repo):
    t = env.card("Branch exists")
    sh("git", "-C", str(repo), "branch", f"tr/{t[:8]}-branch-exists")
    (repo / ".git" / "info" / "exclude").unlink(missing_ok=True)
    code, out, _ = env.run("start", t[:8], "--no-open")
    assert code == 0 and out.startswith("made ") and env.get(t)["branch"] == f"tr/{t[:8]}-branch-exists"
    assert (repo / ".git" / "info" / "exclude").read_text().split() == [".tr/"]


def test_start_refusals(env, repo):
    code, _, msg = env.run("start")
    assert code == 1 and "tr start <id>" in msg
    d = env.card("Decide it", kind="decide", options=[{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], recommended="a")
    code, _, msg = env.run("start", d[:8], "--no-open")
    assert code == 1 and "a decision or a person step" in msg and env.get(d)["status"] == "todo"
    done = env.card("Already done")
    env.api("PATCH", f"/api/tasks/{done}", {"status": "done"})
    code, _, msg = env.run("start", done[:8], "--no-open")
    assert code == 1 and "is done" in msg
    other = env.card("Elsewhere", project="nowhere-" + env.p)
    code, _, msg = env.run("start", other[:8], "--no-open")
    assert code == 1 and "No repository is set for project" in msg and env.get(other)["status"] == "todo"


def test_start_never_takes_a_card_someone_else_holds(env, repo):
    held = env.card("Someone else's card")
    env.api("PATCH", f"/api/tasks/{held}", {"status": "in-progress", "metadata": {"claimed_by": "claude (Alice)", "lease_expires": time.time() + 3600}})
    code, _, msg = env.run("start", held[:8], "--no-open")
    assert code == 1 and "is held by claude (Alice)" in msg
    assert env.get(held)["metadata"]["claimed_by"] == "claude (Alice)"          # untouched
    env.api("PATCH", f"/api/tasks/{held}", {"metadata": {"lease_expires": time.time() - 60}})
    code, _, _ = env.run("start", held[:8], "--no-open")                      # a lease that ran out is free to take
    assert code == 0


def test_repo_lookup_from_the_environment_and_a_plain_path(env, monkeypatch, tmp_path):
    monkeypatch.setenv("TR_REPO_MY_PROJ", "~/x")
    assert env.tr.repo_and_base("my-proj") == (os.path.expanduser("~/x"), "origin/main")
    (tmp_path / "repos.json").write_text(json.dumps({"plain": "/some/where"}))
    assert env.tr.repo_of("plain") == "/some/where"
    (tmp_path / "repos.json").write_text("{not json")
    with pytest.raises(SystemExit):
        env.tr.repo_of("plain")


def test_where_without_a_tree(env):
    t = env.card("No tree")
    assert env.run("where", t[:8]) == (0, "no worktree\n", "")


def test_clean_removes_done_and_merged_trees_only(env, repo):
    done, open_ = env.card("Done and merged"), env.card("Still open")
    env.run("start", done[:8], "--no-open")
    env.run("start", open_[:8], "--no-open")
    (env.tmp / "work" / env.p / "not-a-card").mkdir()
    (env.tmp / "work" / env.p / "deadbeef-unknown" / ".tr").mkdir(parents=True)
    env.run("done", done[:8])
    tree = env.get(done)["metadata"]["worktree"]
    code, out, _ = env.run("clean", "--dry-run")
    assert code == 0 and out == f"would remove 1 worktree(s)\n  {tree}\n" and os.path.isdir(tree)
    code, out, _ = env.run("clean")
    assert out.startswith("removed 1 worktree(s)") and not os.path.isdir(tree)
    assert os.path.isdir(env.get(open_)["metadata"]["worktree"])


def test_git_failure_is_a_message(env, tmp_path):
    with pytest.raises(SystemExit) as e:
        env.tr.git(str(tmp_path), "log")
    assert str(e.value).startswith("git log:")


# ── compile-memory ─────────────────────────────────────────────────────────────────────────────────────────────


def test_compile_memory_dry_run_check_and_write(env, tmp_path):
    d = env.card("Pick a store", kind="decide", options=[{"key": "s", "label": "SQLite"}, {"key": "p", "label": "Postgres"}], recommended="s")
    env.api("POST", f"/api/tasks/{d}/decide", {"choice": "s", "text": "one file is enough"})
    t = env.card("Shipped work")
    env.api("POST", f"/api/tasks/{t}/comments", {"author": "bot", "kind": "handover", "body": "Lesson: run the suite in Docker."})
    env.api("PATCH", f"/api/tasks/{t}", {"status": "done"})
    agents = tmp_path / "AGENTS.md"
    agents.write_text("# Rules\n")
    code, out, _ = env.run("compile-memory", env.p, "--file", str(agents), "--dry-run")
    assert code == 0 and "SQLite" in out and "--- diff ---" in out and agents.read_text() == "# Rules\n"
    code, out, _ = env.run("compile-memory", env.p, "--file", str(agents), "--check")
    assert code == 1 and "out of date" in out
    code, out, _ = env.run("compile-memory", env.p, "--file", str(agents))
    assert code == 0 and out.endswith("updated\n") and "SQLite" in agents.read_text() and agents.read_text().startswith("# Rules")
    assert env.run("compile-memory", env.p, "--file", str(agents))[1].endswith("unchanged\n")
    assert env.run("compile-memory", env.p, "--file", str(agents), "--check") == (0, f"{agents}: up to date\n", "")
    assert env.run("compile-memory", env.p, "--file", str(agents), "--dry-run")[1].endswith("no change\n")


def test_compile_memory_into_the_repo_and_without_one(env, repo):
    code, out, _ = env.run("compile-memory", env.p)
    assert code == 0 and out.startswith(str(repo / "AGENTS.md")) and (repo / "AGENTS.md").exists()
    code, _, msg = env.run("compile-memory", "no-repo-" + env.p)
    assert code == 1 and "No repository is set" in msg


def test_export_a_board_as_data_and_as_a_document(env, tmp_path):
    a = env.card("Alpha export", priority=1)
    _, out, _ = env.run("export", env.p)
    assert any(c["id"] == a for c in json.loads(out)["cards"])
    _, out, _ = env.run("export", env.p, "--markdown")
    assert out.startswith(f"# {env.p}") and "### Alpha export" in out
    code, out, _ = env.run("export", env.p, "--markdown", "--out", str(tmp_path / "b.md"))
    assert code == 0 and (tmp_path / "b.md").read_text().startswith(f"# {env.p}")


def test_routines_make_one_card_when_a_command_s_output_changes_and_none_while_it_is_open(env, tmp_path, monkeypatch):
    fake = tmp_path / "release.txt"
    fake.write_text("v0.48\n")
    cfg = tmp_path / "routines.json"
    cfg.write_text(json.dumps([{"name": "forge-release", "project": env.p, "title": "Adopt forge {output}", "body": "**Accept.** adopted {output}",
                                "trigger": f"cat {fake}", "metadata": {"sprint": "later"}}]))
    monkeypatch.setenv("TR_ROUTINES_FILE", str(cfg))
    monkeypatch.setenv("TR_ROUTINES_STATE", str(tmp_path / "state" / "routines.json"))

    def mine():
        return [t for t in env.api("GET", f"/api/tasks?limit=2000&project={env.p}")["results"] if (t.get("metadata") or {}).get("routine") == "forge-release"]

    code, out, _ = env.run("routines")                       # the first look only records what is there
    assert code == 0 and "baseline" in out and mine() == []
    code, out, _ = env.run("routines")                       # nothing changed
    assert mine() == []
    fake.write_text("v0.49\n")
    code, out, _ = env.run("routines", "--dry-run")          # a dry run changes nothing, not even what was seen
    assert "would make" in out and mine() == []
    code, out, _ = env.run("routines")
    cards = mine()
    assert code == 0 and len(cards) == 1 and cards[0]["title"] == "Adopt forge v0.49" and "adopted v0.49" in cards[0]["description"]
    assert cards[0]["metadata"]["sprint"] == "later"
    env.run("routines")                                      # again: none while the card is open
    fake.write_text("v0.50\n")
    code, out, _ = env.run("routines")
    assert len(mine()) == 1 and "still open" in out
    env.api("PATCH", f"/api/tasks/{cards[0]['id']}", {"status": "done"})
    fake.write_text("v0.51\n")
    env.run("routines")
    assert len(mine()) == 2


def test_a_routine_schedule_is_due_once_per_period_and_a_failing_trigger_is_not_a_change():
    import datetime as dt
    sys.path.insert(0, str(Path(TR).parent.parent / "src"))
    from total_recall import routines as rt
    d = dt.date
    assert rt.period_key("daily", d(2026, 12, 16)) == "2026-12-16"
    assert rt.period_key("weekly:mon", d(2026, 12, 16)) == "2026-12-14"   # a Wednesday: Monday's occurrence
    assert rt.period_key("monthly:15", d(2026, 12, 16)) == "2026-12-15"
    assert rt.period_key("monthly:20", d(2026, 12, 16)) == "2026-11-20"
    assert rt.period_key("monthly:31", d(2026, 12, 1)) == "2026-11-30"
    assert rt.period_key("hourly", d(2026, 12, 16)) is None
    made = []

    def call(method, path, body=None):
        if method == "GET":
            return {"results": []}
        made.append(body)
        return {"id": "a" * 36}

    state = {}
    r = [{"name": "dep", "project": "p", "title": "weekly check {date}", "schedule": "weekly:mon", "trigger": "x"}]
    assert rt.run(r, state, call, d(2026, 12, 16), trigger=lambda c: None)[0].startswith("dep: the trigger failed")
    assert len(made) == 1 and made[0]["title"] == "weekly check 2026-12-16"      # the schedule still made its card
    rt.run(r, state, call, d(2026, 12, 17), trigger=lambda c: None)               # same week: not again
    assert len(made) == 1
    rt.run(r, state, call, d(2026, 12, 21), trigger=lambda c: None)               # the next Monday
    assert len(made) == 2
def test_attempts_are_recorded_with_their_reason_and_counted_per_model(env):
    def post(**kw):
        return env.tr.call("POST", "/api/attempts", {"card": "c1", "provider": "ollama", "tier": "local", **kw})

    model = f"local-7b-{env.p}"
    post(model=model, outcome="fail", reason="hallucinated a file that does not exist", steps=9, seconds=140)
    post(model=model, outcome="fail", reason="a wrong fix: the test still fails", steps=14, seconds=200)
    post(model=model, outcome="pass", steps=7, seconds=95)
    post(model=f"other-{env.p}", outcome="pass", steps=3, tier="frontier")
    failed = [a for a in env.api("GET", f"/api/attempts?model={model}")["results"] if a["outcome"] == "fail"]
    assert {a["reason"] for a in failed} == {"hallucinated a file that does not exist", "a wrong fix: the test still fails"}
    code, out, _ = env.run("attempts", "--model", model)
    assert code == 0 and model in out and "tries   3" in out and "passes   1" in out and "median steps 9" in out
    code, out, _ = env.run("attempts")
    assert f"other-{env.p}" in out and model in out


def test_a_failed_attempt_without_a_reason_or_with_a_wrong_outcome_is_refused(env):
    for body in ({"card": "c", "model": "m", "outcome": "fail"}, {"card": "c", "model": "m", "outcome": "maybe", "reason": "x"},
                 {"card": "", "model": "m", "outcome": "pass"}, {"card": "c", "model": "m", "outcome": "pass", "tier": "huge"}):
        with pytest.raises(SystemExit) as e:
            env.tr.call("POST", "/api/attempts", body)
        assert "422" in str(e.value)
TAG_ROUTES = ("/api/tagged/{tag} cannot address a tag like \"cc/value\".\n\n**Accept:** a slashed tag round-trips store→tagged.\n\n"
              "**Do.** In `src/total_recall/hive_server.py`, change the route decorator `@app.get(\"/api/tagged/{tag}\", ...)` to "
              "`@app.get(\"/api/tagged/{tag:path}\", ...)`. Change nothing else.\n")
TAG_CHECK = "scripts/test.sh tests/test_hive.py -q -k a_tag_with_a_slash"


def _trust(env, cmd):
    import hashlib
    p = Path(os.environ["TR_TRUST_FILE"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"{hashlib.sha256(cmd.encode()).hexdigest()}  {cmd}\n")


def test_ready_says_a_specific_card_is_ready_and_lists_what_a_vague_one_lacks(env):
    _trust(env, TAG_CHECK)
    tag = env.card("Tag routes 404 on tags containing slashes", description=TAG_ROUTES, size="S", model_tier="capable", accept_cmd=TAG_CHECK)
    code, out, _ = env.run("ready", tag)
    assert code == 0 and "is ready for a local model" in out and "model_tier=local" in out
    assert env.get(tag)["metadata"]["model_tier"] == "capable"                # it only offers
    code, out, _ = env.run("ready", tag, "--apply")
    assert code == 0 and env.get(tag)["metadata"]["model_tier"] == "local"

    vague = env.card("Make the board nicer", description="Improve the board so it feels better.\n\n**Do.** Make the experience great.\n", size="M")
    code, out, _ = env.run("ready", vague)
    assert code == 1 and "not ready" in out
    for needle in ("size is M", "names no file", "no check command", "states a goal, not a change"):
        assert needle in out

    untrusted = env.card("Same but untrusted", description=TAG_ROUTES, size="S", accept_cmd="scripts/other.sh")
    code, out, _ = env.run("ready", untrusted)
    assert code == 1 and "not trusted on this machine" in out and "size is" not in out and "names no file" not in out

    long = env.card("Too long", description=TAG_ROUTES + "x" * 4100, size="S", accept_cmd=TAG_CHECK)
    code, out, _ = env.run("ready", long)
    assert code == 1 and "characters; a prompt takes 4000" in out


def test_start_on_a_repo_whose_branch_is_master(env):
    """No base in repos.json and no main anywhere: the work starts from master, not 'invalid reference: main' (card aee4b619)."""
    origin, checkout = env.tmp / "old.git", env.tmp / "old"
    sh("git", "init", "-q", "--bare", "-b", "master", str(origin))
    sh("git", "clone", "-q", str(origin), str(checkout))
    (checkout / "README.md").write_text("old\n")
    sh("git", "-C", str(checkout), "add", ".")
    sh("git", "-C", str(checkout), "commit", "-qm", "first")
    sh("git", "-C", str(checkout), "push", "-q", "origin", "HEAD:master")
    (env.tmp / "repos.json").write_text(json.dumps({env.p: str(checkout)}))
    t = env.card("Fix the old thing", description="**Accept.** it works.")
    code, out, err = env.run("start", t[:8], "--no-open", "--agent", "bot")
    assert code == 0, err
    assert out.startswith("made ") and env.get(t)["status"] == "in-progress"


def test_start_dry_run_changes_nothing(env, repo):
    """--dry-run says what start would do and does none of it: no worktree, no branch, no claim (card e4a6ca74)."""
    t = env.card("Look before you leap", description="**Accept.** nothing moves.")
    code, out, _ = env.run("start", t[:8], "--dry-run", "--agent", "bot")
    tree = env.tmp / "work" / env.p / f"{t[:8]}-look-before-you-leap"
    assert code == 0 and f"would make {tree}" in out and "nothing was changed" in out and "would run: claude" in out
    assert not tree.exists() and env.get(t)["status"] == "todo" and not env.get(t).get("branch")
    branches = subprocess.run(["git", "-C", str(repo), "branch", "--list", "tr/*"], capture_output=True, text=True).stdout
    assert branches.strip() == ""


# ── many teams: ask, teams, portfolio ──────────────────────────────────────────────────────────────────────────────


def test_ask_teams_and_portfolio(env):
    from total_recall import people
    other = env.p + "-pay"
    env.card("a card on the other board", project=other)
    login = f"{env.p}@x.com"
    people.add_person(env.db, "Pat " + env.p, "maintainer", [], login)
    code, out, _ = env.run("teams", "create", "Pay " + env.p, "--boards", other, "--members", login, "--leads", login)
    assert code == 0 and "made team" in out and other in out
    team = out.split("made team ", 1)[1].split(":", 1)[0]
    code, out, _ = env.run("teams")
    assert code == 0 and other in out and "(lead)" in out
    mine = env.card("checkout shows refunds")
    assert env.run("ask", mine[:8], other)[2].startswith("usage:")                     # no title, no Accept line
    code, out, _ = env.run("ask", mine[:8], other, "Expose", "refund", "status", "--accept", "GET /refunds/1 answers")
    assert code == 0 and f"asked {other}" in out and "waits on it" in out
    rid = env.get(mine)["metadata"]["blocked_by"][-1]
    req = env.get(rid)
    assert req["title"] == "Expose refund status" and req["metadata"]["request"]["state"] == "waiting"
    assert "**Accept.** GET /refunds/1 answers" in req["description"]
    code, out, _ = env.run("portfolio")
    assert code == 0 and other in out and f"{env.p} -> {other}" in out
    code, out, _ = env.run("teams", "remove", team, login)
    assert code == 0 and "Pat" not in out


# ── who made it, who holds it, many at once ────────────────────────────────────────────────────────────────────────


@pytest.fixture()
def as_agent(env, monkeypatch):
    def be(agent, person="", ai=""):
        monkeypatch.setattr(env.tr, "AGENT", agent)
        monkeypatch.setenv("TR_AGENT", agent)
        monkeypatch.setattr(env.tr, "PERSON", person)
        monkeypatch.setenv("TR_AI", ai)
    return be


def test_a_card_filed_by_tr_says_whose_ai_it_was_and_list_filters_by_it(env, as_agent):
    as_agent("claude-opus-5-6", "Ada")
    assert env.run("new", env.p, "Ada's card")[0] == 0
    as_agent("claude-sonnet-5-6", "Sam")
    assert env.run("new", env.p, "Sam's card")[0] == 0
    for flag, value in (("--person", "Ada"), ("--ai", "Opus 5.6")):
        code, out, _ = env.run("list", env.p, flag, value)
        assert code == 0 and "Ada's card" in out and "Sam's card" not in out, flag
    code, out, _ = env.run("who", env.p)
    assert code == 0 and "Ada" in out and "Sam" in out and "Opus 5.6" in out


def test_a_held_card_is_refused_unless_said_why_and_let_go_frees_it(env, as_agent):
    as_agent("claude-opus-5-6", "Ada")
    tid = env.card("held")
    assert env.run("claim", tid[:8])[0] == 0
    for agent in ("claude-opus-5-6", "agent", "claude-sonnet-5-6"):                    # the same model for another person is not the holder
        as_agent(agent, "Sam")
        code, _, msg = env.run("set", tid[:8], "priority=5")
        assert code != 0 and "Ada" in msg and env.get(tid)["priority"] == 100, agent
    assert env.run("note", tid[:8], "a note is always welcome")[0] == 0
    code, out, _ = env.run("list", env.p, "--held")
    assert code == 0 and "held" in out and "Ada" in out
    assert env.run("set", tid[:8], "priority=5", "--anyway", "Ada asked me to")[0] == 0
    assert env.get(tid)["priority"] == 5
    assert any("Ada asked me to" in c["body"] for c in env.comments(tid))
    as_agent("claude-opus-5-6", "Ada")
    assert env.run("let-go", tid[:8], "--reason", "gone home")[0] == 0
    assert env.get(tid)["status"] == "todo" and not env.get(tid)["metadata"].get("claimed_by")


def test_bulk_from_a_triage_file_dry_applied_and_undone(env, as_agent):
    as_agent("operator")
    keep, dup = env.card("keep me"), env.card("a duplicate")
    f = env.tmp / "verdicts.jsonl"
    f.write_text(json.dumps({"id": keep, "verdict": "keep", "why": "still true", "rank": 42}) + "\n"
                 + json.dumps({"id": dup, "verdict": "duplicate", "why": "same as the other", "of": keep}) + "\n")
    code, out, _ = env.run("bulk", str(f), "--reason", "triage", "--close")
    assert code == 0 and env.get(dup)["status"] == "todo" and env.get(keep)["priority"] == 100      # a dry run
    code, out, _ = env.run("bulk", str(f), "--reason", "triage", "--close", "--apply")
    assert code == 0 and env.get(keep)["metadata"]["verdict"]["rank"] == 42 and env.get(dup)["status"] in ("done", "rejected")
    assert any("same as the other" in c["body"] for c in env.comments(dup))
    batch = env.api("GET", "/api/bulk")["batches"][0]["id"]
    assert batch in out and batch in env.run("bulk", "list")[1]
    assert env.run("bulk", "undo", batch)[0] == 0
    assert env.get(dup)["status"] == "todo" and "verdict" not in env.get(keep)["metadata"]


def test_attribute_an_import_to_its_person(env, as_agent):
    as_agent("operator")
    tid = env.api("POST", "/api/tasks", {"title": "from the import", "project": env.p, "metadata": {"created_by": "trello-sync"}})["id"]
    args = ("attribute", "trello", "--until", time.strftime("%Y-%m-%d", time.gmtime()), "--person", "Ada", "--reason", "her board")
    assert env.run(*args)[0] == 0 and "Ada" not in json.dumps(env.get(tid)["who"])
    assert env.run(*args, "--apply")[0] == 0
    assert "Ada" in env.get(tid)["who"]["made"]["text"] and env.get(tid)["who"]["made"]["basis"] == "admin"


# ── working on hundreds of cards ────────────────────────────────────────────────────────────────────────────────────────
def test_join_shows_first_then_joins_several_and_takes_one_back(env):
    a, b, stays = env.card("One twin"), env.card("Another twin"), env.card("The card that stays")
    code, out, _ = env.run("join", a[:8], b[:8], "--into", stays[:8], "--dry-run")
    assert code == 0 and out.count("would join") == 2 and "nothing was written" in out and env.get(a)["status"] == "todo"
    code, out, _ = env.run("join", a[:8], b[:8], "--into", stays[:8], "--reason", "the same screen")
    assert code == 0 and [env.get(x)["status"] for x in (a, b)] == ["rejected"] * 2 and "The card that stays" in out
    code, out, _ = env.run("join", "--undo", b[:8])
    assert code == 0 and env.get(b)["status"] == "todo" and "Another twin" not in env.get(stays)["description"]
    assert "usage" in env.run("join", b[:8])[2]
    code, _, msg = env.run("join", b[:8], "--into", a[:8])
    assert code == 1 and "the card that stays is closed" in msg


def test_news_comes_before_the_card_and_is_marked_read_by_news_only(env, as_agent):
    as_agent("claude-opus-5-6")
    shut, work = env.card("Closed by a person"), env.card("The next piece of work")
    env.run("news", env.p)
    as_agent("sam-bot")
    env.api("PATCH", f"/api/tasks/{shut}", {"status": "done"})
    as_agent("claude-opus-5-6")
    for args in (("news", env.p, "--peek"), ("next", env.p, "claude-opus-5-6")):
        code, out, _ = env.run(*args)
        assert code == 0 and "Closed by a person" in out, out
    assert out.index("Closed by a person") < out.index("The next piece of work") and env.get(work)["status"] == "in-progress"
    assert "Closed by a person" in env.run("next", env.p, "claude-opus-5-6")[1]          # also when there is nothing to work on
    assert "1 thing(s) changed" in env.run("news", env.p)[1]
    assert "0 thing(s) changed" in env.run("news", env.p)[1] and "Closed by a person" not in env.run("next", env.p, "claude-opus-5-6")[1]
    assert "1 thing(s) changed" in env.run("news", env.p, "--since", "2h")[1]


def test_a_card_waits_for_a_pull_request_until_it_is_told_not_to(env):
    t = env.card("After the merge")
    assert "waits for acme/web#7" in env.run("block", t[:8], "https://github.com/acme/web/pull/7")[1]
    assert "nothing workable" in env.run("next", env.p)[2] and "After the merge" not in env.run("list", env.p, "--workable")[1]
    assert "the pull request acme/web#7" in env.run("show", t[:8])[1]
    assert env.run("unblock", t[:8], "acme/web#8")[0] == 1
    assert "waits for nothing" in env.run("unblock", t[:8], "ACME/web#7")[1]
    assert "After the merge" in env.run("list", env.p, "--workable")[1]


# ── the queue, look before you file, loose ends ────────────────────────────────────────────────────────────────
def test_new_names_a_twin_and_files_with_a_reason(env):
    for t in ("Rotate the signing key", "Dark mode for settings", "Archive old projects"):
        env.card(t)
    old = env.card("Export the zebra catalogue as CSV")
    r = env.run("new", env.p, "CSV export of the zebra catalogue")
    assert "Not filed" in str(r) and old[:8] in str(r)
    assert "CSV export of the zebra" in str(env.run("new", env.p, "CSV export of the zebra catalogue", "--anyway", "this one is for guests"))
    assert old[:8] in str(env.run("like", "zebra", "catalogue", "export")) and "nothing reads like that" in str(env.run("like", "qwertyuiop"))


def test_queue_and_loose_say_what_there_is(env):
    env.card("Merged work", prs=[{"repo": "o/app", "number": 1, "state": "merged"}])
    assert "GitHub was never asked" in str(env.run("queue", env.p))
    assert "no loose ends" in str(env.run("loose", env.p))
