"""The ``tr-board`` command: Total Recall's command line for people and agents (claim, context, evidence, start a card's worktree).

Not ``tr``: that name is the Unix character translator, and shadowing it would break shell scripts. The command is the file
scripts/tr, packaged as total_recall/_cli/tr_board.py; from a clone of the repository the original is used.
"""
from __future__ import annotations

import runpy
import sys
from pathlib import Path


def script() -> Path:
    here = Path(__file__).resolve().parent
    for p in (here / "_cli" / "tr_board.py", here.parents[1] / "scripts" / "tr"):
        if p.is_file():
            return p
    raise SystemExit("tr-board: its script is missing from this install (reinstall total-recall)")


def main() -> None:
    sys.argv[0] = "tr-board"
    runpy.run_path(str(script()), run_name="__main__")
