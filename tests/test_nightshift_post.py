"""--post: night cards in the Hive, tested against the real Hive app (TestClient), no network."""
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("nightshift_post", HERE.parent / "tools" / "nightshift_post.py")
nsp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(nsp)

PRE = {"ok": True, "disk_free_gb": 40, "docker": True, "hive": True, "notes": []}


@pytest.fixture()
def hive(tmp_path):
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    with TestClient(make_hive_app(str(tmp_path / "hive.db"))) as client:
        yield client


@pytest.fixture()
def http(hive):
    def call(method, path, body=None):
        r = hive.request(method, path, json=body)
        assert r.status_code < 400, (method, path, r.status_code, r.text)
        return r.json()
    return call


def failure(fid, fp, **kw):
    return {"id": fid, "fingerprint": fp, "result": "failed_twice", "message": "boom", "log": "s.log", "first_seen_night": "2026-12-14", "nights_failing": 1, **kw}


def suite(sid="tr-tests", status="red", failures=(), **kw):
    return {"id": sid, "repo": "total-recall", "project": "total-recall", "command": "scripts/test.sh -rfE", "status": status, "seconds": 41, "attempts": 2,
            "sha": "9e51e44a", "branch": "main", "log": f"{sid}.log", "failures": list(failures), "repro": "scripts/test.sh {id}",
            "compared_to_last_green": {"sha": "77ab01e", "night": "2026-12-12", "new_failures": 1, "still_failing": 0, "fixed": 0, "commit_count": 2,
                                       "commits": ["a1b2c3d fix: lazy load", "e4f5a6b chore: x"]}, **kw}


def summary(night="2026-12-14", suites=(), pre=PRE):
    st = "red" if any(s["status"] in ("red", "timeout", "blocked") for s in suites) else "green"
    return {"schema": "nightshift/1", "night": night, "status": st, "preflight": pre, "tokens_used": 0, "suites": list(suites), "totals": {}}


FP = "tr-tests|tests/test_a.py|test_one"
RED = suite(failures=[failure("tests/test_a.py::test_one", FP)])


def cards(hive, project="total-recall"):
    return [t for t in hive.get(f"/api/tasks?project={project}&limit=500").json()["results"] if (t.get("metadata") or {}).get("source") == "nightshift"
            and (t["metadata"].get("kind") != "map")]


def test_a_new_red_failure_becomes_one_deterministic_card(hive, http):
    r = nsp.post_night(summary(suites=[RED]), http, log=lambda *_: None)
    assert len(r["created"]) == 1
    (c,) = cards(hive)
    m = c["metadata"]
    assert c["title"] == "Night red: tr-tests test_one" and c["priority"] == 5 and c["status"] == "todo"
    assert (m["badge"], m["model_tier"], m["project"], m["blocked_by"]) == ("bug", "capable", "total-recall", [])
    assert m["nightshift"] == {"fingerprint": FP, "first_seen_night": "2026-12-14", "nights_failing": 1, "sha": "9e51e44a", "last_green": "77ab01e", "suite": "tr-tests", "night": "2026-12-14"}
    d = c["description"]
    for part in ("**What is wrong.**", "**Do.**", "**Accept.**", "**Not proven.**", "Failed twice", "@ 9e51e44a", "Passed on 2026-12-12 @ 77ab01e", "2 commit(s) in between",
                 "a1b2c3d fix: lazy load", "`scripts/test.sh tests/test_a.py::test_one`", FP):
        assert part in d, part
    assert hive.get("/api/lint?project=total-recall").json()["errors"] == 0, "the card passes the Hive's own linter"
    assert "failed twice in a row is not flaky" in d


def test_a_failure_that_was_not_rerun_does_not_claim_to_be_not_flaky():
    s = summary(suites=[suite(failures=[failure("tests/test_a.py::test_one", FP, result="failed")])])
    d = nsp.card_for(nsp.red_items(s)[0], s)["description"]
    assert "Failed once" in d and "run it twice first" in d and "not flaky" not in d


