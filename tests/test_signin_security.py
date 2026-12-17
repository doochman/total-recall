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


# ── H1: a leaked link never becomes an account under someone else's email ────────────────────────────────────────────
def _link_admin(path, name="Lee"):
    return people.add_person(path, name=name, role=people.ADMIN, projects="*")


def test_a_leaked_link_cannot_bind_an_admin_row_to_the_attackers_email(board, fake):
    c, path = board
    lee, tok = _link_admin(path)
    fake.google_claims = {"email": "attacker@evil.example", "email_verified": True}
    r = ts.confirm(c, fake, tok)                                   # the attacker holds the leaked link and confirms with their address
    assert r.status_code == 200 and not sid_of(r)                   # a pending claim: no session, no access
    assert people.by_login(path, "attacker@evil.example") is None
    assert people.by_token(path, tok)["login"] == lee["login"]       # the real Lee keeps their link
    c.cookies.clear()
    assert c.get("/whoami", headers={"Cookie": "tr_person=" + tok}).json()["login"] == lee["login"]   # no extra access from the claim


def test_plain_sign_in_with_a_link_cookie_moves_nobody(board, fake):
    c, path = board
    lee, tok = _link_admin(path)
    c.cookies.clear()
    c.cookies.set("tr_person", tok)
    fake.google_claims = {"email": "attacker@evil.example", "email_verified": True}
    r, _ = google(c, fake)                                          # GET /auth/google/start: never a confirmation
    assert r.status_code == 403 and people.by_token(path, tok)["login"] == lee["login"]
    assert not signin.claims(path)


# ── M1: replacing the link stops a move in flight ────────────────────────────────────────────────────────────────────
def test_a_new_link_stops_an_in_flight_provider_move(board, fake):
    c, path = board
    lee, tok = _link_admin(path)
    people.update_person(path, lee["login"], email="lee@acme.com")
    c.cookies.clear()
    page = c.get(f"/join?t={tok}")
    c.cookies.set("tr_person", tok)
    r = c.post("/auth/claim", data={"csrf": ts.csrf_of(page.text), "provider": "google"}, headers=ORIGIN)
    code, state, _ = fake.authorize(r.headers["location"])
    people.new_link(path, lee["login"])                             # the admin replaces the leaked link
    fake.google_claims = {"email": "lee@acme.com", "email_verified": True}
    r = c.get(f"/auth/google/callback?state={state}&code={code}")
    assert r.status_code == 400 and "replaced" in r.text and not sid_of(r)
    assert people.by_login(path, lee["login"])["login"] == lee["login"]


def test_a_new_link_stops_an_in_flight_email_move(board, outbox):
    c, path = board
    lee, tok = _link_admin(path)
    people.update_person(path, lee["login"], email="lee@acme.com")
    c.cookies.clear()
    page = c.get(f"/join?t={tok}")
    c.cookies.set("tr_person", tok)
    c.post("/auth/email", data={"email": "lee@acme.com", "claim": ts.csrf_of(page.text)}, headers=ORIGIN)
    t = ts._link(outbox[-1])
    people.new_link(path, lee["login"])
    r = c.post("/auth/email/verify", data={"t": t}, headers=ORIGIN)
    assert r.status_code == 400 and "replaced" in r.text
    assert people.by_login(path, lee["login"])["login"] == lee["login"]


def test_a_claim_made_before_a_new_link_cannot_be_approved(board, fake):
    c, path = board
    lee, tok = _link_admin(path)
    fake.google_claims = {"email": "who@else.example", "email_verified": True}
    ts.confirm(c, fake, tok)
    people.new_link(path, lee["login"])
    c.cookies.clear()
    r = c.post(f"/people/{lee['login']}/claim", json={"approve": True}, headers={**ts.CHRIS, **ORIGIN})
    assert r.status_code == 409 and people.by_login(path, lee["login"])["login"] == lee["login"] and not signin.claims(path)


# ── L1: no cross-site GET starts a confirmation ──────────────────────────────────────────────────────────────────────
def test_a_cross_site_get_never_starts_a_confirmation(board):
    c, path = board
    _, tok = _link_admin(path)
    c.cookies.clear()
    c.cookies.set("tr_person", tok)
    r = c.get("/auth/github/start", headers={"Sec-Fetch-Site": "cross-site", "Referer": "https://evil.example/"})
    assert r.status_code == 303
    import sqlite3
    data = [d[0] for d in sqlite3.connect(path).execute("SELECT data FROM board_signin_pending WHERE kind='oauth'")]
    assert data and all('"claim": null' in d for d in data)


