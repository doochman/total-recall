"""The Roadmap: the fields a card carries for it (task_ops, task_schema) and what the board says a card needs (tools/board.html, run in node)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from total_recall import task_schema

SCRIPT = (Path(__file__).resolve().parent.parent / "tools" / "board.html").read_text()
SCRIPT = SCRIPT[SCRIPT.index("<script>"): SCRIPT.rindex("</script>")]
ACCEPT = "**Accept.** The page opens."


@pytest.fixture()
def hive(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app
    with TestClient(make_hive_app(str(tmp_path / "road.db"))) as client:
        yield client


def test_a_form_may_send_words_and_the_card_keeps_one_shape(hive):
    t = hive.post("/api/tasks", json={"title": "a", "project": "p", "metadata": {"horizon": " Parked ", "value": "4"}}).json()
    assert (t["metadata"]["horizon"], t["metadata"]["value"]) == ("park", 4)
    m = hive.patch(f"/api/tasks/{t['id']}", json={"metadata": {"horizon": "NOW", "value": 5.0}}).json()["metadata"]
    assert m["horizon"] == "now" and m["value"] == 5 and isinstance(m["value"], int)


def warnings(**meta):
    card = {"title": "t", "status": "todo", "priority": 5, "description": ACCEPT, "metadata": {"project": "p", **meta}}
    return {p["field"]: p["level"] for p in task_schema.lint(card) if p["field"].split(".")[-1] in ("horizon", "value", "value_line", "audience")}


def test_the_linter_knows_the_fields_and_never_makes_them_an_error():
    good = {"horizon": "now", "value": 3, "value_line": "People find it", "audience": "everybody"}
    assert warnings() == {} and warnings(**good) == {} and warnings(horizon="later") == {}
    assert warnings(horizon="soon") == {"metadata.horizon": "warning"}
    for bad in (0, 6, "high", 2.5, True):
        assert warnings(**{**good, "value": bad})["metadata.value"] == "warning", bad
    assert warnings(horizon="now", value=3) == {"metadata.value_line": "warning"}
    assert warnings(**{**good, "audience": ["a"]}) == {"metadata.audience": "warning"}
    assert task_schema.schema()["horizons"] == ["now", "next", "later", "park"]


def line(start):
    """One top-level statement of the board's script, by how it starts."""
    i = SCRIPT.index("\n" + start) + 1
    return SCRIPT[i: SCRIPT.index("\n", i)]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed here; CI's board job has it")
def test_ready_waits_and_needs_a_person_are_told_apart(tmp_path):
    fn = SCRIPT.index("function roadState(")
    body = SCRIPT[fn: SCRIPT.index("\n}\n", fn) + 2]
    js = "\n".join([line("const asList"), line("const meta "), line("const isDecide"), line("const openBlockers"), line("const isPersonStep"), line("const prWaits"),
                    "const held = () => null; const holdLine = () => ''; const byId = () => new Map();", body, """
      const c = (id, status, metadata = {}, title = id, description = '**Accept.** It opens.') => ({ id, status, metadata, title, description });
      const all = [c('open', 'todo'), c('shut', 'done'), c('ask', 'todo', { kind: 'decide' }, 'DECIDE: which blue')];
      const m = new Map(all.map((t) => [t.id, t])); const say = (...a) => roadState(c('x', ...a), m);
      console.log(JSON.stringify([say('todo'), say('todo', { blocked_by: ['shut'] }), say('todo', { blocked_by: ['open'] }), say('todo', { blocked_by: ['open', 'ask'] }),
        say('todo', { blocked_by: ['nobody-sees'] }), say('todo', { waits_for_pr: [{ repo: 'acme/web', number: 7 }] }), say('needs-review'), say('in-progress'),
        say('todo', { kind: 'you' }), say('todo', { kind: 'decide' }), say('todo', {}, 'x', 'no line'), say('todo', { request: { state: 'waiting' } })]));"""])
    f = tmp_path / "road.js"
    f.write_text(js)
    r = subprocess.run(["node", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    assert [s for s, _ in got] == ["ready", "ready", "waits", "person", "waits", "waits", "person", "doing", "person", "person", "waits", "person"]
    said = [w for _, w in got]
    assert said[2] == "Waits for open" and said[3] == "Waits for a decision: which blue, and 1 more" and "cannot open" in said[4] and "acme/web#7" in said[5]