def test_the_same_red_fingerprint_is_never_carded_twice_and_gets_one_event_a_night(hive, http):
    nsp.post_night(summary(suites=[RED]), http, log=lambda *_: None)
    again = nsp.post_night(summary(suites=[RED]), http, log=lambda *_: None)
    assert again["created"] == [] and again["commented"] == [FP] and len(cards(hive)) == 1
    nsp.post_night(summary(night="2026-12-15", suites=[suite(failures=[failure("tests/test_a.py::test_one", FP, nights_failing=2)])]), http, log=lambda *_: None)
    c = cards(hive)[0]
    bodies = [x["body"] for x in hive.get(f"/api/tasks/{c['id']}/comments").json()["results"]]
    assert sum("Still red [2026-12-14]" in b for b in bodies) == 1 and sum("Still red [2026-12-15]" in b and "night 2 in a row" in b for b in bodies) == 1
    assert len(cards(hive)) == 1


def test_a_fingerprint_that_is_green_tonight_closes_its_card_with_an_event(hive, http):
    nsp.post_night(summary(suites=[RED]), http, log=lambda *_: None)
    (c,) = cards(hive)
    r = nsp.post_night(summary(night="2026-12-15", suites=[suite(status="green", failures=[], counts={"passed": 5, "failed": 0, "skipped": 0, "quarantined": 0})]), http,
                       log=lambda *_: None)
    assert [x["id"] for x in r["closed"]] == [c["id"]]
    got = hive.get(f"/api/tasks/{c['id']}").json()
    assert got["status"] == "done"
    assert any(x["kind"] == "event" and x["author"] == "nightshift" and "green on 2026-12-15" in x["body"] and "Only the runner closes" in x["body"]
               for x in hive.get(f"/api/tasks/{c['id']}/comments").json()["results"])


def test_a_card_stays_open_when_its_suite_did_not_run_or_timed_out(hive, http):
    nsp.post_night(summary(suites=[RED]), http, log=lambda *_: None)
    for s in (suite(status="timeout", failures=[]), suite(status="blocked", failures=[], note="docker"), suite(status="skipped", failures=[])):
        r = nsp.post_night(summary(night="2026-12-15", suites=[s]), http, log=lambda *_: None)
        assert r["closed"] == []
    assert cards(hive)[0]["status"] == "todo"


def test_known_failures_are_reported_in_the_note_but_never_carded(hive, http):
    known = failure("backend-tests::tests/test_flux_worker_x.py::test_k", "cc|backend-tests|tests/test_flux_worker_x.py|test_k", known_host_only=True, reason="snap docker")
    r = nsp.post_night(summary(suites=[suite("cc", status="green", failures=[known], project="command-center")]), http, log=lambda *_: None)
    assert r["created"] == [] and cards(hive, "command-center") == [] and "Known, not carded: 1" in r["text"]


def test_more_than_five_new_reds_make_one_grouped_card(hive, http):
    fails = [failure(f"t{i}.py::test_x", f"tr-tests|t{i}.py|test_x") for i in range(6)]
    r = nsp.post_night(summary(suites=[suite(failures=fails)]), http, log=lambda *_: None)
    assert len(r["created"]) == 1
    (c,) = cards(hive)
    assert c["title"] == "Night red: 6 new failures on 2026-12-14" and len(c["metadata"]["nightshift"]["fingerprints"]) == 6
    # tomorrow the same six: still one card, not six. Fixed five of them: still open. All fixed: closed.
    r2 = nsp.post_night(summary(night="2026-12-15", suites=[suite(failures=fails)]), http, log=lambda *_: None)
    assert r2["created"] == [] and len(cards(hive)) == 1
    r3 = nsp.post_night(summary(night="2026-12-16", suites=[suite(failures=fails[:1])]), http, log=lambda *_: None)
    assert r3["closed"] == [] and cards(hive)[0]["status"] == "todo"
    r4 = nsp.post_night(summary(night="2026-12-17", suites=[suite(status="green", failures=[], counts={"passed": 1, "failed": 0, "skipped": 0, "quarantined": 0})]), http, log=lambda *_: None)
    assert len(r4["closed"]) == 1


def test_five_new_reds_are_five_cards(hive, http):
    fails = [failure(f"t{i}.py::test_x", f"tr-tests|t{i}.py|test_x") for i in range(5)]
    assert len(nsp.post_night(summary(suites=[suite(failures=fails)]), http, log=lambda *_: None)["created"]) == 5