def test_a_confirmation_needs_the_pages_csrf_value_and_the_same_origin(board):
    c, path = board
    _, tok = _link_admin(path)
    c.cookies.clear()
    c.cookies.set("tr_person", tok)
    assert c.post("/auth/claim", data={"provider": "google"}, headers=ORIGIN).status_code == 403
    assert c.post("/auth/claim", data={"provider": "google", "csrf": "0" * 32}, headers=ORIGIN).status_code == 403
    good = signin.claim_csrf(tok)
    assert c.post("/auth/claim", data={"provider": "google", "csrf": good}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/auth/claim", data={"provider": "google", "csrf": good}, headers=ORIGIN).status_code == 303


# ── L3: a link holder cannot have the board mail any address ────────────────────────────────────────────────────────
def test_a_link_holder_cannot_send_sign_in_mail_to_any_address(board, outbox):
    c, path = board
    _, tok = people.add_person(path, name="V", role=people.VIEWER, projects=["alpha"])
    c.cookies.clear()
    page = c.get(f"/join?t={tok}")
    assert "Email a sign-in link" not in page.text                 # no admin-set email: only Google or GitHub are offered
    c.cookies.set("tr_person", tok)
    for data in ({"email": "stranger@victim.example"}, {"email": "stranger@victim.example", "claim": signin.claim_csrf(tok)}):
        c.post("/auth/email", data=data, headers=ORIGIN)
    assert not outbox


# ── L2: an emailed link signs in only the browser that asked for it ───────────────────────────────────────────────────
def test_an_email_link_opened_in_another_browser_signs_nobody_in(board, outbox):
    from starlette.testclient import TestClient
    c, _ = board
    c.post("/auth/email", data={"email": "maya@acme.com"}, headers=ORIGIN)
    t = ts._link(outbox[-1])
    victim = TestClient(c.app, follow_redirects=False)
    g = victim.get(f"/auth/email/verify?t={t}")
    assert g.status_code == 403 and "browser you asked from" in g.text and "Email me a sign-in link" in g.text
    r = victim.post("/auth/email/verify", data={"t": t}, headers=ORIGIN)
    assert r.status_code == 403 and not sid_of(r)
    r = c.post("/auth/email/verify", data={"t": t}, headers=ORIGIN)        # still usable where it was asked for
    assert r.status_code == 303 and sid_of(r)


def test_every_link_asked_from_one_browser_works_there(board, outbox):
    c, _ = board
    c.post("/auth/email", data={"email": "maya@acme.com"}, headers=ORIGIN)
    c.post("/auth/email", data={"email": "maya@acme.com"}, headers=ORIGIN)
    first = ts._link(outbox[0])
    assert c.post("/auth/email/verify", data={"t": first}, headers=ORIGIN).status_code == 303


# ── L4: nobody can lock a person out of signing in ───────────────────────────────────────────────────────────────────
def test_another_requester_cannot_lock_a_person_out(board, outbox):
    from starlette.testclient import TestClient
    c, _ = board
    for _ in range(4):
        c.post("/auth/email", data={"email": "maya@acme.com"}, headers=ORIGIN)       # someone else asks for Maya's address
    maya = TestClient(c.app, follow_redirects=False)                                  # Maya, in her own browser
    assert maya.post("/auth/email", data={"email": "maya@acme.com"}, headers=ORIGIN).status_code == 200


def test_the_wait_is_honest_and_the_providers_stay_open(board, outbox):
    c, path = board
    for _ in range(3):
        c.post("/auth/email", data={"email": "maya@acme.com"}, headers=ORIGIN)
    r = c.post("/auth/email", data={"email": "maya@acme.com"}, headers=ORIGIN)
    assert r.status_code == 429 and 0 < int(r.headers["retry-after"]) <= 900
    assert "Try again in 15 minutes" in r.text and "Continue with Google" in r.text
    assert c.get("/auth/google/start").status_code == 303                           # the providers are never limited


def test_the_limit_counts_down_from_the_oldest_try(tmp_path):
    db = str(tmp_path / "l.db")
    for t in (0, 100, 200):
        assert signin.limit(db, [("pair", "k")], now=1000 + t) == 0
    assert signin.limit(db, [("pair", "k")], now=1300) == 600                       # 1000 + 900 - 1300
    assert signin.limit(db, [("pair", "k")], now=1901) == 0


# ── Info items ───────────────────────────────────────────────────────────────────────────────────────────────────────
def test_off_means_no_sign_in_tables_are_made(tmp_path, monkeypatch):
    import os
    import sqlite3

    from starlette.testclient import TestClient
    for k in list(os.environ):
        if k.startswith("TR_"):
            monkeypatch.delenv(k, raising=False)
    path = str(tmp_path / "t.db")
    c = TestClient(ts.me.make_app(path, None), follow_redirects=False)
    assert c.post("/auth/signout", headers={"Cookie": "tr_sid=abc", "Origin": "http://testserver"}).status_code == 303
    assert c.get("/whoami", headers={"Cookie": "tr_sid=abc"}).status_code == 200
    tables = {t[0] for t in sqlite3.connect(path).execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not tables & {"board_sessions", "board_signin_pending", "board_signin_tries", "board_people_claims"}


def test_a_new_sign_in_ends_the_browsers_previous_session(board, fake):
    c, path = board
    first = sid_of(google(c, fake)[0])
    second = sid_of(google(c, fake)[0])                                  # the same browser signs in again
    assert first != second and whoami(c, first).status_code == 403 and whoami(c, second).status_code == 200


def test_an_unknown_email_gets_no_session_that_wakes_up_later(board, fake):
    c, path = board
    fake.google_claims = {"email": "nobody@else.example", "email_verified": True}
    r, _ = google(c, fake)
    assert r.status_code == 403 and "Chris" not in r.text and not sid_of(r)
    people.add_person(path, name="N", role=people.VIEWER, projects=["alpha"], login="nobody@else.example", link=False)
    import sqlite3
    assert sqlite3.connect(path).execute("SELECT COUNT(*) FROM board_sessions").fetchone()[0] == 0
