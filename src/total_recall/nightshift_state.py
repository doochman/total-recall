"""What the night shift left behind, read for the board: the latest ``summary.json`` and the last nights' statuses.

The night shift (``tools/nightshift.py``) writes one folder per night, ``<state>/<night>/summary.json``. This module only reads that folder, so the
Hive (``GET /api/nightshift``) and the Explorer (``GET /nightshift``) answer the same way. A Docker container sees the folder only if it is mounted;
``TR_NIGHTSHIFT_DIR`` names it (default ``~/.local/state/total-recall/nightshift``).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

SCHEMA = "nightshift/1"
NIGHT = re.compile(r"^\d{4}-\d{2}-\d{2}")


def state_dir(override: str | os.PathLike | None = None) -> Path:
    return Path(override or os.environ.get("TR_NIGHTSHIFT_DIR") or "~/.local/state/total-recall/nightshift").expanduser()


def _load(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def night_row(night: str, summary: dict[str, Any]) -> dict[str, Any]:
    return {"night": night, "status": summary.get("status", "unknown"), "totals": summary.get("totals", {}),
            "started": summary.get("started", ""), "finished": summary.get("finished", "")}


def read_state(override: str | os.PathLike | None = None, nights: int = 14) -> dict[str, Any]:
    """{"dir", "available", "latest": summary|None, "nights": [{night, status, totals}...] newest first, "early_riser": dict|None}.

    A folder that does not exist answers ``available: false`` with an empty list, never an error: a board must show "no night yet"."""
    root = state_dir(override)
    out: dict[str, Any] = {"schema": SCHEMA, "dir": str(root), "available": root.is_dir(), "latest": None, "nights": [], "early_riser": None}
    if not root.is_dir():
        return out
    folders = sorted((p for p in root.iterdir() if p.is_dir() and NIGHT.match(p.name)), key=lambda p: p.name, reverse=True)
    for folder in folders:
        summary = _load(folder / "summary.json")
        if summary is None:
            if len(out["nights"]) < nights:
                out["nights"].append({"night": folder.name, "status": "missing", "totals": {}, "started": "", "finished": ""})
            continue
        if out["latest"] is None:
            out["latest"] = summary
            out["early_riser"] = _load(folder / "early-riser.json")
        if len(out["nights"]) < nights:
            out["nights"].append(night_row(folder.name, summary))
    return out