def test_a_project_comes_from_the_suite(hive, http):
    s = suite("cc-verify-full", failures=[failure("backend-tests::tests/t.py::test_q", "cc-verify-full|backend-tests|tests/t.py|test_q")], project="command-center",
              stages={"backend-tests": "fail"}, repro="./verify --only {stage}")
    nsp.post_night(summary(suites=[s]), http, log=lambda *_: None)
    (c,) = cards(hive, "command-center")
    assert c["metadata"]["project"] == "command-center" and "`./verify --only backend-tests`" in c["description"]


def test_a_cc_stage_fingerprint_closes_only_when_its_stage_passed(hive, http):
    fp = "cc-verify-full|fe-test|src/A.test.tsx > opens"
    red = suite("cc-verify-full", failures=[failure("fe-test::src/A.test.tsx > opens", fp)], project="command-center", stages={"fe-test": "fail"})
    nsp.post_night(summary(suites=[red]), http, log=lambda *_: None)
    not_run = suite("cc-verify-full", status="red", failures=[failure("x::y", "cc-verify-full|backend-tests|y")], project="command-center", stages={"fe-test": "skip", "backend-tests": "fail"})
    assert nsp.post_night(summary(night="2026-12-15", suites=[not_run]), http, log=lambda *_: None)["closed"] == []
    ok = suite("cc-verify-full", status="green", failures=[], project="command-center", stages={"fe-test": "pass"})
    assert len(nsp.post_night(summary(night="2026-12-16", suites=[ok]), http, log=lambda *_: None)["closed"]) == 1


def test_a_regress_card_closes_when_its_product_ran_green_and_not_when_it_did_not_run(hive, http, tmp_path):
    fp = "tp-regress|site_alarms|aquifer-iceberg"
    red = suite("tp-regress", failures=[failure("site_alarms::aquifer-iceberg", fp)], project="tower-products", products={"site_alarms": {"status": "red"}}, rotation={})
    nsp.post_night(summary(suites=[red]), http, tmp_path, log=lambda *_: None)
    other = suite("tp-regress", status="green", failures=[], project="tower-products", products={"beta": {"status": "green"}}, rotation={})
    assert nsp.post_night(summary(night="2026-12-15", suites=[other]), http, tmp_path, log=lambda *_: None)["closed"] == []
    mine = suite("tp-regress", status="green", failures=[], project="tower-products", products={"site_alarms": {"status": "green"}}, rotation={})
    assert len(nsp.post_night(summary(night="2026-12-16", suites=[mine]), http, tmp_path, log=lambda *_: None)["closed"]) == 1


def test_a_line_step_card_closes_from_the_results_file(hive, http, tmp_path):
    fp = "tp-regress|line|truth-fuel-theft"
    red = suite("tp-regress", failures=[failure("line::truth-fuel-theft", fp)], project="tower-products", products={"fuel_logistics": {"status": "green"}}, rotation={})
    nsp.post_night(summary(suites=[red]), http, tmp_path, log=lambda *_: None)
    (tmp_path / "r.tsv").write_text("1\tline\ttruth-fuel-theft\tPASS\t1s\n")
    ok = suite("tp-regress", status="green", failures=[], project="tower-products", products={"fuel_logistics": {"status": "green"}}, rotation={}, results_tsv="r.tsv")
    assert len(nsp.post_night(summary(night="2026-12-15", suites=[ok]), http, tmp_path, log=lambda *_: None)["closed"]) == 1


def test_a_blocked_suite_and_a_refused_night_are_one_card_each_and_close_when_fixed(hive, http):
    blocked = suite("cc-verify-full", status="blocked", failures=[], note="docker does not answer", project="command-center")
    nsp.post_night(summary(suites=[blocked]), http, log=lambda *_: None)
    (c,) = cards(hive, "command-center")
    assert c["title"] == "Night red: cc-verify-full blocked" and "docker does not answer" in c["description"]
    assert nsp.post_night(summary(night="2026-12-15", suites=[blocked]), http, log=lambda *_: None)["created"] == []
    refused = {"ok": False, "notes": ["disk: 3 GB free is below the 15 GB minimum; the night is refused"], "disk_free_gb": 3, "docker": True, "hive": True}
    r = nsp.post_night(summary(night="2026-12-16", suites=[blocked, suite()], pre=refused), http, log=lambda *_: None)
    assert [c["title"] for c in r["created"]] == ["Night red: night blocked"], "one card for the night, not one per suite"
    r = nsp.post_night(summary(night="2026-12-17", suites=[suite("cc-verify-full", status="green", failures=[], counts={"passed": 1}, project="command-center")]), http, log=lambda *_: None)
    assert len(r["closed"]) == 2


