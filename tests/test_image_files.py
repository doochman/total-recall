"""Every file the Dockerfile copies from tools/ must be let through .dockerignore, or the image build fails on main
(it did on 13 Dec 2026: tools/vision.html was copied but not allowed)."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_every_copied_tools_file_is_allowed_into_the_build_context():
    copied = set()
    for line in (ROOT / "docker" / "Dockerfile").read_text().splitlines():
        if line.startswith("COPY "):
            copied |= {p for p in line.split()[1:-1] if p.startswith("tools/") and not p.endswith("/")}
    allowed = {ln[1:].strip() for ln in (ROOT / ".dockerignore").read_text().splitlines() if ln.startswith("!tools/")}
    assert copied, "the Dockerfile copies nothing from tools/: the test is reading the wrong file"
    missing = sorted(copied - allowed)
    assert not missing, f"copied by the Dockerfile but excluded by .dockerignore: {missing}"


def test_every_copied_tools_folder_is_allowed_too():
    folders = set()
    for line in (ROOT / "docker" / "Dockerfile").read_text().splitlines():
        if line.startswith("COPY "):
            folders |= {p.rstrip("/") for p in line.split()[1:-1] if p.startswith("tools/") and p.endswith("/")}
    allowed = {ln[1:].strip().rstrip("/") for ln in (ROOT / ".dockerignore").read_text().splitlines() if ln.startswith("!tools/")}
    assert folders and not sorted(f for f in folders if f not in allowed or f + "/**" not in allowed)
