"""Joining a squad (squad.py, `total-recall join` and `doctor`): from a personal link to the backlog on your own clones.

The main test is the whole journey against a real board and a real Hive in server mode: a teammate with only their link joins,
the doctor is green, and `tr-board start` opens a worktree of *their* clone, signed with their name."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from total_recall import people, squad

ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(app):
    uvicorn = pytest.importorskip("uvicorn")
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}", server, t


def _git(*args, cwd=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"})


@pytest.fixture()
def place(tmp_path, monkeypatch):
    """A home, a config folder and a worktree folder of the test's own, and no claude or gh on PATH."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TR_CONFIG_DIR", str(home / ".config" / "total-recall"))
    monkeypatch.setenv("TR_WORK", str(home / "tr-work"))
    for k in ("HIVE", "HIVE_TOKEN", "TR_SQUAD", "TR_REPOS_FILE"):
        monkeypatch.delenv(k, raising=False)
    real = shutil.which
    monkeypatch.setattr(squad.shutil, "which", lambda n, path=None: None if n in ("claude", "gh") else real(n, path=path))
    return home


def test_a_personal_link_is_parsed_and_a_bad_one_refused():
    assert squad.parse_link("https://board.example.ts.net/join?t=abc123") == ("https://board.example.ts.net", "abc123")
    for bad in ("https://board.example.ts.net/board", "not a link", "ftp://x/join?t=a"):
        with pytest.raises(ValueError):
            squad.parse_link(bad)
    assert squad.repo_name("git@github.com:acme/web-app.git") == "web-app"
    assert squad._norm_remote("git@github.com:Acme/web-app.git") == squad._norm_remote("https://github.com/acme/web-app")


def test_the_token_is_written_for_you_alone_and_never_inside_a_repository(place, tmp_path, monkeypatch):
    f = squad.write("acme", {"name": "acme", "board": "b", "hive": "h", "boards": {}}, "tok")
    tok = f.with_suffix(".token")
    assert tok.read_text().strip() == "tok" and (tok.stat().st_mode & 0o777) == 0o600
    repo = tmp_path / "a-repo"
    repo.mkdir()
    _git("init", "-q", cwd=repo)
    monkeypatch.setenv("TR_CONFIG_DIR", str(repo / ".tr-config"))
    with pytest.raises(ValueError, match="inside a git repository"):
        squad.write("acme", {}, "tok")


def test_a_squad_fills_in_the_hive_unless_hive_is_set(place, monkeypatch):
    squad.write("acme", {"name": "acme", "board": "https://b", "hive": "https://h:8443", "boards": {}}, "tok")
    squad.apply_env()
    assert os.environ["HIVE"] == "https://h:8443" and os.environ["HIVE_TOKEN"] == "tok"
    monkeypatch.setenv("HIVE", "http://elsewhere")
    monkeypatch.setenv("HIVE_TOKEN", "mine")
    squad.apply_env()
    assert os.environ["HIVE"] == "http://elsewhere" and os.environ["HIVE_TOKEN"] == "mine"


def test_a_card_s_repo_picks_the_clone_on_a_board_with_several(place):
    sq = {"boards": {"web": {"default": "front", "repos": {"front": {"path": "~/src/front"}, "api": {"path": "/x/api", "base": "origin/dev"}}}}}
    assert squad.repo_for("web", None, sq) == (os.path.expanduser("~/src/front"), "origin/main")
    assert squad.repo_for("web", "api", sq) == ("/x/api", "origin/dev")
    assert squad.repo_for("other", None, sq) is None


def test_doctor_without_a_squad_says_how_to_join(place):
    lines = []
    assert squad.doctor(out=lines.append) == 1
    assert any("total-recall join" in ln for ln in lines)


