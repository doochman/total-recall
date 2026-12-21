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
    out = build_site_docs.rewrite_links("[a](API.md#auth) [b](LEAVE-THE-DESK.md) [c](../README.md) [d](https://x.y) [e](#here)")
    assert "(api.html#auth)" in out
    assert "(https://github.com/doochman/total-recall/blob/main/docs/LEAVE-THE-DESK.md)" in out
    assert "(https://github.com/doochman/total-recall/blob/main/README.md)" in out
    assert "(https://x.y)" in out and "(#here)" in out


def test_the_site_builds(tmp_path):
    pytest.importorskip("markdown")
    made = build_site_docs.build(tmp_path)
    assert "docs/reference.html" in made and "docs/api.html" in made
    ref = (tmp_path / "docs" / "reference.html").read_text()
    assert "/api/tasks/{task_id}/claim" in ref
    assert 'src="img/' not in (tmp_path / "docs" / "guide.html").read_text()


def test_worked_examples_still_answer_and_keep_their_shape():
    """Every worked example on the reference page runs against a demo Hive, and answers with the keys the page shows."""
    got = build_site_docs.examples_from_code()
    kept = json.loads((ROOT / "docs" / "api-examples.json").read_text())
    assert set(got) == set(kept), "the examples changed: run python scripts/build_site_docs.py openapi and commit"
    for key in got:
        assert build_site_docs.shape(got[key]["response"]) == build_site_docs.shape(kept[key]["response"]), \
            f"{key} answers in a new shape: run python scripts/build_site_docs.py openapi and commit"


def test_every_example_is_a_real_route():
    doc = json.loads((ROOT / "docs" / "openapi.json").read_text())
    for key in json.loads((ROOT / "docs" / "api-examples.json").read_text()):
        method, path = key.split(" ", 1)
        assert method.lower() in doc["paths"].get(path, {}), key


def test_the_python_snippets_run(tmp_path):
    """The Python tab of each example, run as written (with a test client standing in for requests.Session)."""
    import warnings

    from fastapi.testclient import TestClient

    from total_recall import demo
    from total_recall.hive_server import make_hive_app
    examples = json.loads((ROOT / "docs" / "api-examples.json").read_text())
    db = str(tmp_path / "s.db")
    demo.seed(db)
    with warnings.catch_warnings(), TestClient(make_hive_app(db)) as hive:
        warnings.simplefilter("ignore")
        decision = next(t["id"] for t in hive.get("/api/tasks", params={"status": "all", "limit": 200}).json()["results"]
                        if (t.get("metadata") or {}).get("kind") == "decide")
        for key, ex in examples.items():
            card = hive.post("/api/tasks", json={"title": "snippet", "project": "web-app", "description": "**Accept.** x"}).json()["id"]
            if "/heartbeat" in key or "/release" in key:
                hive.post(f"/api/tasks/{card}/claim", params={"agent": "my-agent", "lease_seconds": 600})
            if key.startswith(("PATCH /api/boards/", "GET /api/boards/")):
                hive.post("/api/boards", json={"title": "Mobile app", "name": "mobile-app"})
            py = dict(build_site_docs.code_for(key.split()[0], ex["path"], ex["query"], ex["body"]))["Python"]
            py = py.replace("print(r.json())", "")
            scope = {"hive": hive, "HIVE": "http://testserver", "card": card, "decision": decision}
            if key == "POST /api/boards":
                py = py.replace('"mobile-app"', '"mobile-app-2"')
            exec(py, scope)   # noqa: S102 - our own generated snippet
            assert scope["r"].status_code < 400, f"{key}: {scope['r'].text[:200]}"
