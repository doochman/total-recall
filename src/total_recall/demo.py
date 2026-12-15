"""A made-up startup backlog: two products, a few agents, decisions, a review, a stall. Used by `total-recall demo` and the README.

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
        def card(title, project, prio=50, accept="the change is merged and its test passes", status=None, **meta):
            r = h.post("/api/tasks", json={"title": title, "project": project, "priority": prio, "metadata": meta,
                                           "description": f"**What.** {title}." + (ACCEPT.format(accept) if accept else "")}).json()
            if status:
                h.patch(f"/api/tasks/{r['id']}", json={"status": status})
            return r["id"]

        def decide(title, project, prio, opts, rec, **meta):
            return card(title, project, prio, accept=None, kind="decide", badge="fork", options=[{"key": k, "label": l, "detail": d} for k, l, d in opts],
                        recommended=rec, **meta)

        pricing = decide("Decide: free tier limits for launch", "web-app", 10,
                         [("a", "3 projects, 1 seat", "Enough to try it; teams pay"), ("b", "Unlimited projects, 1 seat", "Easier to love, harder to convert"),
                          ("c", "No free tier, 14-day trial", "Simplest billing")], "a", lenses=["ux", "cost"], epic="L")
        h.post(f"/api/tasks/{pricing}/comments", json={"author": "claude-groom", "kind": "opinion", "body": (
            "Lens: ux\n\n**What I see.** The limit is met on the third project, inside the create dialog.\n\n"
            "**The risk.** A hard stop mid-task reads as a wall. **What I would do.** Warn at the second project and let the third be created read-only.")})
        auth = decide("Decide: sign-in with magic links or passwords", "web-app", 12,
                      [("a", "Magic links, passkeys later", "No password storage at all"), ("b", "Passwords with 2FA", "What enterprise buyers expect")], "a", lenses=["security"], epic="L")
        db = decide("Decide: move the job queue from Redis to Postgres", "api", 20,
                    [("a", "Postgres (SKIP LOCKED)", "One less service to run"), ("b", "Keep Redis", "Already works; one more moving part")], "a", epic="Q")
        for t in ("Pricing page shows the free tier", "Billing: create the free plan in Stripe", "Upgrade prompt at the project limit"):
            card(t, "web-app", 30, blocked_by=[pricing], model_tier="capable", epic="L")
        for t in ("Sign-in screen", "Session cookies and expiry"):
            card(t, "web-app", 32, blocked_by=[auth], model_tier="capable", epic="L")
        card("Worker reads jobs with SKIP LOCKED", "api", 40, blocked_by=[db], model_tier="capable", epic="Q")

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

        live = card("Rate-limit the public API", "api", 15, model_tier="capable", epic="Q")
        h.post("/api/tasks/next?project=api&agent=claude-opus&lease_seconds=5400")
        stall = card("Search results highlight the matched words", "web-app", 45, model_tier="capable")
        h.patch(f"/api/tasks/{stall}", json={"status": "in-progress", "metadata": {"claimed_by": "loopd-run-12", "lease_expires": now - 900, "claimed_at": now - 7200}})
        card("Onboarding checklist on the first screen", "web-app", 60, accept=None, badge="big-ticket", lenses=["ux"])
        for t in ("Dark mode", "Keyboard shortcuts help", "Weekly digest email"):
            card(t, "web-app", 90)
        for t in ("Changelog page", "Status page"):
            card(t, "web-app", 95, status="done", epic="L")
        old = card("Try an alternative search index", "api", 200)
        from total_recall import board_settings
        board_settings.put(path, "epics", {"L": "Launch the free tier", "Q": "A faster, quieter API"}, "demo")
        conn = sqlite3.connect(path)
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (now - 40 * 86400, old))
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id IN (?, ?)", (now - 3 * 86400, pricing, back))
        conn.commit()
        conn.close()
        assert live
    print(f"demo backlog written to {path}")


