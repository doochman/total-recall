"""Compiled memory (total_recall.compiled_memory and `tr compile-memory`): answered decisions become a section of AGENTS.md."""
from __future__ import annotations

import os
import subprocess
import sys

from total_recall import compiled_memory as cm

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TR = os.path.join(ROOT, "scripts", "tr")
OPTS = [{"key": "a", "label": "First"}, {"key": "b", "label": "Second"}]


def card(cid, title, decision=None, description="", **meta):
    m = {"kind": "decide", "options": OPTS, **meta}
    if decision:
        m["decision"] = decision
    return {"id": cid, "title": title, "description": description, "status": "done" if decision else "open", "metadata": m}


def ans(choice="a", label="First", text="", at=1_700_000_000.0):
    return {"choice": choice, "label": label, "text": text, "by": "Chris", "at": at}


class TestSelect:
    def test_a_decision_appears_with_its_card_id_and_unanswered_does_not(self):
        items = cm.select([card("1111111122", "DECIDE: pick one", ans()), card("2222222233", "DECIDE: open")])
        assert [i["id"] for i in items] == ["1111111122"]
        out = cm.render("p", items)
        assert "- 2023-11-14 pick one: **First** [11111111]" in out and "22222222" not in out

    def test_other_with_text_is_an_answer_and_without_text_is_not(self):
        cards = [card("aaaaaaaa11", "Decide: x", ans("other", "Something else", "do it by hand")),
                 card("bbbbbbbb11", "Decide: y", ans("other", "Something else", ""))]
        out = cm.render("p", cm.select(cards))
        assert "**Something else** (do it by hand) [aaaaaaaa]" in out and "bbbbbbbb" not in out

    def test_a_later_decision_naming_it_supersedes_it(self):
        old = card("aaaaaaaa11", "DECIDE: db", ans(at=100.0))
        new = card("bbbbbbbb11", "DECIDE: db again", ans("b", "Second", at=200.0), description="Replaces aaaaaaaa.")
        assert [i["id"] for i in cm.select([old, new])] == ["bbbbbbbb11"]
        via_meta = card("cccccccc11", "DECIDE: db3", ans(at=300.0), supersedes=["bbbbbbbb"])
        assert [i["id"] for i in cm.select([old, new, via_meta])] == ["cccccccc11"]

    def test_an_earlier_decision_naming_a_later_one_does_not_remove_it(self):
        a = card("aaaaaaaa11", "DECIDE: a", ans(at=100.0), description="see bbbbbbbb")
        b = card("bbbbbbbb11", "DECIDE: b", ans(at=200.0))
        assert {i["id"] for i in cm.select([a, b])} == {"aaaaaaaa11", "bbbbbbbb11"}

    def test_lessons_come_from_handover_lines_only(self):
        notes = {"cccccccc11": [{"kind": "handover", "at": 5.0, "body": "done.\nLesson: snap docker cannot mount /tmp\nmore"},
                                {"kind": "note", "at": 6.0, "body": "Lesson: not a handover"}]}
        out = cm.render("p", cm.select([], notes))
        assert "snap docker cannot mount /tmp [cccccccc]" in out and "not a handover" not in out

    def test_a_token_in_free_text_is_not_written_out(self):
        c = card("aaaaaaaa11", "Decide: x", ans("other", "Something else", "done https://example.invalid/hooks/00000000000000000000/NotARealTokenJustALongFakeStringForTheTest ok"))
        out = cm.render("p", cm.select([c]))
        assert "NotARealToken" not in out and "[redacted] ok" in out

    def test_newest_first_and_capped(self):
        cards = [card(f"{n:08d}xx", f"DECIDE: q{n}", ans(at=1_700_000_000.0 + n * 86400)) for n in range(45)]
        out = cm.render("p", cm.select(cards))
        lines = [ln for ln in out.splitlines() if ln.startswith("- ")]
        assert len(lines) == 41 and "q44" in lines[0] and "5 older decisions left out" in lines[-1]


