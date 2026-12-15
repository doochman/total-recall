"""The night shift's parsers, known-failure lists, history and the regress rotation. Fakes and tiny git repos only: no docker, no network."""
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("nightshift", HERE.parent / "tools" / "nightshift.py")
ns = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ns)
_spec2 = importlib.util.spec_from_file_location("test_nightshift_helpers", HERE / "test_nightshift.py")
helpers = importlib.util.module_from_spec(_spec2)
_spec2.loader.exec_module(helpers)
make_repo, write_cfg, go = helpers.make_repo, helpers.write_cfg, helpers.go

MAKEFILE = "PRODUCTS := alpha beta \\\n  gamma delta epsilon zeta eta theta\nother := x\n"


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True)


def push(repo, msg="c"):
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", msg)
    git(repo, "push", "-q", "origin", "HEAD:main")
    git(repo, "fetch", "-q", "origin")


# ---------------------------------------------------------------- the verify-summary parser (a real CC full run, trimmed)
FIXTURE = HERE / "fixtures" / "cc_verify_summary_full_red.json"


def test_verify_summary_counts_and_stage_statuses():
    r = ns.parse_verify_summary(FIXTURE)
    # the sums of the numbers in the stage summaries ("17,739 passed · 14 failed · 761 skipped"), commas and all
    assert r["counts"] == {"passed": 44321, "failed": 32, "skipped": 1526, "quarantined": 0}
    st = r["extra"]["stages"]
    assert st["fe-test"] == "fail" and st["backend-tests"] == "fail" and st["pyright"] == "pass" and st["secrets"] == "skip" and r["extra"]["verify_exit"] == 1


def test_verify_summary_names_each_failing_test_once_with_its_stage():
    r = ns.parse_verify_summary(FIXTURE)
    ids = [f["id"] for f in r["failures"]]
    fe = [i for i in ids if i.startswith("fe-test::")]
    assert len(fe) == 4 and all(" > " in i for i in fe), "the short and the long form of a frontend failure are one failure"
    assert "fe-test::src/App.test.tsx > App — the Outcome Optimiser exists only with its opt-in flag > opens both pages, named Outcome Optimiser, when the flag is on" in ids
    be = [i for i in ids if i.startswith("backend-tests::")]
    assert len(be) == 14 and "backend-tests::tests/test_flux_worker_canary.py::test_a_cancelled_check_raises_cancelled_error" in be
    assert sum(1 for i in ids if i.startswith("rls-flip::")) == 4
    # a failed stage with a long, changing message is one failure named after the tool, never nameless
    pw = [f for f in r["failures"] if f["stage"] == "e2e-browser"]
    assert len(pw) == 1 and pw[0]["id"].startswith("e2e-browser::playwright")


def test_a_failed_stage_with_no_failure_lines_is_still_named(tmp_path):
    f = tmp_path / "summary.json"
    f.write_text(json.dumps({"exit": 1, "stages": [{"name": "lint-backend", "status": "fail", "summary": "CI's Quality Gate (backend) failed", "failures": []},
                                                    {"name": "pyright", "status": "pass", "summary": "0 new", "failures": []}]}))
    r = ns.parse_verify_summary(f)
    assert [x["id"] for x in r["failures"]] == ["lint-backend::stage failed"] and "Quality Gate" in r["failures"][0]["message"]


def test_verify_fingerprints_are_stable_across_timings_and_params():
    a = ns.fingerprint("cc-verify-full", "fe-test::src/X.test.tsx > opens a page")
    assert a == "cc-verify-full|fe-test|src/X.test.tsx > opens a page"
    assert ns.fingerprint("s", "backend-tests::tests/t.py::test_x[chain]") == "s|backend-tests|tests/t.py|test_x"
    ids = [f["id"] for f in ns.parse_verify_summary(FIXTURE)["failures"]]
    assert not any(i.split()[-1][:-2].isdigit() and i.endswith("ms") for i in ids), "a timing such as 1886ms never reaches an id"


def test_the_verify_parser_is_used_through_the_glob(tmp_path):
    d = tmp_path / ".verify/runs/r1"
    d.mkdir(parents=True)
    (d / "summary.json").write_text(FIXTURE.read_text())
    out = ns.parse_output("verify-summary", "", tmp_path, ".verify/runs/*/summary.json")
    assert out["counts"]["failed"] == 32 and out["extra"]["verify_json"].name == "summary.json"
    assert ns.parse_output("verify-summary", "", tmp_path / "nothing", "")["counts"] is None


