"""The board as an installable app: a manifest, icons and a service worker that never caches cards."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def _board(tmp_path):
    spec = importlib.util.spec_from_file_location("memory_explorer_pwa", ROOT / "tools" / "memory_explorer.py")
    me = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(me)  # type: ignore[union-attr]
    db = str(tmp_path / "t.db")
    sqlite3.connect(db).close()
    return TestClient(me.make_app(db, None))


def test_the_manifest_icons_and_worker_are_served(tmp_path):
    c = _board(tmp_path)
    m = c.get("/static/manifest.webmanifest")
    assert m.status_code == 200 and m.headers["content-type"].startswith("application/manifest+json")
    doc = json.loads(m.text)
    assert doc["start_url"] == "/board" and doc["display"] == "standalone"
    for icon in doc["icons"]:
        r = c.get(icon["src"])
        assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:8] == b"\x89PNG\r\n\x1a\n"
    sw = c.get("/sw.js")
    assert sw.status_code == 200 and sw.headers["service-worker-allowed"] == "/" and "javascript" in sw.headers["content-type"]
    page = c.get("/board").text
    assert '<link rel="manifest" href="/static/manifest.webmanifest">' in page and "serviceWorker.register('/sw.js')" in page


def test_the_worker_caches_only_the_page_shell():
    js = (ROOT / "tools" / "static" / "sw.js").read_text()
    assert "/api/" not in js.replace("never", "")          # no API route is cached
    assert "caches.open(SHELL).then((c) => c.addAll(['/board']))" in js