def test_the_standing_card_is_made_once_and_each_night_gets_one_note(hive, http):
    nsp.post_night(summary(suites=[RED]), http, log=lambda *_: None)
    nsp.post_night(summary(suites=[RED]), http, log=lambda *_: None)  # the same night again
    nsp.post_night(summary(night="2026-12-15", suites=[suite(status="green", failures=[], counts={"passed": 3, "failed": 0, "skipped": 0, "quarantined": 0})]), http, log=lambda *_: None)
    standing = [t for t in hive.get("/api/tasks?project=total-recall&limit=500").json()["results"] if t["title"] == "NIGHT SHIFT"]
    assert len(standing) == 1 and standing[0]["metadata"]["kind"] == "map"
    notes = [c for c in hive.get(f"/api/tasks/{standing[0]['id']}/comments").json()["results"]]
    assert [c["body"].splitlines()[0] for c in notes] == ["NIGHT 2026-12-14: RED", "NIGHT 2026-12-15: GREEN"] and all(c["kind"] == "event" and c["author"] == "nightshift" for c in notes)
    assert "New cards: " in notes[0]["body"] and "tr-tests: red in 41s" in notes[0]["body"] and "Closed, green tonight" in notes[1]["body"]
    assert hive.get("/api/lint?project=total-recall").json()["errors"] == 0


def test_a_dry_run_reads_the_hive_and_writes_nothing(hive, http):
    seen = []
    r = nsp.post_night(summary(suites=[RED]), http, dry=True, log=seen.append)
    assert len(r["created"]) == 1 and r["created"][0]["id"] == "(dry run)"
    assert any("would create [total-recall] Night red: tr-tests test_one" in s for s in seen) and any(s.startswith("--- note that would be posted") for s in seen)
    assert hive.get("/api/tasks?limit=50").json()["results"] == []


def test_titles_for_long_names_and_regress_steps():
    item = {"suite": "cc-verify-full", "kind": "red", "entry": {}, "failure": {"id": "fe-test::src/App.test.tsx > App > opens both pages"}}
    assert nsp.short_title(item) == "cc-verify-full opens both pages"
    item = {"suite": "tp-regress", "kind": "red", "entry": {"rotation": {}}, "failure": {"id": "site_alarms::ship-dev"}}
    assert nsp.short_title(item) == "tp-regress site_alarms ship-dev"
    assert nsp.split_id("tests/t.py")["test"] == "tests/t.py"


def test_the_runner_posts_through_post_summary_and_survives_a_dead_hive(tmp_path, monkeypatch):
    monkeypatch.setenv("HIVE", "http://127.0.0.1:9")  # never the live Hive from a test
    spec = importlib.util.spec_from_file_location("nightshift", HERE.parent / "tools" / "nightshift.py")
    ns = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ns)
    lines = []
    assert ns.post_summary(summary(suites=[RED]), {"hive_url": "http://127.0.0.1:9"}, tmp_path, log=lines.append) is None
    assert any(ln.startswith("post failed") for ln in lines)
    f = tmp_path / "state" / "2026-12-14"
    f.mkdir(parents=True)
    (f / "summary.json").write_text(json.dumps(summary(suites=[RED])))
    assert ns.latest_night(tmp_path / "state") == "2026-12-14"
    assert ns.main(["--post-only", "--state-dir", str(tmp_path / "state"), "--night", "2026-12-14", "--dry-run", "--config", str(HERE.parent / "nightshift.toml")]) == 0
    assert ns.main(["--post-only", "--state-dir", str(tmp_path / "empty"), "--config", str(HERE.parent / "nightshift.toml")]) == 2
