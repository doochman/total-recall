"""Regression tests for the security review of sign-in with a verified email (design-enhance/tr-auth/review/REVIEW.md). Each test
was an exploit that worked on 5745eb6; here it must fail to exploit."""
from __future__ import annotations

import test_signin as ts

from total_recall import people, signin

# The sign-in suite's fixtures: a configured board in server mode, fake Google and GitHub, and an outbox.
board, env, fake, outbox = ts.board, ts.env, ts.fake, ts.outbox
ORIGIN, google, github, sid_of, whoami = ts.ORIGIN, ts.google, ts.github, ts.sid_of, ts.whoami


# ── L6: emails are never folded from Unicode into ASCII ──────────────────────────────────────────────────────────────
def test_the_kelvin_sign_is_not_k():
    assert people.normal_email("Kate@acme.com") == ""
    assert people.normal_email("kate@acme.com") == "kate@acme.com"


def test_look_alikes_trailing_dots_and_header_injection_are_refused():
    for bad in ("maya@acme.com.", "mаya@acme.com", "maya@аcme.com", "maya@acme.com\r\nBcc: x@y.z", "a@b", "a@@b.co",
                "maya@ａcme.com"):                                       # fullwidth "a": not in NFKC form
        assert people.normal_email(bad) == "", bad
    assert people.normal_email(" Maya+X@Acme.COM ") == "maya+x@acme.com"     # plus-addressing stays distinct


def test_an_internationalised_domain_is_kept_in_its_ascii_form():
    assert people.normal_email("anna@bücher.example") == "anna@xn--bcher-kva.example"
    assert people.normal_email("anna@bücher.example") == people.normal_email("anna@xn--bcher-kva.example")


# ── L5: odd input answers 400, never 500 ─────────────────────────────────────────────────────────────────────────────
def test_a_non_ascii_state_is_a_400(board):
    c, _ = board
    r = c.get("/auth/google/callback?state=%C3%A9&code=x", headers={"Cookie": "tr_oauth=x; __Host-tr_oauth=x"})
    assert r.status_code == 400


def test_a_non_latin1_next_is_dropped_before_any_session(board, fake):
    c, path = board
    r, _ = google(c, fake, next_path="/%E2%82%AC")
    assert r.status_code == 303 and r.headers["location"] == "/board" and sid_of(r)
    assert signin.safe_next("/€") == "/board"


# ── M2: the CSRF rule follows the credential that authenticated the request ──────────────────────────────────────────
def test_an_invalid_bearer_does_not_switch_off_the_origin_check(board, fake):
    c, path = board
    sid = sid_of(google(c, fake)[0])
    c.cookies.clear()
    body = {"title": "x", "project": "alpha", "metadata": {"project": "alpha"}}
    r = c.post("/tasks", headers={"Cookie": ts.cookie(sid), "Authorization": "Bearer junk"}, json=body)
    assert r.status_code == 403
    _, tok = people.add_person(path, name="Bot", role=people.MAINTAINER, projects=["alpha"])
    r = c.post("/tasks", headers={"Cookie": ts.cookie(sid), "Authorization": f"Bearer {tok}"}, json=body)
    assert r.status_code == 200                                  # a valid agent token: no browser, no origin proof needed
