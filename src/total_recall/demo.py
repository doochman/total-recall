"""A made-up product backlog: a web app and its API, a few agents, decisions, a review, a stall. Used by `total-recall demo` and
the README. Its decisions are the questions an agent really asks mid-work, each with an honest one-line trade-off: no pricing,
no sales talk, so the first thing a visitor sees is the work.

Everything here is invented, so the inbox and the board can be shown without anyone's real work.
"""
from __future__ import annotations

import sqlite3
import time

ACCEPT = "\n\n**Accept.** {}"


MAYA, PRIYA, SAM = "Maya Chen", "Priya Raman", "Sam Okafor"
# What three made-up people and their AIs finished: (title, board, who filed it, who delivered it, with which AI or by hand, who reviewed it).
_DONE = [
    [("Sign-in remembers this computer", "web-app", MAYA, MAYA, "Opus 5.6", PRIYA), ("Pagination on the projects list", "web-app", PRIYA, PRIYA, "Sonnet 5.6", ""),
     ("Log a request id on every error", "api", SAM, PRIYA, "Opus 5.6", SAM), ("Fix the typo on the billing page", "web-app", SAM, SAM, "", "")],
    [("Undo for a deleted project", "web-app", MAYA, PRIYA, "Opus 5.6", MAYA), ("Faster search on long lists", "web-app", MAYA, MAYA, "Opus 5.6", SAM),
     ("Tests for the rate limiter", "api", PRIYA, PRIYA, "Sonnet 5.6", ""), ("A clear message when a link has expired", "web-app", SAM, MAYA, "Opus 5.6", SAM),
     ("Remove the old upload endpoint", "api", PRIYA, PRIYA, "Opus 5.6", MAYA), ("Check the backup restores", "api", PRIYA, SAM, "", "")],
    [("Smaller images on the first screen", "web-app", MAYA, MAYA, "Opus 5.6", ""), ("Document the export format", "web-app", SAM, SAM, "", ""),
     ("Move settings into one table", "api", PRIYA, PRIYA, "Sonnet 5.6", MAYA)],
]
# The ten weeks before those, so the month, the year and the calendar have something to draw: only titles, handed round the three.
_OLDER = """Keyboard shortcuts for the board|Sort the invoices by date|Retry a failed upload|Dark mode for the settings page|Shorter names in the menu
Validate the email address on sign-up|Export the audit log|Cache the project list|A test for the password reset|Explain the empty search page
Drop two unused columns|Resize the avatar on upload|Warn before leaving an unsaved form|Speed up the first page|Paginate the activity feed
Rename a project in place|Return 404, not 500, for a missing file|Send one email a day, not ten|Copy a link to a card|Fix the time zone in reports
Limit login attempts|A health check for the worker|Group notifications by project|Tidy the release notes|Show who edited a page
Restore a page from its history|Compress old attachments|Label every form field|Read the config once|Fewer queries on the dashboard
Print the invoice on one page|Remember the last tab|Archive finished projects|Test the import with odd dates|Contrast on the buttons
Log slow requests|A first version of the API guide|Invite somebody by email|Upgrade the web framework|Clean up expired sessions""".replace("\n", "|").split("|")
_PACE = [6, 5, 3, 6, 4, 2, 5, 4, 3, 2]                       # how many of them in each week, the latest first