def test_doctor_flags_a_repos_json_that_disagrees_with_the_squad(place, tmp_path, monkeypatch):
    sq = {"boards": {"total-recall": {"repos": {"tr": {"path": str(tmp_path / "new")}}}, "ok": {"repos": {"x": {"path": str(tmp_path / "same")}}}}}
    f = tmp_path / "repos.json"
    f.write_text(json.dumps({"total-recall": str(tmp_path / "old"), "ok": {"path": str(tmp_path / "same")}, "unjoined": "/z"}))
    monkeypatch.setenv("TR_REPOS_FILE", str(f))
    assert squad.repos_json_disagreements(sq) == {"total-recall": (str(tmp_path / "old"), str(tmp_path / "new"))}
    f.write_text(json.dumps({"total-recall": str(tmp_path / "new")}))
    assert squad.repos_json_disagreements(sq) == {}
    monkeypatch.setenv("TR_REPOS_FILE", str(tmp_path / "missing.json"))
    assert squad.repos_json_disagreements(sq) == {}


def test_the_whole_journey_from_a_link_to_a_worktree_of_your_own_clone(place, tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    # The squad's code: a repository with a main branch, served as a remote.
    src = tmp_path / "upstream"
    src.mkdir()
    _git("init", "-q", "-b", "main", cwd=src)
    (src / "README.md").write_text("web app\n")
    _git("add", "-A", cwd=src)
    _git("commit", "-q", "-m", "first", cwd=src)
    remote = tmp_path / "web-app.git"
    _git("clone", "-q", "--bare", str(src), str(remote))
    remote_url = remote.as_uri()

    # The squad's server: the board and the Hive in server mode, one database.
    db = str(tmp_path / "squad.db")
    secret = "operator-secret-for-the-test"
    monkeypatch.setenv("TR_SERVER_MODE", "1")
    monkeypatch.setenv("HIVE_SECRET", secret)
    from total_recall import board_settings
    from total_recall.hive_server import make_hive_app
    hive_app = make_hive_app(db)
    hive, hive_srv, hive_t = _serve(hive_app)
    spec = importlib.util.spec_from_file_location("memory_explorer_squad", ROOT / "tools" / "memory_explorer.py")
    me = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(me)  # type: ignore[union-attr]
    monkeypatch.setenv("TR_HIVE_PUBLIC_URL", hive)
    board, board_srv, board_t = _serve(me.make_app(db, None))
    monkeypatch.setenv("TR_BOARD_PUBLIC_URL", board)
    try:
        op = {"Authorization": f"Bearer {secret}"}
        import urllib.request

        def op_call(method, path, body=None):
            req = urllib.request.Request(hive + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                         headers={**op, "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        card = op_call("POST", "/api/tasks", {"title": "Add the export button", "project": "web-app",
                                              "description": "**Accept.** the button exports a CSV.", "metadata": {"model_tier": "capable"}})["id"]
        op_call("POST", "/api/tasks", {"title": "Not yours", "project": "billing"})
        board_settings.put(db, board_settings.links_key("web-app"), [{"kind": "repo", "label": "web-app", "url": remote_url}])
        _, token = people.add_person(db, name="Maya", role=people.MAINTAINER, projects=["web-app"])
        link = f"{board}/join?t={token}"

        # 1. The board offers the one line to run.
        agent = json.load(urllib.request.urlopen(urllib.request.Request(board + "/whoami/agent", headers={"Cookie": f"tr_person={token}"})))
        assert agent["join"] == f"uvx total-recall-board join '{link}'"

        # 2. Join: who she is, her boards, the repository, cloned (nothing asked), settings written for her alone.
        lines = []
        doc = squad.join(link, clone=True, clone_dir=str(place / "src"), mcp=False, out=lines.append)
        assert doc["person"]["name"] == "Maya" and list(doc["boards"]) == ["web-app"]
        clone = place / "src" / "web-app"
        assert (clone / ".git").exists() and doc["boards"]["web-app"]["repos"]["web-app"]["path"] == str(clone)
        assert "billing" not in json.dumps(doc)
        assert sorted(p.name for p in (place / ".claude" / "skills").iterdir()) == ["tr-groom", "tr-harness"]

        # 3. The doctor is green.
        report = []
        assert squad.doctor(out=report.append) == 0, "\n".join(report)

        # 4. tr-board, with no HIVE set, uses the squad: it starts the card in a worktree of her clone, signed with her name.
        env = {k: v for k, v in os.environ.items() if k not in ("HIVE", "HIVE_TOKEN")}
        env["PYTHONPATH"] = str(ROOT / "src")
        run = subprocess.run([sys.executable, str(ROOT / "scripts" / "tr"), "start", card[:8], "--no-open", "--agent", "claude"],
                             capture_output=True, text=True, env=env, timeout=60)
        assert run.returncode == 0, run.stderr
        tree = place / "tr-work" / "web-app" / f"{card[:8]}-add-the-export-button"
        assert (tree / ".tr" / "context.md").is_file()
        held = op_call("GET", f"/api/tasks/{card}")
        assert held["metadata"]["claimed_by"] == "claude (Maya)" and held["metadata"]["worktree"] == str(tree)
        assert subprocess.run(["git", "-C", str(tree), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True).stdout.strip() == f"tr/{card[:8]}-add-the-export-button"

        # 5. A token that leaked into her repository turns the doctor red.
        (clone / ".mcp.json").write_text(json.dumps({"env": {"HIVE_TOKEN": token}}))
        assert squad.doctor(out=[].append) == 1
        (clone / ".mcp.json").unlink()

        # 6. A link the host replaced no longer joins.
        people.new_link(db, people.list_people(db)[0]["login"])
        with pytest.raises(Exception):
            squad.join(link, clone=False, mcp=False, skills=False, out=[].append)
    finally:
        board_srv.should_exit = True
        hive_srv.should_exit = True
        board_t.join(timeout=10)
        hive_t.join(timeout=10)


def test_a_one_off_run_installs_for_good_and_registers_a_command_that_stays(place, monkeypatch, tmp_path):
    monkeypatch.setattr(squad.sys, "prefix", str(tmp_path / ".cache" / "uv" / "archive-v0" / "abc"))
    assert squad.is_one_off()
    monkeypatch.setattr(squad, "self_spec", lambda: "git+https://github.com/doochman/total-recall")
    monkeypatch.setattr(squad.shutil, "which", lambda n, path=None: None)      # no total-recall installed (CI has one on PATH)
    assert squad.mcp_command("acme") == ["uvx", "--from", "git+https://github.com/doochman/total-recall", "total-recall", "mcp", "--work", "--squad", "acme"]
    ran = []
    monkeypatch.setattr(squad.shutil, "which", lambda n, path=None: "/usr/bin/uv" if n == "uv" else None)
    monkeypatch.setattr(squad.subprocess, "run", lambda cmd, **k: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    ok, line = squad.install_for_good()
    assert ok and ran == [["uv", "tool", "install", "--force", "git+https://github.com/doochman/total-recall"]]
    monkeypatch.setattr(squad.sys, "prefix", "/opt/venv")
    monkeypatch.setattr(squad.shutil, "which", lambda n, path=None: "/usr/local/bin/total-recall" if n == "total-recall" else None)
    assert squad.mcp_command("acme")[:3] == ["total-recall", "mcp", "--work"]


def test_an_invite_message_carries_the_link_and_the_one_line(monkeypatch):
    spec = importlib.util.spec_from_file_location("memory_explorer_invite", ROOT / "tools" / "memory_explorer.py")
    me = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(me)  # type: ignore[union-attr]
    monkeypatch.delenv("TR_INSTALL_SPEC", raising=False)
    msg = me.invite_message("Maya", "https://b.example/join?t=abc")
    assert "Hi Maya" in msg and "https://b.example/join?t=abc" in msg and "uvx total-recall-board join 'https://b.example/join?t=abc'" in msg
    monkeypatch.setenv("TR_INSTALL_SPEC", "git+https://github.com/doochman/total-recall")
    assert me.join_line("L") == "uvx --from 'git+https://github.com/doochman/total-recall' total-recall join 'L'"


def test_the_plugin_s_skills_are_the_repository_s_skills():
    for name in squad.SKILLS:
        assert (ROOT / "plugin" / "skills" / name / "SKILL.md").read_text() == (ROOT / "skills" / name / "SKILL.md").read_text(), \
            f"plugin/skills/{name} drifted from skills/{name}: copy it again"