# ---------------------------------------------------------------- the regress parser
def test_regress_tsv_parser_reads_the_real_format():
    r = ns.parse_regress_tsv(HERE / "fixtures" / "regress_results.tsv")
    assert r["counts"] == {"passed": 7, "failed": 3, "skipped": 0, "quarantined": 0}
    assert [f["id"] for f in r["failures"]] == ["smart_meters::reseal-same-digest", "smart_meters::deploy-dev", "site_alarms::reseal-same-digest"]
    assert r["extra"]["products"] == {"line": "PASS", "smart_meters": "FAIL", "site_alarms": "FAIL"}
    assert "line::refuse-hold" in r["extra"]["passed_ids"]
    assert ns.fingerprint("tp-regress", r["failures"][0]["id"]) == "tp-regress|smart_meters|reseal-same-digest"


# ---------------------------------------------------------------- known failures and quarantine
def test_host_only_matches_a_substring_and_is_reported_not_counted():
    ho = [{"suite": "cc-verify-full", "match": "test_a_cancelled_check_raises_cancelled_error", "reason": "snap docker"}]
    q = {"active": {}}
    f = {"id": "backend-tests::tests/test_flux_worker_canary.py::test_a_cancelled_check_raises_cancelled_error", "fingerprint": "x"}
    assert ns.known_kind("cc-verify-full", f, ho, q) == {"known_host_only": True, "reason": "snap docker"}
    assert ns.known_kind("tr-tests", f, ho, q) is None, "a host-only entry is for its own suite"
    assert ns.known_kind("cc-verify-full", {"id": "backend-tests::tests/test_other.py::test_new", "fingerprint": "y"}, ho, q) is None


def test_quarantine_expires_and_never_adds_itself(tmp_path):
    (tmp_path / "quarantine.json").write_text(json.dumps({"schema": "quarantine/1", "entries": [
        {"fingerprint": "a|b", "added": "2026-12-01", "expires": "2026-12-14", "reason": "slow"},
        {"fingerprint": "c|d", "added": "2026-11-01", "expires": "2026-11-15"},
        {"fingerprint": "e|f", "added": "2026-12-10"}]}))
    q = ns.load_quarantine(tmp_path, "2026-12-14")
    assert set(q["active"]) == {"a|b", "e|f"} and q["listed"] == 3 and q["expired"] == 1 and q["file"] == "quarantine.json"
    assert "c|d" in ns.load_quarantine(tmp_path, "2026-11-10")["active"]
    assert ns.load_quarantine(tmp_path / "missing", "2026-12-14") == {"active": {}, "listed": 0, "expired": 0, "file": "quarantine.json"}
    q2 = ns.load_quarantine(tmp_path, "2026-12-30")  # 14 days after "added" when no expiry is given
    assert "e|f" not in q2["active"]


def verify_suite(tmp_path, repo, failures, extra=""):
    """A suite whose command writes a CC-style summary.json and exits 1, parsed by verify-summary."""
    body = json.dumps({"exit": 1, "sha": "abc", "stages": [{"name": "backend-tests", "status": "fail", "summary": f"10 passed · {len(failures)} failed",
                                                             "failures": [[f, ""] for f in failures]}]})
    (repo / "mk.py").write_text(f"import pathlib\np = pathlib.Path('.verify/runs/r1'); p.mkdir(parents=True, exist_ok=True)\n(p / 'summary.json').write_text({body!r})\nraise SystemExit(1)\n")
    push(repo)
    return {"id": "cc", "repo": str(repo), "command": "python3 mk.py", "parser": "verify-summary", "junit": ".verify/runs/*/summary.json", "rerun_on_red": False}


def test_a_night_with_only_known_failures_is_green_and_says_so(tmp_path):
    repo = make_repo(tmp_path)
    suite = verify_suite(tmp_path, repo, ["tests/test_flux_worker_x.py::test_known"])
    extra = '[[host_only]]\nsuite = "cc"\nmatch = "test_known"\nreason = "snap docker"\n'
    s = go(tmp_path, [suite], extra=extra)
    e = s["suites"][0]
    assert e["status"] == "green" and s["status"] == "green" and e["counts"]["quarantined"] == 1 and e["counts"]["failed"] == 0
    assert e["failures"][0]["known_host_only"] is True and e["failures"][0]["reason"] == "snap docker" and "known failure" in e["note"]
    assert e["stages"] == {"backend-tests": "fail"} and e["verify_json"] == "cc.verify.json" and (tmp_path / "state/2026-12-14/cc.verify.json").exists()


