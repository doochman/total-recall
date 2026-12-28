"""A made-up product backlog: a web app and its API, a few agents, decisions, a review, a stall. Used by `total-recall demo` and
the README. Its decisions are the questions an agent really asks mid-work, each with an honest one-line trade-off: no pricing,
no sales talk, so the first thing a visitor sees is the work.

Everything here is invented, so the inbox and the board can be shown without anyone's real work.
"""
from __future__ import annotations

import sqlite3
import time

ACCEPT = "\n\n**Accept.** {}"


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
        from total_recall import board_settings
        board_settings.put(path, "epics", {"I": "Imports that just work", "Q": "A faster, quieter API"}, "demo")
        conn = sqlite3.connect(path)
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (now - 40 * 86400, old))
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id IN (?, ?)", (now - 3 * 86400, imports, back))
        conn.commit()
        conn.close()
        assert live
    print(f"demo backlog written to {path}")