def _weeks(conn: sqlite3.Connection, now: float) -> None:
    """This week so far and the twelve before it, for the leaderboard: written straight to the record, since it has already happened."""
    import json
    import uuid
    from datetime import datetime, timedelta

    from total_recall import task_events, who

    def by(name, ai=""):
        return {"person": name, "ai": ai, "agent": f"claude-{ai.lower().replace(' ', '-').replace('.', '-')}" if ai else "", "basis": who.SIGNED, "hand": not ai}

    def event(card, kind, w, at, **data):
        token = who.CURRENT.set(w)
        try:
            task_events.record(conn, kind, card, w["agent"] or w["person"], data, at=at)
        finally:
            who.CURRENT.reset(token)

    def note(card, kind, w, at, body):
        conn.execute("INSERT INTO task_comments(id, task_id, at, author, kind, body, who) VALUES (?,?,?,?,?,?,?)",
                     (uuid.uuid4().hex, card, at, w["agent"] or w["person"], kind, body, json.dumps(w)))

    def card(title, project, w, made, closed, **meta):
        cid = str(uuid.uuid4())
        conn.execute("INSERT INTO tasks(id, title, description, status, priority, branch, created_at, updated_at, metadata_json) VALUES (?,?,?,'done',50,'',?,?,?)",
                     (cid, title, f"**What.** {title}." + ACCEPT.format("the change is merged and its test passes"), made, closed,
                      json.dumps({"project": project, "created_by": w["agent"] or w["person"], **meta})))
        who.write(conn, cid, "made", {**w, "at": made})
        event(cid, "created", w, made, project=project)
        return cid

    monday = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    monday -= timedelta(days=monday.weekday())
    weeks, n = list(_DONE), 0
    for many in _PACE:
        weeks.append([(t, "api" if (n + i) % 3 == 0 else "web-app", (MAYA, SAM, PRIYA)[(n + i) % 3], (PRIYA, MAYA, PRIYA, MAYA, SAM)[(n + i) % 5],
                       ("Opus 5.6", "Sonnet 5.6", "", "Opus 5.6", "")[(n + i) % 5], (SAM, "", MAYA)[(n + i) % 3]) for i, t in enumerate(_OLDER[n:n + many])])
        n += many
    for back, cards in enumerate(weeks):
        start = (monday - timedelta(days=7 * back)).timestamp()
        length = (now - start) if back == 0 else 4.7 * 86400
        for i, (title, project, filed, did, ai, reviewer) in enumerate(cards):
            done = start + length * (i + 1) / (len(cards) + 1)
            step = min(3600.0, length / 40)
            made = done - (33 * 86400 if title.startswith("Check the backup") else 3 * step)
            w = by(did, ai)
            cid = card(title, project, by(filed), made, done, claimed_by=w["agent"] or did)
            event(cid, "claimed", w, done - 2 * step)
            note(cid, "evidence", w, done - step, "The test passes and the change is merged. Not proven: an old browser.")
            if title.startswith("Undo for"):
                note(cid, "handover", by(MAYA, "Opus 5.6"), done - 1.5 * step, "The list restores; the server route is left. Its test is written and red.")
            if reviewer:
                event(cid, "status", w, done - step, **{"from": "in-progress", "to": "needs-review"})
                event(cid, "status", by(reviewer), done, **{"from": "needs-review", "to": "done"})
            else:
                event(cid, "status", w, done, **{"from": "in-progress", "to": "done"})
        if back == 1:                                        # one answer that let two cards start
            at = start + 0.3 * 86400
            q = card("Decide: keep deleted projects for 7 or 30 days?", "web-app", by(PRIYA, "Opus 5.6"), at - 7200, at, kind="decide", recommended="b",
                     options=[{"key": "a", "label": "7 days", "detail": "Less to store"}, {"key": "b", "label": "30 days", "detail": "Covers a holiday"}],
                     decision={"choice": "b", "label": "30 days", "text": "", "by": SAM, "at": at, "followed_recommendation": True})
            event(q, "decided", by(SAM), at, choice="b", label="30 days", followed_recommendation=True)
            conn.execute("UPDATE tasks SET metadata_json = json_set(metadata_json, '$.blocked_by', json_array(?)) WHERE title IN "
                         "('Undo for a deleted project', 'A clear message when a link has expired')", (q,))
            conn.execute("UPDATE tasks SET created_at = ? WHERE title IN ('Undo for a deleted project', 'A clear message when a link has expired')", (at - 3600,))


