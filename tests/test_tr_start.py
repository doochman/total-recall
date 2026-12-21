"""tr start / where / clean: a worktree and branch per card, a claim, the context pack as the first message (card 0e123004)."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_path = str(Path(__file__).resolve().parent.parent / "scripts" / "tr")


def load_tr():
    loader = importlib.machinery.SourceFileLoader("tr_script", _path)
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("tr_script", loader))
    loader.exec_module(mod)
    return mod


def sh(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


@pytest.fixture()
def setup(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    sh("git", "init", "-q", "--bare", "-b", "main", str(origin))
    sh("git", "clone", "-q", str(origin), str(repo))
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        sh("git", "-C", str(repo), "config", k, v)
    (repo / "README.md").write_text("hello\n")
    sh("git", "-C", str(repo), "add", ".")
    sh("git", "-C", str(repo), "commit", "-qm", "first")
    sh("git", "-C", str(repo), "push", "-q", "origin", "HEAD:main")
    monkeypatch.setenv("TR_WORK", str(tmp_path / "work"))
    monkeypatch.setenv("TR_REPO_P", str(repo))
    tr = load_tr()
    with TestClient(make_hive_app(str(tmp_path / "hive.db"))) as client:
        def call(method, path, body=None, raw=None):
            r = client.request(method, path, json=body)
            if r.status_code >= 400:
                sys.exit(f"{r.status_code} {path}: {r.text}")
            return r.json()
        tr.call = call
        yield tr, client, repo


def test_start_makes_the_tree_claims_and_puts_the_accept_line_first(setup):
    tr, client, repo = setup
    t = client.post("/api/tasks", json={"title": "Add the export button", "project": "p", "description": "**Accept.** the button exports a CSV."}).json()["id"]
    got = tr.start(t, "bot", no_open=True)
    assert got["made"] and os.path.isdir(got["tree"]) and got["branch"] == f"tr/{t[:8]}-add-the-export-button"
    assert "the button exports a CSV" in got["first"] and "the button exports a CSV" in Path(got["tree"], ".tr", "context.md").read_text()
    card = client.get(f"/api/tasks/{t}").json()
    assert card["status"] == "in-progress" and card["metadata"]["claimed_by"] == "bot" and card["metadata"]["worktree"] == got["tree"]
    again = tr.start(t, "bot", no_open=True)
    assert not again["made"] and again["tree"] == got["tree"] and tr.tree_of(t) == got["tree"]
    assert subprocess.run(["git", "-C", got["tree"], "status", "--porcelain"], capture_output=True, text=True).stdout == ""   # .tr/ is ignored


def test_a_decision_is_never_started(setup):
    tr, client, _ = setup
    d = client.post("/api/tasks", json={"title": "Decide x", "project": "p", "metadata": {"kind": "decide", "options": [{"key": "a", "label": "A"}, {"key": "b", "label": "B"}], "recommended": "a"}}).json()["id"]
    with pytest.raises(SystemExit):
        tr.start(d, "bot", no_open=True)


def test_clean_removes_only_done_and_merged_trees_it_made(setup, tmp_path):
    tr, client, repo = setup
    done = client.post("/api/tasks", json={"title": "Done work", "project": "p", "description": "**Accept.** x"}).json()["id"]
    open_ = client.post("/api/tasks", json={"title": "Open work", "project": "p", "description": "**Accept.** y"}).json()["id"]
    a, b = tr.start(done, "bot", no_open=True), tr.start(open_, "bot", no_open=True)
    other = tmp_path / "work" / "p" / "p2026-loopd-run"
    other.mkdir(parents=True)
    client.patch(f"/api/tasks/{done}", json={"status": "done"})
    assert tr.clean(dry=True) == [a["tree"]]
    tr.clean()
    assert not os.path.exists(a["tree"]) and os.path.isdir(b["tree"]) and other.is_dir()


def test_a_repo_can_name_its_base_branch(setup, tmp_path, monkeypatch):
    tr, client, repo = setup
    sh("git", "-C", str(repo), "remote", "rename", "origin", "github")    # the base is not origin/main
    cfg = tmp_path / "repos.json"
    cfg.write_text(json.dumps({"p": {"path": str(repo), "base": "github/main"}}))
    monkeypatch.delenv("TR_REPO_P")
    monkeypatch.setattr(tr, "REPOS_FILE", str(cfg))
    t = client.post("/api/tasks", json={"title": "From github", "project": "p", "description": "**Accept.** x"}).json()["id"]
    got = tr.start(t, "bot", no_open=True)
    head = subprocess.run(["git", "-C", got["tree"], "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    assert head == subprocess.run(["git", "-C", str(repo), "rev-parse", "github/main"], capture_output=True, text=True).stdout