def test_a_new_failure_next_to_a_known_one_keeps_the_suite_red(tmp_path):
    repo = make_repo(tmp_path)
    suite = verify_suite(tmp_path, repo, ["tests/test_a.py::test_known", "tests/test_b.py::test_new"])
    s = go(tmp_path, [suite], extra='[[host_only]]\nsuite = "cc"\nmatch = "test_known"\nreason = "r"\n')
    e = s["suites"][0]
    assert e["status"] == "red" and s["status"] == "red"
    flags = {f["id"]: bool(f.get("known_host_only")) for f in e["failures"]}
    assert flags == {"backend-tests::tests/test_a.py::test_known": True, "backend-tests::tests/test_b.py::test_new": False}


def test_a_quarantined_test_does_not_turn_the_night_red(tmp_path):
    repo = make_repo(tmp_path)
    suite = verify_suite(tmp_path, repo, ["tests/test_a.py::test_slow"])
    (tmp_path / "state").mkdir()
    (tmp_path / "state/quarantine.json").write_text(json.dumps({"entries": [{"fingerprint": "cc|backend-tests|tests/test_a.py|test_slow", "expires": "2026-12-20"}]}))
    s = go(tmp_path, [suite])
    assert s["suites"][0]["status"] == "green" and s["suites"][0]["failures"][0]["quarantined"] is True
    assert s["quarantine"] == {"listed": 1, "expired": 0, "file": "quarantine.json"}


def test_a_red_suite_with_no_parsable_failure_still_has_one_named_failure(tmp_path):
    repo = make_repo(tmp_path)
    s = go(tmp_path, [{"id": "boom", "repo": str(repo), "command": "exit 1", "rerun_on_red": False}])
    f = s["suites"][0]["failures"][0]
    assert f["id"] == "suite" and f["fingerprint"] == "boom|suite" and "exit code 1" in f["message"]


# ---------------------------------------------------------------- history
def write_night(tmp_path, night, entry):
    d = tmp_path / "state" / night
    d.mkdir(parents=True, exist_ok=True)
    (d / "summary.json").write_text(json.dumps({"night": night, "status": entry["status"], "suites": [entry]}))


def test_nights_failing_counts_the_run_and_stops_at_a_green_night(tmp_path):
    fp = "s|t.py|test_a"
    write_night(tmp_path, "2026-12-10", {"id": "s", "status": "red", "failures": [{"fingerprint": fp}]})
    write_night(tmp_path, "2026-12-11", {"id": "s", "status": "green", "sha": "g1", "failures": []})
    write_night(tmp_path, "2026-12-12", {"id": "s", "status": "red", "sha": "r1", "failures": [{"fingerprint": fp}]})
    write_night(tmp_path, "2026-12-13", {"id": "s", "status": "red", "sha": "r2", "failures": [{"fingerprint": fp}, {"fingerprint": "s|t.py|test_gone"}]})
    e = {"id": "s", "status": "red", "sha": "r3", "failures": [{"fingerprint": fp}, {"fingerprint": "s|t.py|test_new"}]}
    ns.add_history(e, tmp_path / "state", "2026-12-14")
    a, b = e["failures"]
    assert (a["nights_failing"], a["first_seen_night"]) == (3, "2026-12-12") and (b["nights_failing"], b["first_seen_night"]) == (1, "2026-12-14")
    ns.compare_to_last_green(e, tmp_path / "state", "2026-12-14")
    assert e["compared_to_last_green"] == {"sha": "g1", "night": "2026-12-11", "new_failures": 1, "still_failing": 1, "fixed": 1}


def test_a_known_failure_is_not_counted_as_new_or_still_failing():
    e = {"failures": [{"fingerprint": "a", "known_host_only": True}, {"fingerprint": "b", "quarantined": True}, {"fingerprint": "c"}]}
    assert ns.real_fingerprints(e) == {"c"}


# ---------------------------------------------------------------- rotation
def test_parse_products_joins_continued_lines_and_keeps_order():
    assert ns.parse_products(MAKEFILE) == ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"]
    assert ns.parse_products("OTHER := a\n") == []
    assert ns.parse_products("PRODUCTS := a b # comment\n") == ["a", "b"]


def test_every_product_runs_once_in_four_nights_and_no_night_repeats():
    products = [f"p{i}" for i in range(10)]
    nights = [f"2026-12-{d:02d}" for d in range(10, 14)]
    slices = [ns.tonight_slice(products, n, 4) for n in nights]
    assert sorted(sum(slices, [])) == sorted(products) and sum(len(x) for x in slices) == 10
    assert ns.tonight_slice(products, "2026-12-14", 4) == slices[0], "the fifth night starts the cycle again"
    assert ns.tonight_slice(products, "2026-12-10-h", 4) == slices[0], "a label with a suffix counts as its date"
    assert ns.tonight_slice(products, "2026-12-10", 1) == products
    assert ns.tonight_slice([], "2026-12-10", 4) == []