def seed(path: str) -> None:
    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app

    now = time.time()
    with TestClient(make_hive_app(path)) as h:
        def card(title, project, prio=50, accept="the change is merged and its test passes", status=None, why=None, **meta):
            what = why or f"**What.** {title.rstrip('.?')}."
            r = h.post("/api/tasks", json={"title": title, "project": project, "priority": prio, "metadata": meta,
                                           "description": what + (ACCEPT.format(accept) if accept else "")}).json()
            if status:
                h.patch(f"/api/tasks/{r['id']}", json={"status": status})
            return r["id"]

        def decide(title, project, prio, opts, rec, why=None, **meta):
            return card(title, project, prio, accept=None, kind="decide", badge="fork", options=[{"key": k, "label": l, "detail": d} for k, l, d in opts],
                        recommended=rec, why=why, **meta)

        imports = decide("Decide: imports over 50 MB fail. Stream them, or raise the limit?", "web-app", 10,
                         [("a", "Stream the file in chunks", "Any size works; about a day of work"),
                          ("b", "Raise the limit to 200 MB", "One line today; the next big file fails again"),
                          ("c", "Stop early and explain the limit", "Clear, but the person is still stuck")], "a", lenses=["ux"], epic="I",
                         why=("**What.** A customer's 120 MB project file fails to import: the server stops reading at 50 MB.\n\n"
                              "**Why now.** Three cards wait on this answer: the progress bar, resuming a dropped import, and a 1 GB "
                              "import in the tests."))
        h.post(f"/api/tasks/{imports}/comments", json={"author": "claude-sonnet", "kind": "question", "body": (
            "Found while testing the CSV import (#219): the 120 MB sample file fails after a two-minute upload. Streaming "
            "fixes it for good; raising the limit only moves the wall. Which one?")})
        h.post(f"/api/tasks/{imports}/comments", json={"author": "claude-groom", "kind": "opinion", "body": (
            "Lens: ux\n\n**What I see.** The size is checked after the upload, so people wait two minutes for an error.\n\n"
            "**What I would do.** Whatever is chosen, check the size before the upload starts.")})
        dates = decide("Decide: which date format in the CSV export?", "web-app", 12,
                      [("a", "ISO 8601 (2026-12-21)", "Sorts and re-imports everywhere"),
                       ("b", "The reader's own format (21/12/2026)", "Friendlier to read, ambiguous to parse")], "a", epic="I")
        db = decide("Decide: move the job queue from Redis to Postgres", "api", 20,
                    [("a", "Postgres (SKIP LOCKED)", "One less service to run"), ("b", "Keep Redis", "Already works; one more moving part")], "a", epic="Q")
        for t in ("A progress bar for long imports", "Resume an import after the connection drops", "A 1 GB import in the test suite"):
            card(t, "web-app", 30, blocked_by=[imports], model_tier="capable", epic="I", horizon="now", value=4, audience="customers with big projects",
                 value_line="People with large projects can move in without calling support")
        for t in ("Export dates in the chosen format", "Say the date format on the export's help page"):
            card(t, "web-app", 32, blocked_by=[dates], model_tier="capable", epic="I", horizon="next", value=2, audience="analysts",
                 value_line="Analysts open the export without repairing the dates first")
        card("Worker reads jobs with SKIP LOCKED", "api", 40, blocked_by=[db], model_tier="capable", epic="Q", horizon="next", value=3, audience="operators",
             value_line="Operators run one service less")

        rev = card("Export a project as CSV", "web-app", 25, status="needs-review", model_tier="capable", pr_state="green",
                   prs=[{"repo": "acme/web-app", "number": 214, "state": "green", "title": "Export a project as CSV", "base": "main", "head": "tr/csv-export"}])
        card("Import a project from CSV", "web-app", 26, status="needs-review", model_tier="capable", pr_state="review",
             prs=[{"repo": "acme/web-app", "number": 219, "state": "review", "title": "Import from CSV", "base": "tr/csv-export", "head": "tr/csv-import"}])
        card("Retry failed webhooks with backoff", "api", 27, status="in-progress", model_tier="capable", pr_state="red", epic="Q",
             prs=[{"repo": "acme/api", "number": 88, "state": "red", "title": "Webhook retries", "base": "main", "head": "tr/webhooks"}])
        h.post(f"/api/tasks/{rev}/comments", json={"author": "claude-sonnet", "kind": "evidence", "body": "PR #214 green: 14 tests added; screenshot attached."})
        back = card("Upgrade the email provider SDK", "api", 35, model_tier="local", accept_cmd="pytest tests/test_email.py")
        h.post("/api/tasks/next?project=api&agent=local-qwen-7b&lease_seconds=600")
        h.post(f"/api/tasks/{back}/release?agent=local-qwen-7b&reason=" + "The new SDK needs an API key I cannot see: please add it to the vault.")
        card("YOU: renew the domain before 2 January", "web-app", 5, accept="the registrar shows the new expiry", kind="you")

        live = card("Rate-limit the public API", "api", 15, model_tier="capable", epic="Q", horizon="now", value=5, audience="every customer",
                    value_line="One busy client no longer slows the others down")
        h.post("/api/tasks/next?project=api&agent=claude-opus&lease_seconds=5400")
        # before the stall below: a claim sweeps leases that ran out back to the queue
        keys = card("Keyboard shortcuts help", "web-app", 55, model_tier="capable", horizon="now", value=2, value_line="People who live in the app find the fast way", audience="daily users")
        h.post(f"/api/tasks/{keys}/claim?agent=claude-sonnet&lease_seconds=5400")
        stall = card("Search results highlight the matched words", "web-app", 45, model_tier="capable")
        h.patch(f"/api/tasks/{stall}", json={"status": "in-progress", "metadata": {"claimed_by": "loopd-run-12", "lease_expires": now - 900, "claimed_at": now - 7200}})
        card("Onboarding checklist on the first screen", "web-app", 60, accept=None, badge="big-ticket", lenses=["ux"], horizon="next", value=4,
             audience="new customers", value_line="New customers reach their first result on day one")
        for t in ("Dark mode", "Weekly digest email"):
            card(t, "web-app", 90, horizon="later", value=2, audience="everybody", value_line="A small daily comfort, asked for often")
        for t in ("Changelog page", "Status page"):
            card(t, "web-app", 95, status="done")
        old = card("Try an alternative search index", "api", 200, horizon="park", value=1)
        from total_recall import board_settings, merge_queue
        board_settings.put(path, "epics", {"I": "Imports that just work", "Q": "A faster, quieter API"}, "demo")
        landed = card("Sort the project list by last change", "web-app", 40, status="in-progress",
                      prs=[{"repo": "acme/web-app", "number": 209, "state": "merged", "title": "Sort by last change", "base": "main", "head": "tr/sort"}])
        left = card("Tidy the error messages", "api", 70, status="in-progress")
        # what GitHub had open when it was last asked: also a pull request that no card names
        prs = [("acme/web-app", 214, "Export a project as CSV", "green", "main", "tr/csv-export"), ("acme/web-app", 219, "Import from CSV", "review", "tr/csv-export", "tr/csv-import"),
               ("acme/api", 88, "Webhook retries", "red", "main", "tr/webhooks"), ("acme/api", 91, "Update three packages", "green", "main", "bot/packages"),
               ("acme/web-app", 221, "Try a new date picker", "draft", "main", "try/dates")]
        merge_queue.save(path, {"repos": ["acme/web-app", "acme/api"], "prs": [
            {"repo": r, "number": n, "url": f"https://github.com/{r}/pull/{n}", "title": t, "state": s, "base": b, "head": hd} for r, n, t, s, b, hd in prs]}, "demo")
        conn = sqlite3.connect(path)
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (now - 40 * 86400, old))
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id IN (?, ?)", (now - 4 * 86400, landed, left))
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id IN (?, ?)", (now - 3 * 86400, imports, back))
        # Filed two minutes apart, as people file them, not in one second (the leaderboard would rightly call that a bulk change).
        ids = [r[0] for r in conn.execute("SELECT id FROM tasks ORDER BY created_at")]
        conn.executemany("UPDATE tasks SET created_at = created_at - ? WHERE id = ?", [(120 * (len(ids) - i), x) for i, x in enumerate(ids)])
        _weeks(conn, now)
        conn.commit()
        conn.close()
        assert live
    print(f"demo backlog written to {path}")


