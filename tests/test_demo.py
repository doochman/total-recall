"""The first run: the demo backlog, and a wheel that carries the board (so `pip install` then `total-recall demo` works)."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_the_demo_backlog_has_something_in_every_part_of_the_inbox(tmp_path):
    from total_recall import demo, task_inbox
    path = str(tmp_path / "demo.db")
    demo.seed(path)
    got = task_inbox.inbox(path)
    kinds = {i["kind"] for i in got["items"]}
    assert {"decide", "merge", "returned", "stalled", "you"} <= kinds and got["working"]
    conn = sqlite3.connect(path)
    projects = {json.loads(m)["project"] for (m,) in conn.execute("SELECT metadata_json FROM tasks")}
    assert projects == {"web-app", "api"}      # invented products only, never real work


def test_every_file_the_wheel_promises_exists():
    text = (ROOT / "pyproject.toml").read_text()
    block = text.split("[tool.hatch.build.targets.wheel.force-include]", 1)[1].split("\n[", 1)[0]
    sources = re.findall(r'^"([^"]+)"\s*=', block, re.M)
    assert "tools/board.html" in sources and "tools/memory_explorer.py" in sources
    assert [s for s in sources if not (ROOT / s).exists()] == []


def test_the_cli_offers_demo():
    import subprocess
    import sys
    out = subprocess.run([sys.executable, "-m", "total_recall", "demo", "--help"], capture_output=True, text=True, cwd=ROOT,
                         env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"})
    assert out.returncode == 0 and "--fresh" in out.stdout and "demo backlog" in out.stdout