def test_the_real_tower_makefile_slices_cover_all_153_products_in_four_nights():
    mk = Path(os.environ.get("TR_TEST_TOWER_MAKEFILE", "/nonexistent"))
    if not mk.is_file():
        pytest.skip("set TR_TEST_TOWER_MAKEFILE to a tower-products Makefile to run this")
    products = ns.parse_products(mk.read_text())
    assert len(products) > 100
    got = sum((ns.tonight_slice(products, f"2026-12-{d:02d}", 4) for d in range(14, 18)), [])
    assert sorted(got) == sorted(products)


@pytest.mark.parametrize("path,product", [("products/site_alarms/contract.fluid.yaml", "site_alarms"), ("products/a/tests/chaos/x.yml", "a"),
                                          ("releases/dev/site_alarms.json", "site_alarms"), ("bin/regress.sh", None), ("Makefile", None), ("releases/README.md", None)])
def test_product_of_path(path, product):
    assert ns.product_of_path(path) == product


def test_changed_products_with_fakes():
    hist = {"a": {"status": "green", "sha": "old1", "night": "n1"}, "b": {"status": "green", "sha": "old1", "night": "n1"},
            "c": {"status": "red", "sha": "old1", "night": "n1"}, "d": {"status": "unrun", "sha": "old1"}, "e": {"status": "green", "sha": "new"},
            "f": {"status": "green", "sha": "old2"}, "gone": {"status": "red", "sha": "x"}}
    calls = []

    def diff(old, new):
        calls.append(old)
        return None if old == "old2" else ["products/a/contract.fluid.yaml", "releases/dev/b.json", "docs/x.md"] if old == "old1" else []

    out = ns.changed_products(["a", "b", "c", "d", "e", "f", "g"], hist, "new", diff)
    assert set(out) == {"a", "b", "c", "d", "f"}, "g has no record (the slice covers it); e is at tonight's sha; gone is not a product"
    assert "changed since its last green night" in out["a"] and "changed" in out["b"] and "not green last time (red on n1)" == out["c"] and "unrun" in out["d"]
    assert "cannot compare" in out["f"]
    assert sorted(calls) == ["old1", "old2"], "one git diff per distinct old sha, not one per product"


def tower_like(tmp_path):
    repo = make_repo(tmp_path, "tower")
    (repo / "Makefile").write_text(MAKEFILE)
    for p in "alpha beta gamma delta epsilon zeta eta theta".split():
        (repo / "products" / p).mkdir(parents=True)
        (repo / "products" / p / "contract.fluid.yaml").write_text("v1\n")
    (repo / "regress.sh").write_text(
        "#!/bin/bash\n# fake regress: one results.tsv; a product named in FAIL_ONCE fails the first time (marker outside the worktree)\n"
        "d=out/regress/$(date +%s%N); mkdir -p $d; : > $d/results.tsv\n"
        "echo \"$ONLY\" >> \"$LOG\"\n"
        "for p in $ONLY; do\n"
        "  r=PASS; if [ \"$p\" = \"$FAIL_ONCE\" ] && [ ! -e \"$MARK\" ]; then r=FAIL; touch \"$MARK\"; fi\n"
        "  if [ \"$p\" = \"$FAIL_ALWAYS\" ]; then r=FAIL; fi\n"
        "  printf '1\\t%s\\tvalidate\\t%s\\t1s\\n' $p $r >> $d/results.tsv\n"
        "done\n"
        "printf '1\\tline\\tselftest\\tPASS\\t0s\\n' >> $d/results.tsv\n"
        "grep -q FAIL $d/results.tsv && exit 1; exit 0\n")
    push(repo)
    return repo


def regress_suite(repo, tmp_path, **env):
    return {"id": "tp-regress", "repo": str(repo), "command": "bash regress.sh", "parser": "regress-tsv", "project": "tower-products",
            "rotate": {"parts": 4}, "env": {"LOG": str(tmp_path / "ran.log"), "MARK": str(tmp_path / "mark"), **env}}


def run(tmp_path, suite, night):
    cfg = ns.load_config(write_cfg(tmp_path, [suite]))
    return ns.run_night(cfg, [], tmp_path / "state", night=night, log=lambda *_: None, fetch=False, preflight_fn=helpers.PRE_OK)


