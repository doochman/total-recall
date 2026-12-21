"""scripts/team-rehearsal: two teams on one server, for real (a Hive in server mode and the board, as processes, over HTTP)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytest.importorskip("uvicorn")
pytest.importorskip("fastapi")


def test_the_team_rehearsal_passes_every_check():
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "team-rehearsal")], capture_output=True, text=True, timeout=240)
    assert out.returncode == 0, out.stdout[-4000:] + out.stderr[-2000:]
    assert "FAIL" not in out.stdout and " checks passed" in out.stdout
