"""The website's docs come from the repository: the route reference from docs/openapi.json, the guides from docs/*.md."""
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("build_site_docs", ROOT / "scripts" / "build_site_docs.py")
build_site_docs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_site_docs)


def test_openapi_json_is_what_the_code_says():
    want = build_site_docs.dump(build_site_docs.spec_from_code())
    assert (ROOT / "docs" / "openapi.json").read_text() == want, \
        "docs/openapi.json is stale: run python scripts/build_site_docs.py openapi and commit it"


def test_every_route_says_what_it_does_and_has_a_group():
    doc = json.loads((ROOT / "docs" / "openapi.json").read_text())
    groups = {t["name"] for t in doc["tags"]}
    for path, ops in doc["paths"].items():
        for method, op in ops.items():
            assert (op.get("description") or "").strip(), f"{method.upper()} {path} has no docstring"
            assert op["tags"][0] in groups


def test_published_guides_exist():
    for src in build_site_docs.PUBLISHED:
        assert (ROOT / "docs" / src).exists(), src


def test_links_stay_on_the_site_or_go_to_github():
    out = build_site_docs.rewrite_links("[a](API.md#auth) [b](NIGHT-SHIFT.md) [c](../README.md) [d](https://x.y) [e](#here)")
    assert "(api.html#auth)" in out
    assert "(https://github.com/doochman/total-recall/blob/main/docs/NIGHT-SHIFT.md)" in out
    assert "(https://github.com/doochman/total-recall/blob/main/README.md)" in out
    assert "(https://x.y)" in out and "(#here)" in out


def test_the_site_builds(tmp_path):
    pytest.importorskip("markdown")
    made = build_site_docs.build(tmp_path)
    assert "docs/reference.html" in made and "docs/api.html" in made
    ref = (tmp_path / "docs" / "reference.html").read_text()
    assert "/api/tasks/{task_id}/claim" in ref
    assert 'src="img/' not in (tmp_path / "docs" / "guide.html").read_text()