def test_a_rotation_night_runs_its_slice_and_records_each_product(tmp_path):
    repo = tower_like(tmp_path)
    s = run(tmp_path, regress_suite(repo, tmp_path), "2026-12-14")
    e = s["suites"][0]
    rot = e["rotation"]
    assert rot["parts"] == 4 and rot["products"] == 8 and len(rot["slice"]) == 2 and rot["run"] == rot["slice"] and rot["changed"] == {}
    assert (tmp_path / "ran.log").read_text().split() == rot["run"], "ONLY carried exactly tonight's products"
    assert e["status"] == "green" and set(e["products"]) == set(rot["run"]) and all(v["status"] == "green" and v["sha"] == e["sha"] for v in e["products"].values())
    assert e["results_tsv"] == "tp-regress.results.tsv" and e["counts"]["passed"] == 3


def test_a_product_that_changed_since_its_green_night_runs_out_of_turn(tmp_path):
    repo = tower_like(tmp_path)
    first = run(tmp_path, regress_suite(repo, tmp_path), "2026-12-14")["suites"][0]
    ran, untouched = first["rotation"]["slice"][0], first["rotation"]["slice"][1]
    never = next(p for p in ns.parse_products(MAKEFILE) if p not in first["rotation"]["slice"])
    (tmp_path / "ran.log").unlink()
    (repo / "products" / ran / "contract.fluid.yaml").write_text("v2\n")        # ran green last night, edited since
    (repo / "products" / never / "contract.fluid.yaml").write_text("v2\n")      # edited, but never ran: no green night to compare with
    push(repo, "touch products")
    second = run(tmp_path, regress_suite(repo, tmp_path), "2026-12-15")["suites"][0]["rotation"]
    assert ran not in second["slice"] and "changed since its last green night" in second["changed"][ran]
    assert untouched not in second["changed"] and never not in second["changed"]
    assert set(second["run"]) == set(second["slice"]) | set(second["changed"])
    assert (tmp_path / "ran.log").read_text().split() == second["run"]
    third = run(tmp_path, regress_suite(repo, tmp_path), "2026-12-16")["suites"][0]["rotation"]
    assert ran not in third["changed"], "it ran green again on the night after the edit, so it is no longer owed"


def test_a_failed_product_runs_again_tomorrow_and_a_rerun_covers_only_it(tmp_path):
    repo = tower_like(tmp_path)
    plan = ns.tonight_slice(ns.parse_products(MAKEFILE), "2026-12-14", 4)
    bad = plan[0]
    s = run(tmp_path, regress_suite(repo, tmp_path, FAIL_ONCE=bad), "2026-12-14")
    e = s["suites"][0]
    assert e["status"] == "flaky" and e["attempts"] == 2 and s["status"] == "green"
    runs = (tmp_path / "ran.log").read_text().splitlines()
    assert runs == [" ".join(plan), bad], "the rerun is ONLY=<the failed product>, not the whole slice"
    assert e["flaky"][0]["fingerprint"] == f"tp-regress|{bad}|validate" and e["products"][bad]["status"] == "green"
    # always failing: red twice, recorded red, and it is owed tomorrow although tomorrow's slice does not include it
    (tmp_path / "ran.log").unlink()
    night2 = ns.tonight_slice(ns.parse_products(MAKEFILE), "2026-12-15", 4)
    s2 = run(tmp_path, regress_suite(repo, tmp_path, FAIL_ALWAYS=night2[0]), "2026-12-15")["suites"][0]
    assert s2["status"] == "red" and s2["failures"][0]["fingerprint"] == f"tp-regress|{night2[0]}|validate" and s2["failures"][0]["result"] == "failed_twice"
    assert s2["products"][night2[0]] == {"status": "red", "sha": s2["sha"]}
    s3 = run(tmp_path, regress_suite(repo, tmp_path), "2026-12-16")["suites"][0]
    assert night2[0] not in s3["rotation"]["slice"] and "not green last time" in s3["rotation"]["changed"][night2[0]] and night2[0] in s3["rotation"]["run"]
    assert s3["status"] == "green" and s3["products"][night2[0]]["status"] == "green"


def test_a_makefile_without_a_product_list_blocks_the_suite_with_a_reason(tmp_path):
    repo = make_repo(tmp_path)
    s = run(tmp_path, {"id": "r", "repo": str(repo), "command": "true", "rotate": {"parts": 4}}, "2026-12-14")
    assert s["suites"][0]["status"] == "blocked" and "no PRODUCTS list" in s["suites"][0]["note"]