class TestWrite:
    def test_deterministic_and_leaves_the_rest_of_the_file_alone(self, tmp_path):
        f = tmp_path / "AGENTS.md"
        f.write_text("# Rules\n\nkeep me\n")
        section = cm.render("p", cm.select([card("1111111122", "DECIDE: q", ans())]))
        assert cm.write(str(f), section) is True
        first = f.read_bytes()
        assert first.startswith(b"# Rules\n\nkeep me\n\n") and cm.HEADING.encode() in first
        assert cm.write(str(f), cm.render("p", cm.select([card("1111111122", "DECIDE: q", ans())]))) is False
        assert f.read_bytes() == first

    def test_replaces_between_markers_only(self, tmp_path):
        f = tmp_path / "AGENTS.md"
        f.write_text(f"top\n{cm.START}\nstale\n{cm.END}\nbottom\n")
        cm.write(str(f), cm.render("p", cm.select([card("1111111122", "DECIDE: q", ans())])))
        text = f.read_text()
        assert text.startswith("top\n") and text.endswith("\nbottom\n") and "stale" not in text and "[11111111]" in text

    def test_new_decision_appears_and_superseded_one_leaves(self, tmp_path):
        f = tmp_path / "AGENTS.md"
        old = card("aaaaaaaa11", "DECIDE: one", ans(at=100.0))
        cm.write(str(f), cm.render("p", cm.select([old])))
        assert "[aaaaaaaa]" in f.read_text()
        new = card("bbbbbbbb11", "DECIDE: two", ans(at=200.0), description="Supersedes aaaaaaaa")
        cm.write(str(f), cm.render("p", cm.select([old, new])))
        text = f.read_text()
        assert "[bbbbbbbb]" in text and "[aaaaaaaa]" not in text


class TestCommand:
    def run(self, hive_url, tmp_path, *args):
        env = {**os.environ, "HIVE": hive_url, "TR_REPO_P": str(tmp_path)}
        return subprocess.run([sys.executable, TR, "compile-memory", "p", *args], capture_output=True, text=True, env=env)

    def test_check_flags_drift_then_passes_after_writing(self, tmp_path):
        import threading

        import uvicorn

        from total_recall.hive_server import make_hive_app

        app = make_hive_app(str(tmp_path / "hive.db"))
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
        t = threading.Thread(target=server.run, daemon=True)
        t.start()
        import time
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
        import json
        import urllib.error
        import urllib.request

        def post(path, body):
            r = urllib.request.Request(url + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST")
            try:
                return json.load(urllib.request.urlopen(r))
            except urllib.error.HTTPError as e:
                raise AssertionError(e.read().decode()) from e

        try:
            c = post("/api/tasks", {"title": "DECIDE: pick", "project": "p", "description": "**Accept.** the answer is written.", "metadata": {"kind": "decide", "options": OPTS, "recommended": "a"}})
            post(f"/api/tasks/{c['id']}/decide", {"choice": "a"})
            (tmp_path / "AGENTS.md").write_text("# Mine\n")
            assert self.run(url, tmp_path, "--check").returncode == 1
            dry = self.run(url, tmp_path, "--dry-run")
            assert dry.returncode == 0 and "pick: **First**" in dry.stdout and (tmp_path / "AGENTS.md").read_text() == "# Mine\n"
            assert self.run(url, tmp_path).returncode == 0
            assert self.run(url, tmp_path, "--check").returncode == 0
            first = (tmp_path / "AGENTS.md").read_bytes()
            assert self.run(url, tmp_path).stdout.endswith("unchanged\n") and (tmp_path / "AGENTS.md").read_bytes() == first
        finally:
            server.should_exit = True
            t.join(5)


def test_a_person_step_is_not_compiled_as_a_decision():
    from total_recall import compiled_memory as cm
    step = {"id": "aaaaaaaa-1", "title": "YOU 3: set up Discord", "status": "done", "description": "",
            "metadata": {"kind": "decide", "decision": {"choice": "a", "label": "Done: it worked", "at": 2.0}}}
    real = {"id": "bbbbbbbb-1", "title": "Decide: JSON or Avro", "status": "done", "description": "",
            "metadata": {"kind": "decide", "decision": {"choice": "a", "label": "JSON now", "at": 1.0}}}
    assert [i["id"] for i in cm.select([step, real])] == ["bbbbbbbb-1"]
