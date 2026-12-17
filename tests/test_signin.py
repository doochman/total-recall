"""Sign-in with a verified email (signin.py, signin_web.py, BoardAccess): Google and GitHub with mocked providers, the emailed link,
sessions, the same-origin check, moving a link-only person to their email, TR_AUTH_REQUIRE_VERIFIED, and nothing changing when off."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, quote, urlsplit

import httpx
import pytest
from starlette.testclient import TestClient

from total_recall import boards, people, signin, signin_web

_spec = importlib.util.spec_from_file_location("memory_explorer_signin", Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.py")
me = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(me)  # type: ignore[union-attr]

PUBLIC = "https://board.example"
ORIGIN = {"Origin": "http://testserver"}
CHRIS = {"Tailscale-User-Login": "chrisducci@gmail.com"}       # the live admin: known through Tailscale, every board
ENV = {"TR_SERVER_MODE": "1", "TR_TRUST_TAILSCALE": "1", "TR_PUBLIC_URL": PUBLIC,
       "TR_AUTH_GOOGLE_CLIENT_ID": "gid.apps.googleusercontent.com", "TR_AUTH_GOOGLE_CLIENT_SECRET": "gsecret",
       "TR_AUTH_GITHUB_CLIENT_ID": "ghid", "TR_AUTH_GITHUB_CLIENT_SECRET": "ghsecret",
       "TR_SMTP_HOST": "smtp.example", "TR_SMTP_FROM": "board@board.example"}
CLEAR = ("TR_BOARD_OWNERS", "TR_BOARD_GUEST_PROJECTS", "TR_AUTH_REQUIRE_VERIFIED", "TR_BOARD_PUBLIC_URL", "TR_LINK_DAYS", "TR_SESSION_DAYS",
         "TR_SMTP_PORT", "TR_SMTP_USER", "TR_SMTP_PASSWORD")


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class FakeProviders:
    """Google and GitHub as httpx sees them: codes are issued by `authorize`, each works once, and PKCE is checked."""

    def __init__(self):
        self.google_claims: dict = {"email": "maya@acme.com", "email_verified": True}
        self.github_emails: list = [{"email": "maya@acme.com", "primary": True, "verified": True}]
        self.codes: dict = {}
        self.exchanges: list = []

    def authorize(self, location: str) -> tuple[str, str, dict]:
        q = {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}
        code = secrets.token_hex(8)
        self.codes[code] = q
        return code, q["state"], q

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url in (signin.PROVIDERS["google"]["token"], signin.PROVIDERS["github"]["token"]):
            form = dict(parse_qsl(request.content.decode()))
            self.exchanges.append(form)
            issued = self.codes.pop(form.get("code"), None)
            if not issued or form["redirect_uri"] != issued["redirect_uri"] or form["client_id"] != issued["client_id"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            if _b64(hashlib.sha256(form["code_verifier"].encode()).digest()) != issued["code_challenge"]:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "PKCE"})
            if "google" in url:
                claims = {"iss": "https://accounts.google.com", "aud": issued["client_id"], "exp": time.time() + 300,
                          "nonce": issued.get("nonce"), **self.google_claims}
                jwt = ".".join(_b64(json.dumps(x).encode()) for x in ({"alg": "RS256"}, claims)) + ".sig"
                return httpx.Response(200, json={"access_token": "ya29.x", "id_token": jwt})
            return httpx.Response(200, json={"access_token": "gho_x", "token_type": "bearer"})
        if url == signin.PROVIDERS["github"]["emails"]:
            assert request.headers["authorization"] == "Bearer gho_x"
            return httpx.Response(200, json=self.github_emails)
        return httpx.Response(404)


@pytest.fixture()
def env(monkeypatch):
    for k in CLEAR:
        monkeypatch.delenv(k, raising=False)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    return monkeypatch


@pytest.fixture()
def fake(monkeypatch):
    f = FakeProviders()
    monkeypatch.setattr(signin, "transport", httpx.MockTransport(f.handler))
    return f


@pytest.fixture()
def outbox(monkeypatch):
    sent: list = []
    monkeypatch.setattr(signin, "mailer", lambda smtp, to, subject, body: sent.append({"to": to, "subject": subject, "body": body}))
    monkeypatch.setattr(signin, "background", lambda fn: fn())
    return sent


@pytest.fixture()
def board(tmp_path, env, fake, outbox):
    path = str(tmp_path / "t.db")
    sqlite3.connect(path).close()
    people.add_person(path, name="Chris", role=people.ADMIN, projects="*", login="chrisducci@gmail.com", link=False)
    people.add_person(path, name="Maya", role=people.MAINTAINER, projects=["alpha"], login="maya@acme.com", link=False)
    c = TestClient(me.make_app(path, None), follow_redirects=False, base_url="https://testserver")   # https: __Host- cookies
    for project in ("alpha", "beta"):
        assert c.post("/tasks", headers={**CHRIS, **ORIGIN}, json={"title": f"A card in {project}", "project": project,
                                                                  "metadata": {"project": project}}).status_code == 200
    return c, path


def google(c, fake, next_path="/board", headers=None):
    r = c.get(f"/auth/google/start?next={next_path}", headers=headers or {})
    assert r.status_code == 303, r.text
    code, state, q = fake.authorize(r.headers["location"])
    return c.get(f"/auth/google/callback?state={state}&code={code}"), q


def github(c, fake):
    r = c.get("/auth/github/start")
    code, state, q = fake.authorize(r.headers["location"])
    return c.get(f"/auth/github/callback?state={state}&code={code}"), q


def sid_of(r) -> str:
    for v in r.headers.get_list("set-cookie"):
        if v.startswith(signin_web.sid_name() + "=") and "Max-Age=0" not in v:
            return v.split(";", 1)[0].split("=", 1)[1]
    return ""


def cookie(sid: str) -> str:
    """The Cookie header that carries a session (named __Host-tr_sid on an https board)."""
    return f"{signin_web.sid_name()}={sid}"


def whoami(c, sid):
    c.cookies.clear()
    return c.get("/whoami", headers={"Cookie": cookie(sid)})


# ── nothing changes when it is not set up ──────────────────────────────────────────────────────────────────────────
def test_off_by_default_nothing_changes(tmp_path, monkeypatch):
    for k in (*CLEAR, *ENV):
        monkeypatch.delenv(k, raising=False)
    path = str(tmp_path / "t.db")
    c = TestClient(me.make_app(path, None), follow_redirects=False)
    assert signin.config()["on"] is False and signin.config()["methods"] == []
    assert c.get("/signin").status_code == 404 and c.get("/auth/google/start").status_code == 404
    assert c.post("/auth/email", data={"email": "a@b.co"}).status_code == 404
    who = c.get("/whoami").json()
    assert who["role"] == "admin" and who["signin"]["on"] is False
    r = c.post("/people", json={"name": "Ann", "role": "viewer", "projects": ["a"], "email": "Ann@Example.com"})
    assert r.status_code == 200 and "/join?t=" in r.json()["link"] and r.json()["person"]["login"] == "ann@example.com"
    tok = r.json()["link"].split("t=", 1)[1]
    assert c.get(f"/join?t={tok}").status_code == 303                             # the link signs in exactly as before


def test_providers_need_a_public_https_address_and_secrets_may_come_from_files(tmp_path):
    f = tmp_path / "gsecret"
    f.write_text("from-a-file\n")
    base = {"TR_AUTH_GOOGLE_CLIENT_ID": "id", "TR_AUTH_GOOGLE_CLIENT_SECRET_FILE": str(f)}
    assert signin.config(base)["methods"] == []                                       # no public address: nothing offered
    assert signin.config({**base, "TR_PUBLIC_URL": "http://board.example"})["methods"] == []   # not https
    cfg = signin.config({**base, "TR_BOARD_PUBLIC_URL": "https://b.example/"})
    assert cfg["methods"] == ["google"] and cfg["google"]["secret"] == "from-a-file" and cfg["public"] == "https://b.example"
    smtp = signin.config({"TR_PUBLIC_URL": "https://b.example", "TR_SMTP_HOST": "m", "TR_SMTP_FROM": "x@b.example", "TR_SMTP_PASSWORD_FILE": str(f)})
    assert smtp["methods"] == ["email"] and smtp["smtp"]["password"] == "from-a-file" and smtp["smtp"]["port"] == 587


# ── Google ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_google_signs_in_a_person_on_the_people_page(board, fake):
    c, path = board
    r, q = google(c, fake)
    assert q["redirect_uri"] == f"{PUBLIC}/auth/google/callback" and q["code_challenge_method"] == "S256" and q["nonce"] and q["state"]
    assert r.status_code == 303 and r.headers["location"] == "/board"
    set_ = next(v for v in r.headers.get_list("set-cookie") if v.startswith("__Host-tr_sid="))
    assert "HttpOnly" in set_ and "SameSite=Lax" in set_ and "Path=/;" in set_ and "Secure" in set_ and "Domain" not in set_
    sid = sid_of(r)
    me_ = whoami(c, sid).json()
    assert (me_["name"], me_["role"], me_["projects"]) == ("Maya", "maintainer", ["alpha"])
    assert me_["signin"]["verified_via"] == "google" and me_["signin"]["email"] == "maya@acme.com" and me_["signin"]["session"]
    assert people.by_login(path, "maya@acme.com")["verified_via"] == "google"
    dump = "\n".join(sqlite3.connect(path).iterdump())
    assert sid not in dump and "ya29" not in dump and "gsecret" not in dump               # the session is kept only as a hash


def test_google_refuses_an_unverified_email_a_wrong_audience_and_a_wrong_nonce(board, fake):
    c, _ = board
    fake.google_claims = {"email": "maya@acme.com", "email_verified": False}
    r, _ = google(c, fake)
    assert r.status_code == 400 and "not verified" in r.text and not sid_of(r)
    fake.google_claims = {"email": "maya@acme.com", "email_verified": True, "aud": "someone-else"}
    r, _ = google(c, fake)
    assert r.status_code == 400 and not sid_of(r)
    fake.google_claims = {"email": "maya@acme.com", "email_verified": True, "nonce": "replayed"}
    r, _ = google(c, fake)
    assert r.status_code == 400 and not sid_of(r)


def test_the_email_is_lower_cased_and_trimmed(board, fake):
    c, _ = board
    fake.google_claims = {"email": "  Maya@ACME.com ", "email_verified": True}
    r, _ = google(c, fake)
    assert whoami(c, sid_of(r)).json()["name"] == "Maya"


# ── GitHub ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_github_uses_the_verified_primary(board, fake):
    c, _ = board
    r, q = github(c, fake)
    assert q["redirect_uri"] == f"{PUBLIC}/auth/github/callback" and q["code_challenge_method"] == "S256"
    assert whoami(c, sid_of(r)).json()["signin"]["verified_via"] == "github"


def test_github_never_uses_an_unverified_email(board, fake):
    c, _ = board
    fake.github_emails = [{"email": "maya@acme.com", "primary": True, "verified": False}]
    r, _ = github(c, fake)
    assert r.status_code == 400 and not sid_of(r)
    fake.github_emails = [{"email": "maya@acme.com", "primary": True, "verified": False}, {"email": "me@home.example", "verified": True}]
    r, _ = github(c, fake)
    assert r.status_code == 403 and "me@home.example" in r.text                      # the verified one, which the board does not know


def test_github_with_several_verified_emails_on_the_board_asks_which(board, fake):
    c, path = board
    people.add_person(path, name="Maya at home", role=people.VIEWER, projects=["beta"], login="maya@home.example", link=False)
    fake.github_emails = [{"email": "private@users.noreply.github.com", "primary": True, "verified": True},
                          {"email": "maya@acme.com", "verified": True}, {"email": "maya@home.example", "verified": True}]
    r, _ = github(c, fake)
    assert r.status_code == 200 and "maya@acme.com" in r.text and "maya@home.example" in r.text
    k = r.text.split("name=k value='", 1)[1].split("'", 1)[0]
    assert c.post("/auth/pick", data={"k": k, "email": "someone@else.example"}, headers=ORIGIN).status_code == 400
    r, _ = github(c, fake)
    k = r.text.split("name=k value='", 1)[1].split("'", 1)[0]
    r = c.post("/auth/pick", data={"k": k, "email": "maya@home.example"}, headers=ORIGIN)
    assert r.status_code == 303 and whoami(c, sid_of(r)).json()["name"] == "Maya at home"


# ── the round trip itself ───────────────────────────────────────────────────────────────────────────────────────────
def test_state_must_match_the_cookie_and_is_used_once(board, fake):
    c, _ = board
    r = c.get("/auth/google/start")
    code, state, _ = fake.authorize(r.headers["location"])
    c.cookies.clear()                                                                 # the callback in another browser: no cookie
    assert c.get(f"/auth/google/callback?state={state}&code={code}").status_code == 400
    r = c.get("/auth/google/start")
    code, state, _ = fake.authorize(r.headers["location"])
    assert c.get(f"/auth/google/callback?state=forged{state}&code={code}").status_code == 400     # mismatch
    assert c.get(f"/auth/google/callback?code={code}").status_code == 400                         # missing
    r = c.get("/auth/google/start")
    code, state, _ = fake.authorize(r.headers["location"])
    c.cookies.set("__Host-tr_oauth", state, path="/")
    first = c.get(f"/auth/google/callback?state={state}&code={code}")
    assert first.status_code == 303
    c.cookies.set("__Host-tr_oauth", state, path="/")
    replay = c.get(f"/auth/google/callback?state={state}&code={code}")                # the same callback again
    assert replay.status_code == 400 and "already used" in replay.text and not sid_of(replay)


def test_a_replayed_code_is_refused_by_the_exchange(board, fake):
    c, _ = board
    r = c.get("/auth/google/start")
    code, _, _ = fake.authorize(r.headers["location"])
    fake.codes.pop(code)                                                               # the provider already used it
    r2 = c.get("/auth/google/start")
    _, state2, _ = fake.authorize(r2.headers["location"])
    r = c.get(f"/auth/google/callback?state={state2}&code={code}")
    assert r.status_code == 400 and not sid_of(r)


def test_the_redirect_uri_is_exact_whatever_host_the_request_names(board, fake):
    c, _ = board
    r, q = google(c, fake, headers={"Host": "evil.example", "X-Forwarded-Host": "evil.example"})
    assert q["redirect_uri"] == f"{PUBLIC}/auth/google/callback"
    assert fake.exchanges[-1]["redirect_uri"] == f"{PUBLIC}/auth/google/callback"
    assert "gsecret" not in r.text


def test_the_provider_saying_no_changes_nothing(board):
    c, _ = board
    r = c.get("/auth/google/start")
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    r = c.get(f"/auth/google/callback?state={state}&error=access_denied")
    assert r.status_code == 400 and not sid_of(r)


@pytest.mark.parametrize("bad", ["//evil.example/x", "https://evil.example", "/\\evil.example", "javascript:alert(1)", "evil.example",
                                 "/\r\nSet-Cookie:x", "/auth/signout", "http:/evil.example", "/\t/evil.example"])
def test_next_never_leaves_the_board(board, fake, bad):
    c, _ = board
    r, _ = google(c, fake, next_path=quote(bad, safe=""))
    assert r.status_code == 303 and r.headers["location"] == "/board"
    assert signin.safe_next(bad) == "/board"


def test_next_keeps_a_path_on_the_board(board, fake):
    c, _ = board
    r, _ = google(c, fake, next_path="/board%23settings/you")
    assert r.headers["location"] == "/board#settings/you"


# ── who a verified email is ─────────────────────────────────────────────────────────────────────────────────────────
def test_an_unknown_verified_email_is_nobody_and_gets_no_session(board, fake):
    c, path = board
    fake.google_claims = {"email": "stranger@else.example", "email_verified": True}
    r, _ = google(c, fake)
    assert r.status_code == 403 and "Signed in as" in r.text and "stranger@else.example" in r.text
    assert "Chris" not in r.text and "board's owner" in r.text                           # names no one to a stranger
    assert not sid_of(r)
    assert sqlite3.connect(path).execute("SELECT COUNT(*) FROM board_sessions").fetchone()[0] == 0
    assert people.by_login(path, "stranger@else.example") is None                      # no automatic join
    people.add_person(path, name="Stranger", role=people.VIEWER, projects=["beta"], login="stranger@else.example", link=False)
    r, _ = google(c, fake)                                                               # once an admin adds them, they sign in
    assert whoami(c, sid_of(r)).json()["role"] == "viewer"


def test_a_session_whose_person_is_gone_is_nobody(board):
    c, path = board
    sid = signin.start_session(path, "gone@else.example", "gone@else.example", "google")      # e.g. an owner taken off TR_BOARD_OWNERS
    c.cookies.clear()
    h = {"Cookie": cookie(sid)}
    assert c.get("/whoami", headers=h).status_code == 403 and c.get("/tasks", headers=h).status_code == 403
    page = c.get("/board", headers={**h, "Accept": "text/html"})
    assert page.status_code == 403 and "don't have access" in page.text


def test_an_owner_email_is_an_admin(board, fake, env):
    c, _ = board
    env.setenv("TR_BOARD_OWNERS", "boss@acme.com")
    fake.google_claims = {"email": "boss@acme.com", "email_verified": True}
    r, _ = google(c, fake)
    assert whoami(c, sid_of(r)).json()["role"] == "admin"


def test_tailscale_logins_keep_working(board):
    c, _ = board
    who = c.get("/whoami", headers=CHRIS).json()
    assert who["role"] == "admin" and who["signin"]["verified_via"] == "tailscale" and who["signin"]["email"] == "chrisducci@gmail.com"


def test_a_stale_unknown_session_does_not_hide_a_tailscale_login(board, fake):
    c, _ = board
    sid = signin.start_session(board[1], "stranger@else.example", "stranger@else.example", "google")
    c.cookies.clear()
    assert c.get("/whoami", headers={**CHRIS, "Cookie": cookie(sid)}).json()["role"] == "admin"


def test_cookies_are_host_prefixed_and_secure_on_an_https_board(board, fake):
    c, _ = board
    r = c.get("/auth/google/start", headers={"Host": "plain.example"})      # whatever the request says, the board is https
    assert r.headers["set-cookie"].startswith("__Host-tr_oauth=") and "Secure" in r.headers["set-cookie"]
    code, state, _ = fake.authorize(r.headers["location"])
    r = c.get(f"/auth/google/callback?state={state}&code={code}", headers={"Cookie": f"__Host-tr_oauth={state}"})
    set_ = next(v for v in r.headers.get_list("set-cookie") if v.startswith("__Host-tr_sid="))
    assert "Secure" in set_ and "Path=/;" in set_
    c.cookies.clear()
    assert c.get("/whoami", headers={"Cookie": f"tr_sid={sid_of(r)}"}).status_code == 403    # the unprefixed name is not read


def test_a_nobody_is_sent_to_sign_in(board):
    c, _ = board
    r = c.get("/board", headers={"Accept": "text/html"})
    assert r.status_code == 303 and r.headers["location"] == "/signin?next=/board"
    page = c.get("/signin")
    assert page.status_code == 200 and "Continue with Google" in page.text and "Continue with GitHub" in page.text and "Email me a sign-in link" in page.text


def test_the_sign_in_page_offers_only_what_is_set_up(board, env):
    c, _ = board
    env.delenv("TR_AUTH_GITHUB_CLIENT_ID")
    env.delenv("TR_SMTP_HOST")
    page = c.get("/signin").text
    assert "Continue with Google" in page and "GitHub" not in page and "Email me" not in page
    assert c.get("/auth/github/start").status_code == 404


# ── the email link ──────────────────────────────────────────────────────────────────────────────────────────────────
def _link(mail) -> str:
    return mail["body"].split("/auth/email/verify?t=", 1)[1].split()[0]


def test_the_email_link_is_scanner_safe_and_single_use(board, outbox):
    c, _ = board
    r = c.post("/auth/email", data={"email": " Maya@Acme.com "}, headers=ORIGIN)
    assert r.status_code == 200 and "Check your email" in r.text
    assert len(outbox) == 1 and outbox[0]["to"] == "maya@acme.com" and f"{PUBLIC}/auth/email/verify?t=" in outbox[0]["body"]
    t = _link(outbox[0])
    for _ in range(3):                                                                  # a mail scanner fetching it changes nothing
        g = c.get(f"/auth/email/verify?t={t}")
        assert g.status_code == 200 and "maya@acme.com" in g.text and 'method=post' in g.text and not sid_of(g)
    r = c.post("/auth/email/verify", data={"t": t}, headers=ORIGIN)
    assert r.status_code == 303 and whoami(c, sid_of(r)).json()["signin"]["verified_via"] == "email"
    assert c.post("/auth/email/verify", data={"t": t}, headers=ORIGIN).status_code == 410
    assert c.get(f"/auth/email/verify?t={t}").status_code == 410


def test_the_email_link_expires(board, outbox):
    c, path = board
    c.post("/auth/email", data={"email": "maya@acme.com"}, headers=ORIGIN)
    t = _link(outbox[0])
    conn = sqlite3.connect(path)
    conn.execute("UPDATE board_signin_pending SET expires_at = ? WHERE kind = 'email'", (time.time() - 1,))
    conn.commit()
    conn.close()
    assert c.post("/auth/email/verify", data={"t": t}, headers=ORIGIN).status_code == 410
    assert signin.EMAIL_LINK_SECONDS == 900


def test_the_email_answer_does_not_say_who_is_on_the_board(board, outbox, monkeypatch):
    c, _ = board
    known = c.post("/auth/email", data={"email": "maya@acme.com"}, headers=ORIGIN)
    unknown = c.post("/auth/email", data={"email": "nobody@acme.com"}, headers=ORIGIN)
    assert known.status_code == unknown.status_code == 200
    assert known.text.replace("maya@acme.com", "X") == unknown.text.replace("nobody@acme.com", "X")
    assert [m["to"] for m in outbox] == ["maya@acme.com"]
    # The same time, too: the mail goes out after the answer, so a slow mail server does not show who is known.
    threads: list = []

    def later(fn):
        threads.append(threading.Thread(target=fn, daemon=True))
        threads[-1].start()
    slow: list = []
    monkeypatch.setattr(signin, "background", later)
    monkeypatch.setattr(signin, "mailer", lambda smtp, to, *a: (time.sleep(1.5), slow.append(to)))
    for email in ("maya@acme.com", "ghost@acme.com"):
        t0 = time.monotonic()
        assert c.post("/auth/email", data={"email": email}, headers=ORIGIN).status_code == 200
        assert time.monotonic() - t0 < 1.0
    for t in threads:
        t.join(5)
    assert slow == ["maya@acme.com"]


def test_sign_in_emails_are_rate_limited_per_address_and_per_caller(board, outbox):
    c, _ = board
    codes = [c.post("/auth/email", data={"email": "maya@acme.com"}, headers=ORIGIN).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429] and len(outbox) == 3
    codes = [c.post("/auth/email", data={"email": f"x{i}@acme.com"}, headers=ORIGIN).status_code for i in range(8)]
    assert codes[-1] == 429 and codes.count(200) == signin.LIMITS["ip"][0] - 3          # a refused try is not counted


def test_behind_a_trusted_proxy_the_limit_is_per_forwarded_caller(board, outbox):
    c, _ = board
    from total_recall import signin_web
    scope = {"client": ("127.0.0.1", 1)}
    assert signin_web.caller(scope, {"x-forwarded-for": "6.6.6.6, 100.64.0.7"}) == "100.64.0.7"     # the hop the proxy added
    assert signin_web.caller({"client": ("203.0.113.9", 1)}, {"x-forwarded-for": "100.64.0.7"}) == "203.0.113.9"   # not a proxy


def test_a_bad_email_is_refused_in_words(board):
    c, _ = board
    r = c.post("/auth/email", data={"email": "not-an-email"}, headers=ORIGIN)
    assert r.status_code == 422 and "not an email" in r.text


# ── sessions ────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_a_session_expires(board, fake):
    c, path = board
    sid = sid_of(google(c, fake)[0])
    conn = sqlite3.connect(path)
    conn.execute("UPDATE board_sessions SET expires_at = ?", (time.time() - 1,))
    conn.commit()
    conn.close()
    assert whoami(c, sid).status_code == 403


def test_sign_out_and_sign_out_everywhere(board, fake):
    c, path = board
    a = sid_of(google(c, fake)[0])
    c.cookies.clear()                                                    # another browser
    b = sid_of(google(c, fake)[0])
    c.cookies.clear()
    r = c.post("/auth/signout", headers={**ORIGIN, "Cookie": cookie(a)})
    assert r.status_code == 303 and any(v.startswith("__Host-tr_sid=;") for v in r.headers.get_list("set-cookie"))
    assert whoami(c, a).status_code == 403 and whoami(c, b).status_code == 200
    c2 = sid_of(google(c, fake)[0])
    assert whoami(c, c2).json()["signin"]["sessions"] == 2
    c.cookies.clear()
    c.post("/auth/signout/everywhere", headers={**ORIGIN, "Cookie": cookie(b)})
    assert whoami(c, b).status_code == 403 and whoami(c, c2).status_code == 403


def test_removing_a_person_or_changing_their_role_takes_effect_at_once(board, fake):
    c, path = board
    sid = sid_of(google(c, fake)[0])
    c.cookies.clear()
    assert c.patch("/people/maya@acme.com", json={"role": "viewer"}, headers={**CHRIS, **ORIGIN}).status_code == 200
    assert whoami(c, sid).json()["role"] == "viewer"
    assert c.delete("/people/maya@acme.com", headers={**CHRIS, **ORIGIN}).status_code == 200
    assert whoami(c, sid).status_code == 403
    assert sqlite3.connect(path).execute("SELECT COUNT(*) FROM board_sessions WHERE login = 'maya@acme.com'").fetchone()[0] == 0


def test_a_write_riding_on_a_cookie_must_come_from_this_board(board, fake):
    c, _ = board
    sid = sid_of(google(c, fake)[0])
    c.cookies.clear()
    body = {"title": "x", "project": "alpha", "metadata": {"project": "alpha"}}
    jar = {"Cookie": cookie(sid)}
    assert c.post("/tasks", json=body, headers=jar).status_code == 403                                   # no Origin, Referer or Fetch header
    assert c.post("/tasks", json=body, headers={**jar, "Origin": "https://evil.example"}).status_code == 403
    assert c.post("/tasks", json=body, headers={**jar, "Origin": "null"}).status_code == 403
    assert c.post("/tasks", json=body, headers={**jar, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.post("/tasks", json=body, headers={**jar, "Referer": "https://evil.example/x"}).status_code == 403
    assert c.post("/auth/signout", headers={**jar, "Origin": "https://evil.example"}).status_code == 403
    assert c.post("/tasks", json=body, headers={**jar, **ORIGIN}).status_code == 200
    assert c.post("/tasks", json=body, headers={**jar, "Origin": PUBLIC}).status_code == 200                # the public address too
    assert c.post("/tasks", json=body, headers={**jar, "Sec-Fetch-Site": "same-origin"}).status_code == 200


# ── invites by email ────────────────────────────────────────────────────────────────────────────────────────────────
def test_an_invite_by_email_makes_no_link_and_sends_the_sign_in(board, outbox):
    c, path = board
    r = c.post("/people", json={"name": "Ann", "role": "guest", "projects": ["beta"], "email": " Ann@Example.COM "}, headers={**CHRIS, **ORIGIN})
    assert r.status_code == 200, r.text
    j = r.json()
    assert "link" not in j and j["person"]["login"] == "ann@example.com" and not j["person"]["has_link"]
    assert j["signin"]["emailed"] and "ann@example.com" in j["signin"]["text"] and PUBLIC in j["signin"]["text"]
    assert outbox[-1]["to"] == "ann@example.com" and "/auth/email/verify?t=" in outbox[-1]["body"]
    t = _link(outbox[-1])
    r = c.post("/auth/email/verify", data={"t": t}, headers=ORIGIN)
    assert whoami(c, sid_of(r)).json()["name"] == "Ann"
    bad = c.post("/people", json={"name": "B", "role": "guest", "projects": ["beta"], "email": "b@"}, headers={**CHRIS, **ORIGIN})
    assert bad.status_code == 422 and "not an email" in bad.json()["error"]


def test_without_mail_the_invite_gives_words_to_send(board, env):
    c, _ = board
    env.delenv("TR_SMTP_HOST")
    j = c.post("/people", json={"name": "Ann", "role": "guest", "projects": ["beta"], "email": "ann@example.com"}, headers={**CHRIS, **ORIGIN}).json()
    assert not j["signin"]["emailed"] and "sign in as ann@example.com with Google or GitHub" in j["signin"]["text"]


def test_an_agent_token_for_someone_who_signs_in_with_email(board):
    c, _ = board
    r = c.post("/people/maya@acme.com/link", headers={**CHRIS, **ORIGIN})
    assert r.status_code == 200 and r.json()["agent"] is True
    tok = r.json()["link"].split("t=", 1)[1]
    c.cookies.clear()
    assert c.get("/whoami", headers={"Authorization": f"Bearer {tok}"}).json()["name"] == "Maya"


# ── moving link-only people ─────────────────────────────────────────────────────────────────────────────────────────
@pytest.fixture()
def linked(board):
    """Lee: a link-only maintainer of alpha who made a board, commented, and has inbox time."""
    c, path = board
    lee, tok = people.add_person(path, name="Lee", role=people.MAINTAINER, projects=["alpha"])
    h = {"Authorization": f"Bearer {tok}", **ORIGIN}
    assert c.post("/boards", json={"title": "Lee's board", "name": "lee-board"}, headers=h).status_code == 200
    card = c.get("/tasks?project=alpha", headers=h).json()["tasks"][0]["id"]
    assert c.post(f"/tasks/{card}/comments", json={"body": "my note"}, headers=h).status_code == 200
    c.post("/presence", headers=h)
    return c, path, lee, tok, card


def csrf_of(page: str) -> str:
    return page.split('name="csrf" value="', 1)[1].split('"', 1)[0]


def confirm(c, fake, tok, provider="google"):
    """A link-only person opens their link and presses a provider on the confirmation page (a same-origin POST with its CSRF value)."""
    c.cookies.clear()
    page = c.get(f"/join?t={tok}")
    assert page.status_code == 200 and "Confirm it" in page.text
    c.cookies.set("tr_person", tok)
    r = c.post("/auth/claim", data={"csrf": csrf_of(page.text), "provider": provider}, headers=ORIGIN)
    assert r.status_code == 303, r.text
    code, state, _ = fake.authorize(r.headers["location"])
    return c.get(f"/auth/{provider}/callback?state={state}&code={code}")


def test_a_link_person_with_an_admin_set_email_moves_to_it(linked, fake):
    c, path, lee, tok, card = linked
    assert c.patch(f"/people/{lee['login']}", json={"email": "Lee@Acme.com"}, headers={**CHRIS, **ORIGIN}).status_code == 200
    c.cookies.clear()
    r = c.get(f"/join?t={tok}")
    assert r.status_code == 200 and "lee@acme.com" in r.text and "Not now" in r.text
    assert any(v.startswith(f"tr_person={tok}") for v in r.headers.get_list("set-cookie"))
    fake.google_claims = {"email": "lee@acme.com", "email_verified": True}
    r = confirm(c, fake, tok)
    assert r.status_code == 303 and any(v.startswith("tr_person=;") for v in r.headers.get_list("set-cookie"))
    moved = people.by_login(path, "lee@acme.com")
    assert (moved["name"], moved["role"], moved["projects"], moved["has_link"]) == ("Lee", "maintainer", ["alpha", "lee-board"], False)
    assert moved["verified_via"] == "google" and people.by_login(path, lee["login"])["login"] == "lee@acme.com"   # old -> new
    assert boards.get(path, "lee-board")["created_by"] == "lee@acme.com"
    assert sqlite3.connect(path).execute("SELECT COUNT(*) FROM board_presence WHERE person = ?", (lee["login"],)).fetchone()[0] == 0
    c.cookies.clear()
    assert c.get("/whoami", headers={"Authorization": f"Bearer {tok}"}).status_code == 403             # the old link is revoked
    me_ = whoami(c, sid_of(r)).json()
    assert (me_["name"], me_["role"]) == ("Lee", "maintainer")
    comments = c.get(f"/tasks/{card}/comments", headers={"Cookie": cookie(sid_of(r))}).json()
    assert any(x.get("author") == "Lee" and x.get("body") == "my note" for x in comments["results"])   # history keeps the name
    access = c.get("/boards/lee-board/access", headers={"Cookie": cookie(sid_of(r))}).json()
    assert access["can_manage"]                                                         # still the board's creator


def test_the_wrong_email_does_not_move_anyone(linked, fake):
    c, path, lee, tok, _ = linked
    c.patch(f"/people/{lee['login']}", json={"email": "lee@acme.com"}, headers={**CHRIS, **ORIGIN})
    fake.google_claims = {"email": "lee@gmail.example", "email_verified": True}
    r = confirm(c, fake, tok)
    assert r.status_code == 400 and "lee@acme.com" in r.text
    assert people.by_login(path, lee["login"])["login"] == lee["login"] and people.by_token(path, tok)


def test_with_no_email_set_the_move_waits_for_an_admin(linked, fake):
    c, path, lee, tok, _ = linked
    fake.github_emails = [{"email": "lee@home.example", "primary": True, "verified": True}]
    r = confirm(c, fake, tok, "github")
    assert r.status_code == 200 and "approves" in r.text and not sid_of(r)                # pending: no session, no access
    assert people.by_login(path, lee["login"])["login"] == lee["login"] and people.by_token(path, tok)
    c.cookies.clear()
    row = next(p for p in c.get("/people", headers=CHRIS).json()["people"] if p["name"] == "Lee")
    assert row["kind"] == "link" and row["claim"]["email"] == "lee@home.example" and row["claim"]["via"] == "github"
    r = c.post(f"/people/{lee['login']}/claim", json={"approve": True, "email": "lee@home.example"}, headers={**CHRIS, **ORIGIN})
    assert r.status_code == 200 and r.json()["person"]["login"] == "lee@home.example"
    row = next(p for p in c.get("/people", headers=CHRIS).json()["people"] if p["name"] == "Lee")
    assert row["login"] == "lee@home.example" and row["verified_via"] == "github" and row["kind"] == "email" and not row["claim"]


def test_an_admin_rejects_a_claim(linked, fake):
    c, path, lee, tok, _ = linked
    fake.google_claims = {"email": "who@else.example", "email_verified": True}
    confirm(c, fake, tok)
    c.cookies.clear()
    assert c.post(f"/people/{lee['login']}/claim", json={"approve": False}, headers={**CHRIS, **ORIGIN}).json()["approved"] is False
    assert people.by_login(path, lee["login"])["login"] == lee["login"]
    assert c.post(f"/people/{lee['login']}/claim", json={"approve": True}, headers={**CHRIS, **ORIGIN}).status_code == 404
    _, guest_tok = people.add_person(path, name="G", role=people.GUEST, projects=["alpha"])
    assert c.post(f"/people/{lee['login']}/claim", json={"approve": True},
                  headers={"Authorization": f"Bearer {guest_tok}", **ORIGIN}).status_code == 403            # admins only


def test_a_link_person_confirms_by_email_link_to_the_admin_set_address(linked, outbox):
    c, path, lee, tok, _ = linked
    c.patch(f"/people/{lee['login']}", json={"email": "lee@mail.example"}, headers={**CHRIS, **ORIGIN})
    c.cookies.clear()
    page = c.get(f"/join?t={tok}")
    assert "Email a sign-in link to lee@mail.example" in page.text
    c.cookies.set("tr_person", tok)
    c.post("/auth/email", data={"email": "lee@mail.example", "claim": csrf_of(page.text)}, headers=ORIGIN)
    assert outbox and outbox[-1]["to"] == "lee@mail.example"
    r = c.post("/auth/email/verify", data={"t": _link(outbox[-1])}, headers=ORIGIN)
    assert r.status_code == 303 and people.by_login(path, "lee@mail.example")["name"] == "Lee"


def test_admin_email_for_a_link_person_is_checked(linked):
    c, _, lee, _, _ = linked
    h = {**CHRIS, **ORIGIN}
    assert c.patch(f"/people/{lee['login']}", json={"email": "nope"}, headers=h).status_code == 422
    assert c.patch(f"/people/{lee['login']}", json={"email": "maya@acme.com"}, headers=h).status_code == 422     # someone else's
    assert c.patch("/people/maya@acme.com", json={"email": "x@acme.com"}, headers=h).status_code == 422          # not a link person


def test_require_verified_refuses_link_cookies_but_not_agent_tokens(linked, env):
    c, _, lee, tok, _ = linked
    env.setenv("TR_AUTH_REQUIRE_VERIFIED", "1")
    c.cookies.clear()
    assert c.get("/whoami", headers={"Cookie": f"tr_person={tok}"}).status_code == 403
    assert c.get("/whoami", headers={"Authorization": f"Bearer {tok}"}).json()["name"] == "Lee"
    r = c.get(f"/join?t={tok}")
    assert r.status_code == 200 and "Confirm it" in r.text and "Not now" not in r.text
    env.delenv("TR_AUTH_REQUIRE_VERIFIED")
    c.cookies.clear()
    assert c.get("/whoami", headers={"Cookie": f"tr_person={tok}"}).json()["name"] == "Lee"                    # until then, links work


def test_access_log_lines_never_carry_sign_in_secrets():
    import logging
    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                            ("1.2.3.4", "GET", "/auth/google/callback?state=s&code=c", "1.1", 303), None)
    me._HideSecretsInPaths().filter(rec)
    assert "code=c" not in rec.getMessage() and "/auth/google/callback" in rec.getMessage()
    rec.args = ("1.2.3.4", "GET", "/auth/email/verify?t=secret", "1.1", 200)
    me._HideSecretsInPaths().filter(rec)
    assert "secret" not in rec.getMessage()
