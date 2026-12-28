#!/usr/bin/env python3
"""What the night shift writes to the Hive. Standard library only, no model: the text of every card comes from a template.

Called by tools/nightshift.py (`--post`, `--post-only`). Three things, in this order:

  1. Close.   An open night card is closed, with an event on its timeline, when every fingerprint on it is green tonight. Only this runner closes a night
              card: the agent that fixed the bug cannot, so the record is not the agent's word.
  2. Open.    Each red fingerprint that has no open card gets one (title "Night red: <suite> <test>", priority 5, badge bug, tier capable, the fingerprint in
              metadata.nightshift). A fingerprint that already has an open card gets a "still red" event instead. More than five new reds in one night become
              one grouped card. Known failures (host-only, quarantined) never get a card.
  3. Note.    One event on the standing NIGHT SHIFT card: "NIGHT <date>: <status>" and what was done. The card is created once, as kind map, if missing.

`http(method, path, body=None)` is injected: the real one talks to the Hive, a test hands in a TestClient. With dry=True nothing is written.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

STANDING_TITLE = "NIGHT SHIFT"
STANDING_PROJECT = "total-recall"
MAX_NEW_CARDS = 5
AUTHOR = "nightshift"


def hive_http(base: str, timeout: float = 15):
    """A callable (method, path, body=None) -> parsed JSON, for the real Hive."""
    base = base.rstrip("/")

    def call(method, path, body=None):
        req = urllib.request.Request(base + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "X-TR-Agent": "night-shift",
                                              **({"Authorization": "Bearer " + os.environ["HIVE_TOKEN"]} if os.environ.get("HIVE_TOKEN") else {})})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
        return json.loads(raw) if raw else {}

    return call


# ---------------------------------------------------------------- what is red

def is_known(f) -> bool:
    return bool(f.get("known_host_only") or f.get("quarantined"))


def entry_of(summary, suite_id):
    return next((e for e in summary.get("suites", []) if e.get("id") == suite_id), None)


def red_items(summary) -> list[dict]:
    """One item per red fingerprint tonight: {fingerprint, suite, project, entry, failure, kind}. Known failures are left out.

    A blocked suite is one item (`<suite>|blocked`); a night the preflight refused is one item (`night|blocked`), not one per suite."""
    items = []
    if not (summary.get("preflight") or {}).get("ok", True):
        notes = "; ".join((summary.get("preflight") or {}).get("notes") or []) or "the preflight refused the night"
        return [{"fingerprint": "night|blocked", "suite": "night", "project": STANDING_PROJECT, "entry": {"id": "night", "command": "preflight", "status": "blocked"},
                 "failure": {"id": "night", "message": notes, "fingerprint": "night|blocked"}, "kind": "blocked"}]
    for e in summary.get("suites", []):
        project = e.get("project") or STANDING_PROJECT
        if e.get("status") == "blocked":
            fp = f"{e['id']}|blocked"
            items.append({"fingerprint": fp, "suite": e["id"], "project": project, "entry": e, "kind": "blocked",
                          "failure": {"id": "blocked", "message": e.get("note") or "the suite could not start", "fingerprint": fp}})
        elif e.get("status") in ("red", "timeout"):
            for f in e.get("failures", []):
                if not is_known(f):
                    items.append({"fingerprint": f["fingerprint"], "suite": e["id"], "project": project, "entry": e, "failure": f, "kind": e["status"]})
    seen, out = set(), []
    for i in items:  # the same fingerprint twice in one night is one item
        if i["fingerprint"] not in seen:
            seen.add(i["fingerprint"])
            out.append(i)
    return out


def passed_fingerprints(entry, nightdir: Path | None) -> set:
    """The fingerprints of the steps that passed, for a suite that keeps a results.tsv (the regress)."""
    name = entry.get("results_tsv")
    if not name or nightdir is None:
        return set()
    out = set()
    try:
        for line in (Path(nightdir) / name).read_text().splitlines():
            cols = line.split("\t")
            if len(cols) >= 4 and cols[3] == "PASS":
                out.add(f"{entry['id']}|{cols[1]}|{cols[2]}")
    except OSError:
        pass
    return out


def fingerprint_green(summary, fp: str, nightdir: Path | None = None) -> bool:
    """Is this fingerprint green tonight? Only when the thing it names ran and passed; "not in the failure list" is not enough when it did not run."""
    if fp == "night|blocked":
        return bool((summary.get("preflight") or {}).get("ok", True))
    parts = fp.split("|")
    e = entry_of(summary, parts[0])
    if e is None or e.get("status") in ("blocked", "skipped", "timeout"):
        return False
    if fp.endswith("|blocked"):
        return True  # it ran: it is no longer blocked
    if fp in {f["fingerprint"] for f in e.get("failures", [])}:
        return False
    if fp.endswith("|suite"):
        return e.get("status") in ("green", "flaky")
    if e.get("products") is not None and len(parts) > 2:  # a rotation suite: only a product that ran can be green
        if parts[1] == "line":
            return fp in passed_fingerprints(e, nightdir)
        return (e["products"].get(parts[1]) or {}).get("status") == "green"
    if e.get("stages") is not None and len(parts) > 1:
        return e["stages"].get(parts[1]) in ("pass", "cached")
    return e.get("status") in ("green", "flaky") or (e.get("status") == "red" and e.get("counts") is not None)


# ---------------------------------------------------------------- the card

class _Safe(dict):
    def __missing__(self, key):
        return ""


def split_id(failure_id: str) -> dict:
    """{id, stage, test, product, step, short}: the pieces a repro command or a title is made of."""
    parts = failure_id.split("::")
    out = {"id": failure_id, "stage": "", "test": failure_id, "product": "", "step": "", "short": failure_id}
    if len(parts) >= 2:
        out.update(stage=parts[0], test="::".join(parts[1:]), product=parts[0], step="::".join(parts[1:]), short=parts[-1])
    last = out["short"].split(" > ")[-1].strip()
    out["short"] = last or out["short"]
    return out


def short_title(item) -> str:
    pieces = split_id(item["failure"]["id"])
    if item["kind"] == "blocked":
        return f"{item['suite']} blocked"
    if item["failure"]["id"] == "suite":
        return f"{item['suite']} suite"
    text = f"{pieces['product']} {pieces['step']}" if item["entry"].get("rotation") is not None else pieces["short"]
    return f"{item['suite']} {text}".strip()


def repro_command(item) -> str:
    e = item["entry"]
    template = e.get("repro") or e.get("command", "")
    return template.format_map(_Safe(split_id(item["failure"]["id"])))


def card_for(item, summary) -> dict:
    """The card, from a template. No model."""
    e, f, night = item["entry"], item["failure"], summary["night"]
    cmp = e.get("compared_to_last_green") or {}
    result = {"failed_twice": "Failed twice (the rerun did not help).", "failed": "Failed once (this suite is not rerun).",
              "timeout": "Timed out."}.get(f.get("result", ""), "")
    if item["kind"] == "blocked":
        result = "The suite could not start."
    where = f"`{e.get('command', '')}` on {e.get('repo', item['suite'])} {e.get('branch', 'main')} @ {e.get('sha', '?')}"
    last_green = (f"Passed on {cmp['night']} @ {cmp['sha']}." + (f" {cmp['commit_count']} commit(s) in between: " + "; ".join(c[:90] for c in cmp.get("commits", [])[:5]) + "."
                                                                   if cmp.get("commit_count") else "")) if cmp.get("sha") else "No earlier green night is on record."
    repro = repro_command(item)
    nights = f.get("nights_failing", 1)
    advice = ("Fix it, or revert the commit that broke it. A test that failed twice in a row is not flaky: do not quarantine it." if f.get("result") == "failed_twice"
              else "It was not rerun, so run it twice first: if it passes once it is flaky (say so on this card), otherwise fix it or revert the commit that broke it.")
    desc = (f"**What is wrong.** Night shift {night}, {where}. {result} {(f.get('message') or '').strip()[:400]}\n"
            f"{last_green} Red for {nights} night(s) running; first seen {f.get('first_seen_night', night)}.\n"
            f"Evidence: summary.json and {f.get('log') or e.get('log') or 'the log'} in the night folder ({night}).\n\n"
            "**Do.**\n"
            f"1. Reproduce: `{repro}`\n"
            f"2. {advice}\n"
            "3. Do not close this card: the night shift closes it itself on the first night this fingerprint is green.\n\n"
            f"**Accept.** `{repro}` passes, and a later night's summary.json shows fingerprint `{item['fingerprint']}` green (the night shift closes this card).\n\n"
            "**Not proven.** Not reproduced by hand. Only this log was read. A suspect commit is not named until the early riser adds one.")
    title = f"Night red: {short_title(item)}"[:150]
    return {"title": title, "project": item["project"], "priority": 5, "description": desc,
            "metadata": {"badge": "bug", "model_tier": "capable", "size": "S", "sprint": "S1", "blocked_by": [], "source": "nightshift",
                         "nightshift": {"fingerprint": item["fingerprint"], "first_seen_night": f.get("first_seen_night", night), "nights_failing": nights,
                                        "sha": e.get("sha", ""), "last_green": cmp.get("sha", ""), "suite": item["suite"], "night": night}}}


def group_card_for(items, summary) -> dict:
    night = summary["night"]
    lines = "\n".join(f"- `{i['fingerprint']}`: {(i['failure'].get('message') or '')[:140]}" for i in items[:60])
    desc = (f"**What is wrong.** Night shift {night}: {len(items)} new failures at once, too many for one card each.\n{lines}\n\n"
            "**Do.** Read summary.json in the night folder, find the commit that broke most of them (they usually share one), fix or revert it.\n\n"
            "**Accept.** A later night's summary.json shows none of these fingerprints red (the night shift closes this card itself).\n\n"
            "**Not proven.** Nothing was reproduced by hand; the grouping is by count, not by cause.")
    return {"title": f"Night red: {len(items)} new failures on {night}", "project": STANDING_PROJECT, "priority": 5, "description": desc,
            "metadata": {"badge": "bug", "model_tier": "capable", "size": "M", "sprint": "S1", "blocked_by": [], "source": "nightshift",
                         "nightshift": {"fingerprint": f"group|{night}", "fingerprints": [i["fingerprint"] for i in items], "first_seen_night": night,
                                        "nights_failing": 1, "night": night}}}


# ---------------------------------------------------------------- the Hive

def night_card_fingerprints(task) -> list[str]:
    ns = (task.get("metadata") or {}).get("nightshift")
    if not isinstance(ns, dict):
        return []
    fps = [ns["fingerprint"]] if ns.get("fingerprint") and not str(ns["fingerprint"]).startswith("group|") else []
    return fps + [x for x in (ns.get("fingerprints") or []) if isinstance(x, str)]


def open_night_cards(http, projects) -> list[dict]:
    """Every open card that carries metadata.nightshift, across these projects."""
    seen, out = set(), []
    for project in sorted(set(projects)):
        for t in http("GET", f"/api/tasks?project={project}&limit=10000").get("results", []):
            if t["id"] in seen or t.get("status") in ("done", "rejected"):
                continue
            if isinstance((t.get("metadata") or {}).get("nightshift"), dict):
                seen.add(t["id"])
                out.append(t)
    return out


def find_standing(http):
    for t in http("GET", f"/api/tasks?project={STANDING_PROJECT}&limit=10000").get("results", []):
        if t.get("title") == STANDING_TITLE and (t.get("metadata") or {}).get("kind") == "map":
            return t
    return None


STANDING_BODY = ("**What this is.** The standing card of the night shift (tools/nightshift.py). Each night the runner adds one event here, "
                 "\"NIGHT <date>: <status>\", and the early riser adds one \"Morning brief <date>\" handover. Nothing here is work: it is a log. "
                 "Cards it files are titled \"Night red: ...\" and carry metadata.nightshift.fingerprint; only the runner closes them.")


def summary_text(summary, created, commented, closed, known_count) -> str:
    rows = []
    for e in summary.get("suites", []):
        c = e.get("counts") or {}
        counts = f"{c.get('passed', 0)} passed, {c.get('failed', 0)} failed" if c else ""
        flaky = f", {len(e.get('flaky', []))} flaky" if e.get("flaky") else ""
        rows.append(f"- {e['id']}: {e['status']} in {int(e.get('seconds', 0))}s {('(' + counts + flaky + ')') if counts or flaky else ''} @ {e.get('sha', '-')}".rstrip()
                    + (f"; {e['note']}" if e.get("note") and e["status"] in ("blocked", "skipped", "timeout") else ""))
    rot = next((e["rotation"] for e in summary.get("suites", []) if e.get("rotation")), None)
    if rot:
        rows.append(f"- rotation: night number {rot['night_number']}, slice {rot['index'] + 1} of {rot['parts']} ({len(rot['slice'])} products) plus {len(rot['changed'])} owed or changed")
    lines = [f"NIGHT {summary['night']}: {summary['status'].upper()}", *rows]
    if created:
        lines.append("New cards: " + "; ".join(f"{c['id'][:8]} {c['title']}" for c in created))
    if commented:
        lines.append("Still red (events added): " + ", ".join(commented))
    if closed:
        lines.append("Closed, green tonight: " + "; ".join(f"{c['id'][:8]} {c['title']}" for c in closed))
    if known_count:
        lines.append(f"Known, not carded: {known_count} failure(s) on the host-only or quarantine list.")
    lines.append(f"tokens_used: {summary.get('tokens_used', 0)}. summary.json in the night folder is the record.")
    return "\n".join(lines)


def post_night(summary, http, nightdir: Path | None = None, *, dry: bool = False, log=print) -> dict:
    """Do the three things (see the module text). Returns {"created": [...], "commented": [...], "closed": [...], "note": "<card id or 'new'>", "text": ...}."""
    night = summary["night"]
    items = red_items(summary)
    projects = {i["project"] for i in items} | {e.get("project") for e in summary.get("suites", []) if e.get("project")} | {STANDING_PROJECT}
    cards = open_night_cards(http, projects)
    by_fp = {fp: t for t in cards for fp in night_card_fingerprints(t)}
    result = {"created": [], "commented": [], "closed": [], "note": ""}

    # 1. close: every fingerprint on the card is green tonight
    for t in cards:
        fps = night_card_fingerprints(t)
        if not fps or not all(fingerprint_green(summary, fp, nightdir) for fp in fps):
            continue
        sha = next((e.get("sha") for e in summary.get("suites", []) if e.get("id") == fps[0].split("|")[0]), "") or ""
        text = f"Closed by the night shift: {', '.join(fps[:3])} is green on {night}" + (f" @ {sha}" if sha else "") + ". Only the runner closes a night card."
        result["closed"].append({"id": t["id"], "title": t["title"]})
        if not dry:
            http("POST", f"/api/tasks/{t['id']}/comments", {"author": AUTHOR, "kind": "event", "body": text})
            http("PATCH", f"/api/tasks/{t['id']}", {"status": "done"})
        log(f"  {'would close' if dry else 'closed'} {t['id'][:8]} {t['title']}")
    closed_ids = {c["id"] for c in result["closed"]}

    # 2. open or remind
    fresh = []
    for i in items:
        t = by_fp.get(i["fingerprint"])
        if t is None:
            fresh.append(i)
        elif t["id"] not in closed_ids:
            result["commented"].append(i["fingerprint"])
            if not dry:
                marker = f"[{night}]"
                have = http("GET", f"/api/tasks/{t['id']}/comments").get("results", [])
                if not any(marker in (c.get("body") or "") for c in have):
                    nights = i["failure"].get("nights_failing", "?")
                    http("POST", f"/api/tasks/{t['id']}/comments", {"author": AUTHOR, "kind": "event",
                                                                     "body": f"Still red {marker}: night {nights} in a row. {(i['failure'].get('message') or '')[:200]}"})
    new_cards = [card_for(i, summary) for i in fresh] if len(fresh) <= MAX_NEW_CARDS else [group_card_for(fresh, summary)]
    for c in new_cards:
        made = {"id": "(dry run)"} if dry else http("POST", "/api/tasks", c)
        result["created"].append({"id": made.get("id", "?"), "title": c["title"], "project": c["project"], "description": c["description"] if dry else ""})
        log(f"  {'would create' if dry else 'created'} [{c['project']}] {c['title']}")

    # 3. the note
    known = sum(1 for e in summary.get("suites", []) for f in e.get("failures", []) if is_known(f))
    text = summary_text(summary, result["created"], result["commented"], result["closed"], known)
    result["text"] = text
    standing = find_standing(http)
    if standing is None and not dry:
        standing = http("POST", "/api/tasks", {"title": STANDING_TITLE, "project": STANDING_PROJECT, "priority": 900, "description": STANDING_BODY,
                                                "metadata": {"kind": "map", "sprint": "later", "source": "nightshift"}})
    result["note"] = (standing or {}).get("id", "a new NIGHT SHIFT card (dry run)")
    if standing is not None:
        already = any(c.get("body", "").startswith(f"NIGHT {night}:") for c in http("GET", f"/api/tasks/{standing['id']}/comments").get("results", []))
        if already:
            result["note_skipped"] = "this night already has its note"
        elif not dry:
            http("POST", f"/api/tasks/{standing['id']}/comments", {"author": AUTHOR, "kind": "event", "body": text})
    if dry:
        log("--- note that would be posted ---\n" + text)
    return result
