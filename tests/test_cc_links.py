"""Links to the apps the loop works on come from configuration, not from the code.

The loop service reads LOOPD_INSTANCES; the board reads TR_BOARD_LINKS from its server. With TR_LIVE=1 and LOOPD_INSTANCES set,
every configured URL is fetched and must answer.
"""
import importlib.util
import json
import os
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def loopd(monkeypatch=None, value=None):
    if monkeypatch is not None:
        if value is None:
            monkeypatch.delenv("LOOPD_INSTANCES", raising=False)
        else:
            monkeypatch.setenv("LOOPD_INSTANCES", value)
    spec = importlib.util.spec_from_file_location("loopd_links", ROOT / "tools" / "loopd.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_no_apps_are_named_by_default(monkeypatch):
    assert loopd(monkeypatch).CC_INSTANCES == []
    assert "localhost:5300" not in (ROOT / "tools" / "board.html").read_text()


def test_apps_come_from_loopd_instances(monkeypatch):
    mod = loopd(monkeypatch, json.dumps([{"id": "dev", "name": "Dev", "url": "http://127.0.0.1:5300", "api": "http://127.0.0.1:8001"}, {"name": "no id"}]))
    assert [i["id"] for i in mod.CC_INSTANCES] == ["dev"]
    assert loopd(monkeypatch, "not json").CC_INSTANCES == []


@pytest.mark.skipif(os.environ.get("TR_LIVE") != "1", reason="set TR_LIVE=1 (and LOOPD_INSTANCES) to fetch every link")
def test_every_link_answers_live():
    for inst in loopd().CC_INSTANCES:
        for url in (inst["url"] + "/", inst.get("api", inst["url"]) + "/api/v1/health"):
            with urllib.request.urlopen(url, timeout=5) as r:
                assert r.status == 200, url
