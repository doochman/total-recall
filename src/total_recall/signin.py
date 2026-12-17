"""Sign-in with a verified email: Google, GitHub, or a one-time link sent by email. Off until configured.

A person on the board is known by an email address a provider has verified, not by a link that can be forwarded. This module holds
the parts that are not HTTP: the configuration, the providers' code exchange, the one-time email links, server-side sessions, rate
limits, and moving a link-only person over to their verified email (``adopt``). The board's middleware (``tools/memory_explorer.py``)
and ``signin_web.py`` serve the pages and routes.

Settings (environment; every secret may instead be read from a file named by the same variable with ``_FILE``):

* ``TR_PUBLIC_URL`` (or the older ``TR_BOARD_PUBLIC_URL``): the board's public base, https. Redirect URIs are built from it, never
  from a request's Host header. Without it no provider is offered.
* ``TR_AUTH_GOOGLE_CLIENT_ID`` / ``TR_AUTH_GOOGLE_CLIENT_SECRET``; ``TR_AUTH_GITHUB_CLIENT_ID`` / ``TR_AUTH_GITHUB_CLIENT_SECRET``.
* ``TR_SMTP_HOST``, ``TR_SMTP_PORT`` (587; 465 is TLS from the start), ``TR_SMTP_USER``, ``TR_SMTP_PASSWORD``, ``TR_SMTP_FROM``:
  the email link. STARTTLS is required, except to a relay on this machine (localhost).
* ``TR_AUTH_REQUIRE_VERIFIED=1``: a personal link's cookie no longer signs a person in; Bearer tokens (agents, scripts) still work.
* ``TR_SESSION_DAYS`` (14).

Security decisions, in one place:

* authorization code flow with ``state`` (bound to a short-lived HttpOnly cookie and kept server-side, single use), PKCE S256 for
  both providers, and ``nonce`` for Google; the redirect URI is exact and the same in the request and the exchange;
* Google: the ID token is taken from the token endpoint over TLS, in direct exchange for the code, so (OpenID Connect Core 3.1.3.7)
  its issuer, audience, expiry and nonce are checked rather than its signature; ``email_verified`` must be true;
* GitHub: only an email ``/user/emails`` says is verified is used;
* emails are trimmed and lower-cased; an email from the browser is never believed;
* tokens, codes and secrets are never logged; tokens, session ids and link tokens are stored only as SHA-256 hashes.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import smtplib
import sqlite3
import ssl
import threading
import time
from email.message import EmailMessage
from typing import Any, Callable, Mapping
from urllib.parse import urlencode, urlsplit

from total_recall import people

log = logging.getLogger(__name__)

STATE_SECONDS = 600          # a provider round trip must finish within ten minutes
EMAIL_LINK_SECONDS = 900     # an emailed sign-in link works for fifteen minutes, once
INVITE_SECONDS = 24 * 3600   # the sign-in link inside an invitation works for a day, once
SEEN_EVERY = 300             # a session's "last seen" is written at most this often
# Sign-in emails, (count, seconds): per address from one requester (a browser at an address), per caller address, and a higher cap
# per address from everyone. One requester cannot lock a person out (one caller stops at 10, the address cap is 30); Google and GitHub
# are never limited.
LIMITS = {"pair": (3, 900), "ip": (10, 900), "email": (30, 3600)}   # the cap is three times one caller's limit: filling it takes several

PROVIDERS: dict[str, dict[str, Any]] = {
    "google": {"label": "Google", "authorize": "https://accounts.google.com/o/oauth2/v2/auth", "token": "https://oauth2.googleapis.com/token",
               "scope": "openid email profile", "issuers": ("https://accounts.google.com", "accounts.google.com")},
    "github": {"label": "GitHub", "authorize": "https://github.com/login/oauth/authorize", "token": "https://github.com/login/oauth/access_token",
               "emails": "https://api.github.com/user/emails", "scope": "user:email"},
}
METHOD_LABEL = {"google": "Google", "github": "GitHub", "email": "an email link", "tailscale": "Tailscale", "proxy": "your company sign-in"}

# Tests (and a local walk-through with a fake provider) put an httpx transport here; None is the real network.
transport: Any = None


class SignInError(Exception):
    """A sign-in that must stop, with a sentence a person can act on. Never carries a token, a code or a secret."""


def _on(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def secret(env: Mapping[str, str], name: str) -> str:
    """A setting from the environment, or from the file ``<name>_FILE`` names (so a secret need not sit in the environment)."""
    value = (env.get(name) or "").strip()
    if value:
        return value
    path = (env.get(name + "_FILE") or "").strip()
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            log.warning("sign-in: %s_FILE could not be read", name)
    return ""


def _public_ok(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.netloc:
        return True
    return parts.scheme == "http" and (parts.hostname or "") in ("localhost", "127.0.0.1", "::1")   # a test or a desk walk-through


def config(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """What is configured. ``methods`` lists what the sign-in page offers (google, github, email); ``on`` is any of them."""
    env = os.environ if env is None else env
    public = (env.get("TR_PUBLIC_URL") or env.get("TR_BOARD_PUBLIC_URL") or "").strip().rstrip("/")
    public = public if _public_ok(public) else ""
    out: dict[str, Any] = {"public": public, "require_verified": _on(env.get("TR_AUTH_REQUIRE_VERIFIED"))}
    for p in PROVIDERS:
        cid, sec = secret(env, f"TR_AUTH_{p.upper()}_CLIENT_ID"), secret(env, f"TR_AUTH_{p.upper()}_CLIENT_SECRET")
        out[p] = {"id": cid, "secret": sec} if public and cid and sec else None
    host, sender = secret(env, "TR_SMTP_HOST"), secret(env, "TR_SMTP_FROM")
    out["smtp"] = {"host": host, "port": int(secret(env, "TR_SMTP_PORT") or 587), "user": secret(env, "TR_SMTP_USER"),
                   "password": secret(env, "TR_SMTP_PASSWORD"), "from": sender} if public and host and sender else None
    out["methods"] = [m for m in ("google", "github") if out[m]] + (["email"] if out["smtp"] else [])
    out["on"] = bool(out["methods"])
    try:
        out["session_days"] = float(env.get("TR_SESSION_DAYS") or 14)
    except ValueError:
        out["session_days"] = 14.0
    return out


def safe_next(value: Any) -> str:
    """Where to go after signing in: a path on this board only. Anything that could leave it (``//x``, ``\\x``, a scheme) is /board."""
    v = value if isinstance(value, str) else ""
    if not v.isascii():          # it goes into a Location header: anything else could not be sent (and is never a board path)
        return "/board"
    if not v.startswith("/") or v.startswith("//") or "\\" in v or any(ord(c) < 32 or c == "\x7f" for c in v) or len(v) > 300:
        return "/board"
    parts = urlsplit(v)
    return "/board" if parts.scheme or parts.netloc or v.startswith("/auth/") else v


def _hash(value: str) -> str:
    return hashlib.sha256(("tr-signin:" + value).encode()).hexdigest()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


# ── storage (the board's SQLite file) ──────────────────────────────────────────────────────────────────────────────────
_READY: set[str] = set()      # boards whose sign-in tables exist (made once per process, only once sign-in is used)


def _db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=10, isolation_level=None)
    if db_path in _READY:
        return conn
    conn.execute("CREATE TABLE IF NOT EXISTS board_sessions (sid_hash TEXT PRIMARY KEY, login TEXT NOT NULL, email TEXT NOT NULL, via TEXT NOT NULL, "
                 "created_at REAL NOT NULL, expires_at REAL NOT NULL, last_seen REAL)")
    conn.execute("CREATE INDEX IF NOT EXISTS board_sessions_login ON board_sessions(login)")
    conn.execute("CREATE TABLE IF NOT EXISTS board_signin_pending (key_hash TEXT PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL, "
                 "created_at REAL NOT NULL, expires_at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS board_signin_tries (kind TEXT NOT NULL, key TEXT NOT NULL, at REAL NOT NULL)")
    conn.execute("CREATE TABLE IF NOT EXISTS board_people_moves (old_login TEXT PRIMARY KEY, new_login TEXT NOT NULL, at REAL NOT NULL, via TEXT)")
    # A link-only person who signed in with an email no admin set for them: the move waits for an admin (one claim per row).
    conn.execute("CREATE TABLE IF NOT EXISTS board_people_claims (login TEXT PRIMARY KEY, email TEXT NOT NULL, via TEXT NOT NULL, "
                 "link_hash TEXT NOT NULL, at REAL NOT NULL)")
    _READY.add(db_path)
    return conn


def _put(db_path: str, kind: str, data: dict[str, Any], seconds: float) -> str:
    """Keep something for one later step (a provider round trip, an email link) under a fresh random key; returns the key."""
    key = secrets.token_urlsafe(32)
    now = time.time()
    conn = _db(db_path)
    try:
        conn.execute("DELETE FROM board_signin_pending WHERE expires_at < ?", (now,))
        conn.execute("INSERT INTO board_signin_pending VALUES (?,?,?,?,?)", (_hash(key), kind, json.dumps(data), now, now + seconds))
    finally:
        conn.close()
    return key


def _take(db_path: str, kind: str, key: str, peek: bool = False) -> dict[str, Any] | None:
    """The data kept under ``key``, once: it is deleted as it is read (unless ``peek``). None when unknown, used or expired."""
    if not key or len(key) > 200:
        return None
    conn = _db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        r = conn.execute("SELECT data, expires_at FROM board_signin_pending WHERE key_hash = ? AND kind = ?", (_hash(key), kind)).fetchone()
        if r and not peek:
            conn.execute("DELETE FROM board_signin_pending WHERE key_hash = ?", (_hash(key),))
        conn.execute("COMMIT")
    finally:
        conn.close()
    if not r or r[1] < time.time():
        return None
    data = json.loads(r[0])
    return data if isinstance(data, dict) else None


def limit(db_path: str, keys: list[tuple[str, str]], now: float | None = None) -> int:
    """Count one try against every (kind, key) in ``keys``. Returns 0 when it is allowed (and counted), or the seconds until it would
    be: when the oldest of the counted tries leaves its window. A refused try is not counted, so waiting is always enough. Keys are
    kept hashed."""
    now = time.time() if now is None else now
    conn = _db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM board_signin_tries WHERE at < ?", (now - 86400,))
        wait = 0.0
        for kind, key in keys:
            n, window = LIMITS[kind]
            ats = [r[0] for r in conn.execute("SELECT at FROM board_signin_tries WHERE kind = ? AND key = ? AND at > ? ORDER BY at",
                                              (kind, _hash(key), now - window))]
            if len(ats) >= n:
                wait = max(wait, ats[len(ats) - n] + window - now)
        if not wait:
            conn.executemany("INSERT INTO board_signin_tries VALUES (?,?,?)", [(kind, _hash(key), now) for kind, key in keys])
        conn.execute("COMMIT")
    finally:
        conn.close()
    return int(-(-wait // 1)) if wait else 0


# ── sessions ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def start_session(db_path: str, login: str, email: str, via: str, days: float = 14.0) -> str:
    """A new session for a verified email; returns its id (for the cookie). Only its hash is kept."""
    sid = secrets.token_urlsafe(32)
    now = time.time()
    conn = _db(db_path)
    try:
        conn.execute("DELETE FROM board_sessions WHERE expires_at < ?", (now,))
        conn.execute("INSERT INTO board_sessions VALUES (?,?,?,?,?,?,?)", (_hash(sid), login, email, via, now, now + days * 86400, now))
    finally:
        conn.close()
    return sid


def session(db_path: str | None, sid: str | None) -> dict[str, Any] | None:
    """The live session behind a cookie: login, email, via, created_at, expires_at. None when unknown or expired."""
    if not (db_path and sid) or len(sid) > 200:
        return None
    conn = _db(db_path)
    try:
        r = conn.execute("SELECT login, email, via, created_at, expires_at, last_seen FROM board_sessions WHERE sid_hash = ?", (_hash(sid),)).fetchone()
        now = time.time()
        if not r:
            return None
        if r[4] < now:
            conn.execute("DELETE FROM board_sessions WHERE sid_hash = ?", (_hash(sid),))
            return None
        if (r[5] or 0) < now - SEEN_EVERY:
            try:
                conn.execute("UPDATE board_sessions SET last_seen = ? WHERE sid_hash = ?", (now, _hash(sid)))
            except sqlite3.Error:
                pass
    finally:
        conn.close()
    return {"login": r[0], "email": r[1], "via": r[2], "created_at": r[3], "expires_at": r[4]}


def end_session(db_path: str, sid: str | None) -> None:
    if sid:
        conn = _db(db_path)
        try:
            conn.execute("DELETE FROM board_sessions WHERE sid_hash = ?", (_hash(sid),))
        finally:
            conn.close()


def end_all(db_path: str, login: str) -> int:
    """Sign a person out everywhere: every session of this login ends. Returns how many."""
    conn = _db(db_path)
    try:
        return conn.execute("DELETE FROM board_sessions WHERE login = ?", (login,)).rowcount
    finally:
        conn.close()


def sessions_of(db_path: str, login: str) -> int:
    conn = _db(db_path)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM board_sessions WHERE login = ? AND expires_at > ?", (login, time.time())).fetchone()[0])
    finally:
        conn.close()


# ── who a verified email is ────────────────────────────────────────────────────────────────────────────────────────────
def known(db_path: str, email: str, env: Mapping[str, str] | None = None) -> bool:
    """Is this email someone on the board: a login on the People page, or an owner (TR_BOARD_OWNERS)?"""
    return bool(email) and (people.by_login(db_path, email) is not None or email in people.settings(env)["owners"])


class ClaimChanged(SignInError):
    """The waiting claim is not the one the admin saw (409)."""


def adopt(db_path: str, old_login: str, email: str, via: str, link_hash: str, claim_email: str | None = None) -> dict[str, Any]:
    """Move a link-only person to their verified email: the row's login becomes the email, their old link stops, and every place that
    keeps a login follows (boards they created, inbox time, sessions). Their name, role and boards stay, so history, which names people,
    still shows them. The move is recorded in ``board_people_moves`` (old to new), which ``people.by_login`` follows.

    Called only for an email an admin set on the row (``claim``) or approved (``approve_claim``). ``link_hash`` is the hash of the link
    that started it: inside the transaction the row must still have that link, so a link replaced or revoked meanwhile stops the move."""
    email = people.normal_email(email)
    if not email or not people.is_link_login(old_login):
        raise SignInError("Only someone known by a personal link can confirm an email.")
    pconn = people._db(db_path)            # the People table with its newest columns
    pconn.close()
    conn = _db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute("SELECT email, token_hash FROM board_people WHERE login = ?", (old_login,)).fetchone()
            if row is None:
                raise SignInError("This personal link's person is no longer on the board.")
            if not row[1] or not link_hash or not hmac.compare_digest(row[1].encode(), link_hash.encode()):
                raise SignInError("This personal link was replaced or removed, so nothing was changed. Ask the board's owner for a new one.")
            if claim_email is not None:
                waiting = conn.execute("SELECT email FROM board_people_claims WHERE login = ?", (old_login,)).fetchone()
                if not waiting or waiting[0] != claim_email:
                    raise ClaimChanged("This request is not the one you saw: reload the People page and check the email again.")
            if row[0] and row[0] != email:
                raise SignInError(f"This link is for {row[0]}. Sign in with that address, or ask the board's owner to change it.")
            if conn.execute("SELECT 1 FROM board_people WHERE login = ?", (email,)).fetchone():
                raise SignInError(f"{email} is already on this board as someone else. Ask the board's owner to sort it out.")
            now = time.time()
            conn.execute("UPDATE board_people SET login = ?, email = ?, token_hash = NULL, token_expires = NULL, verified_via = ?, verified_at = ? "
                         "WHERE login = ?", (email, email, via, now, old_login))
            for key, value in conn.execute("SELECT key, value FROM board_settings WHERE key LIKE 'board:%'").fetchall() if _has(conn, "board_settings") else []:
                entry = json.loads(value)
                if isinstance(entry, dict) and entry.get("created_by") == old_login:
                    entry["created_by"] = email
                    conn.execute("UPDATE board_settings SET value = ? WHERE key = ?", (json.dumps(entry), key))
            if _has(conn, "board_presence"):
                conn.execute("UPDATE OR IGNORE board_presence SET person = ? WHERE person = ?", (email, old_login))
                conn.execute("DELETE FROM board_presence WHERE person = ?", (old_login,))
            conn.execute("UPDATE board_sessions SET login = ? WHERE login = ?", (email, old_login))
            conn.execute("INSERT OR REPLACE INTO board_people_moves VALUES (?,?,?,?)", (old_login, email, now, via))
            conn.execute("DELETE FROM board_people_claims WHERE login = ?", (old_login,))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    return people.by_login(db_path, email) or {}


def _has(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None


def note_verified(db_path: str, login: str, via: str) -> None:
    """Record that this People row's email was just verified (shown as "verified email" on the People page)."""
    conn = people._db(db_path)
    try:
        conn.execute("UPDATE board_people SET verified_via = ?, verified_at = ? WHERE login = ?", (via, time.time(), login))
        conn.commit()
    finally:
        conn.close()


def choose(db_path: str, verified: list[str], primary: str | None, env: Mapping[str, str] | None = None) -> list[str]:
    """Which of a provider's verified emails is this person. One email: decided. Several: the person picks among them (GitHub):
    the primary when it is on the board, else the one verified email on the board, else the choice among those on the board, else the
    primary (who is then nobody)."""
    verified, primary = _clean_list(verified, primary)
    on_board = [e for e in verified if known(db_path, e, env)]
    if primary in on_board:
        return [primary]
    if on_board:
        return on_board
    return [primary if primary in verified else verified[0]]


def _clean_list(verified: list[str], primary: str | None) -> tuple[list[str], str | None]:
    out = list(dict.fromkeys(e for e in (people.normal_email(v) for v in verified) if e))
    if not out:
        raise SignInError("Your account has no verified email address. Verify one with the provider, then try again.")
    return out, people.normal_email(primary or "") or None


# ── link-only people confirming an email ───────────────────────────────────────────────────────────────────────────────
def link_hash(token: str) -> str:
    """The hash a People row keeps for its personal link (``token_hash``)."""
    return people._hash(token)


def claim_csrf(token: str) -> str:
    """The value the confirmation page's forms carry: derived from the link itself, so another site cannot know it."""
    return hmac.new(token.encode(), b"tr-signin-claim", hashlib.sha256).hexdigest()[:32]


def claim_from_link(db_path: str, token: str | None, csrf: str | None) -> dict[str, str] | None:
    """A claim may start only from the confirmation page: the browser holds a live link of a link-only person, and the form carries
    that link's CSRF value. Returns {login, link_hash}, or None."""
    if not token or not csrf or not csrf.isascii() or not token.isascii():
        return None
    person = people.by_token(db_path, token)
    if not person or not people.is_link_login(person["login"]) or not hmac.compare_digest(claim_csrf(token).encode(), csrf.encode()):
        return None
    return {"login": person["login"], "link_hash": link_hash(token)}


def _link_row(db_path: str, c: Mapping[str, Any] | None) -> dict[str, Any]:
    """The link-only row a claim is about, if it still has the link the claim started with."""
    login, lh = (c or {}).get("login") or "", (c or {}).get("link_hash") or ""
    conn = people._db(db_path)
    try:
        r = conn.execute("SELECT login, name, role, email, token_hash FROM board_people WHERE login = ?", (login,)).fetchone()
    finally:
        conn.close()
    if not r or not people.is_link_login(r[0]) or not r[4] or not lh or not hmac.compare_digest(r[4].encode(), lh.encode()):
        raise SignInError("This personal link was replaced or removed, so nothing was changed. Ask the board's owner for a new one.")
    return {"login": r[0], "name": r[1], "role": r[2], "email": r[3]}


def claim(db_path: str, c: Mapping[str, Any], verified: list[str], primary: str | None, via: str,
          env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """A link-only person signed in from their confirmation page. Outcomes:

    * ``moved``: an admin set an email on the row and it is among the verified ones: the row moves to it (``adopt``);
    * ``known``: one of the verified emails is already someone on the board: they are simply that person, nothing moves;
    * ``pending``: no email was set: a claim waits for an admin on the People page. Nothing changes and no access is given.

    A set email that is not among the verified ones is refused."""
    row = _link_row(db_path, c)
    verified, primary = _clean_list(verified, primary)
    if row["email"]:
        if row["email"] not in verified:
            raise SignInError(f"This link is for {row['email']}, and that address is not verified on this account. Sign in with the "
                              "account that has it, or ask the board's owner to change it.")
        adopt(db_path, row["login"], row["email"], via, c["link_hash"])
        return {"outcome": "moved", "email": row["email"], "name": row["name"]}
    on_board = [e for e in verified if known(db_path, e, env)]
    if on_board:
        return {"outcome": "known", "email": primary if primary in on_board else on_board[0], "name": row["name"]}
    email = primary if primary in verified else verified[0]
    conn = _db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        waiting = conn.execute("SELECT email FROM board_people_claims WHERE login = ?", (row["login"],)).fetchone()
        if waiting and waiting[0] != email:
            # Never replace a waiting claim: the admin may be reading it now, and approving must move the row to what they read.
            conn.execute("ROLLBACK")
            raise SignInError("A request to change this person's email is already waiting for the board's owner. Ask them to approve or "
                              "reject it first.")
        conn.execute("INSERT OR REPLACE INTO board_people_claims VALUES (?,?,?,?,?)", (row["login"], email, via, c["link_hash"], time.time()))
        conn.execute("COMMIT")
    finally:
        conn.close()
    log.info("sign-in: a link-only person asked to move to a verified email via %s (waits for an admin)", via)
    return {"outcome": "pending", "email": email, "name": row["name"]}


def claims(db_path: str) -> dict[str, dict[str, Any]]:
    """Claims waiting for an admin, by login: {email, via, at}. Reads only; nothing is created on a board that never had one."""
    try:
        conn = sqlite3.connect(db_path, timeout=10)
        try:
            rows = conn.execute("SELECT login, email, via, at FROM board_people_claims").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    return {r[0]: {"email": r[1], "via": r[2], "at": r[3]} for r in rows}


def decide_claim(db_path: str, login: str, approve: bool, email: str | None = None) -> dict[str, Any] | None:
    """An admin approves (the row moves, if it still has the link the claim was made with) or rejects a claim. Returns the person
    after an approval, None after a rejection; KeyError when there is no claim. Approving names the email the admin saw: it must be
    the waiting claim's, or ``ClaimChanged`` is raised and nothing moves."""
    conn = _db(db_path)
    try:
        r = conn.execute("SELECT email, via, link_hash FROM board_people_claims WHERE login = ?", (login,)).fetchone()
        if not r:
            raise KeyError(login)
        if approve and (not email or people.normal_email(email) != r[0]):
            raise ClaimChanged("This request is not the one you saw: reload the People page and check the email again.")
        if not approve:
            conn.execute("DELETE FROM board_people_claims WHERE login = ?", (login,))
            return None
    finally:
        conn.close()
    try:
        return adopt(db_path, login, r[0], r[1], r[2], claim_email=r[0])
    except ClaimChanged:
        raise
    except SignInError:
        conn = _db(db_path)
        try:
            conn.execute("DELETE FROM board_people_claims WHERE login = ?", (login,))   # stale (a new link, a taken email): drop it
        finally:
            conn.close()
        raise


def finish(db_path: str, email: str, via: str, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The last step of every sign-in: a verified email on the board (or an owner's) becomes a session. Returns {sid, login, email,
    person}; ``sid`` is None for an email the board does not know: no session is stored for a stranger."""
    cfg = config(env)
    email = people.normal_email(email)
    if not email:
        raise SignInError("The provider did not give a usable email address.")
    person = people.by_login(db_path, email)
    if not (person or email in people.settings(env)["owners"]):
        log.info("sign-in: a verified email via %s that the board does not know (no session)", via)
        return {"sid": None, "login": email, "email": email, "person": None}
    if person:
        note_verified(db_path, email, via)
    sid = start_session(db_path, email, email, via, cfg["session_days"])
    log.info("sign-in: a session started via %s", via)
    return {"sid": sid, "login": email, "email": email, "person": person}


# ── the providers ──────────────────────────────────────────────────────────────────────────────────────────────────────
def _client():
    import httpx
    return httpx.Client(timeout=10, transport=transport, follow_redirects=False)


def redirect_uri(cfg: Mapping[str, Any], provider: str) -> str:
    return f"{cfg['public']}/auth/{provider}/callback"


def begin(db_path: str, provider: str, next_path: str, claim_of: Mapping[str, str] | None = None,
          env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Start a provider round trip. Returns (the provider's URL to send the browser to, the state for the cookie). ``claim_of``
    ({login, link_hash}, from ``claim_from_link``) makes it a link-only person's confirmation; a plain sign-in never moves a row."""
    cfg = config(env)
    app = cfg.get(provider)
    if provider not in PROVIDERS or not app:
        raise SignInError("That way of signing in is not set up on this board.")
    verifier, nonce = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
    state = _put(db_path, "oauth", {"provider": provider, "verifier": verifier, "nonce": nonce, "next": safe_next(next_path),
                                    "claim": dict(claim_of) if claim_of else None}, STATE_SECONDS)
    q = {"client_id": app["id"], "redirect_uri": redirect_uri(cfg, provider), "response_type": "code", "scope": PROVIDERS[provider]["scope"],
         "state": state, "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256"}
    if provider == "google":
        q.update(nonce=nonce, prompt="select_account")
    else:
        q.update(allow_signup="false")
    return f"{PROVIDERS[provider]['authorize']}?{urlencode(q)}", state


def complete(db_path: str, provider: str, state: str, cookie_state: str | None, code: str, iss: str | None = None,
             env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The provider sent the browser back. Check the state against the cookie and the stored round trip (used up here, so a replayed
    callback fails), exchange the code, and return {emails (verified), primary, next, claim, via}."""
    cfg = config(env)
    app = cfg.get(provider)
    if provider not in PROVIDERS or not app:
        raise SignInError("That way of signing in is not set up on this board.")
    if not state or not cookie_state or not state.isascii() or not cookie_state.isascii() or \
            not hmac.compare_digest(state.encode(), cookie_state.encode()):
        raise SignInError("This sign-in did not start in this browser, or took too long. Start again.")
    kept = _take(db_path, "oauth", state)
    if not kept or kept.get("provider") != provider:
        raise SignInError("This sign-in has expired or was already used. Start again.")
    if not code or len(code) > 2048:
        raise SignInError("The provider sent no sign-in code. Start again.")
    if provider == "google" and iss and iss not in PROVIDERS["google"]["issuers"]:
        raise SignInError("The answer did not come from Google. Start again.")
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(cfg, provider), "client_id": app["id"],
            "client_secret": app["secret"], "code_verifier": kept["verifier"]}
    with _client() as http:
        try:
            r = http.post(PROVIDERS[provider]["token"], data=form, headers={"Accept": "application/json"})
            tokens = r.json() if r.status_code == 200 else {}
        except Exception:                                       # a network failure or a page that is not JSON: never echo it
            tokens = {}
        if not isinstance(tokens, dict) or tokens.get("error") or not tokens.get("access_token"):
            raise SignInError(f"{PROVIDERS[provider]['label']} did not accept this sign-in (the code may have been used already). Start again.")
        primary: str | None
        if provider == "google":
            emails, primary = _google_email(tokens, app["id"], kept["nonce"])
        else:
            emails, primary = _github_emails(http, tokens["access_token"])
    return {"emails": emails, "primary": primary, "next": kept.get("next") or "/board", "claim": kept.get("claim"), "via": provider}


def _claims(id_token: str) -> dict[str, Any]:
    try:
        payload = id_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except Exception:
        raise SignInError("Google's answer could not be read. Start again.") from None
    if not isinstance(claims, dict):
        raise SignInError("Google's answer could not be read. Start again.")
    return claims


def _google_email(tokens: Mapping[str, Any], client_id: str, nonce: str) -> tuple[list[str], str]:
    c = _claims(str(tokens.get("id_token") or ""))
    aud = c.get("aud")
    if c.get("iss") not in PROVIDERS["google"]["issuers"] or (client_id not in aud if isinstance(aud, list) else aud != client_id):
        raise SignInError("Google's answer was not for this board. Start again.")
    if c.get("azp") and c.get("azp") != client_id:
        raise SignInError("Google's answer was not for this board. Start again.")
    if not isinstance(c.get("exp"), (int, float)) or c["exp"] < time.time() - 60:
        raise SignInError("Google's answer has expired. Start again.")
    if not secrets.compare_digest(str(c.get("nonce") or "").encode(), nonce.encode()):
        raise SignInError("Google's answer did not match this sign-in. Start again.")
    if c.get("email_verified") not in (True, "true"):
        raise SignInError("Google has not verified this account's email address, so it cannot be used to sign in.")
    email = people.normal_email(c.get("email"))
    if not email:
        raise SignInError("Google did not give an email address.")
    return [email], email


def _github_emails(http, access_token: str) -> tuple[list[str], str | None]:
    try:
        r = http.get(PROVIDERS["github"]["emails"], headers={"Authorization": f"Bearer {access_token}", "Accept": "application/vnd.github+json",
                                                            "X-GitHub-Api-Version": "2022-11-28"})
        rows = r.json() if r.status_code == 200 else None
    except Exception:
        rows = None
    if not isinstance(rows, list):
        raise SignInError("GitHub did not share this account's email addresses. Start again and allow it.")
    verified = [row["email"] for row in rows if isinstance(row, dict) and row.get("verified") is True and isinstance(row.get("email"), str)]
    primary = next((row["email"] for row in rows if isinstance(row, dict) and row.get("primary") and row.get("verified") is True), None)
    if not verified:
        raise SignInError("This GitHub account has no verified email address. Verify one on GitHub, then try again.")
    return verified, primary


def keep_choice(db_path: str, emails: list[str], via: str, next_path: str) -> str:
    """Several verified emails could be this person: keep them for the page where they pick one. Returns the key for that page."""
    return _put(db_path, "pick", {"emails": emails, "via": via, "next": next_path}, STATE_SECONDS)


def take_choice(db_path: str, key: str) -> dict[str, Any] | None:
    return _take(db_path, "pick", key)


# ── the email link ─────────────────────────────────────────────────────────────────────────────────────────────────────
def send_mail(smtp: Mapping[str, Any], to: str, subject: str, body: str) -> None:
    """Send one plain-text message. STARTTLS is required (port 465: TLS from the start), except to a relay on this machine."""
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = smtp["from"], to, subject
    msg.set_content(body)
    local = smtp["host"] in ("localhost", "127.0.0.1", "::1")
    context = ssl.create_default_context()
    if smtp["port"] == 465:
        server: smtplib.SMTP = smtplib.SMTP_SSL(smtp["host"], 465, timeout=20, context=context)
    else:
        server = smtplib.SMTP(smtp["host"], smtp["port"], timeout=20)
    with server:
        if smtp["port"] != 465:
            server.ehlo()
            if server.has_extn("starttls"):
                server.starttls(context=context)
                server.ehlo()
            elif not local:
                raise SignInError("The mail server does not offer STARTTLS; the sign-in email was not sent.")
        if smtp.get("user"):
            server.login(smtp["user"], smtp.get("password") or "")
        server.send_message(msg)


mailer: Callable[[Mapping[str, Any], str, str, str], None] = send_mail   # tests replace it


def background(fn: Callable[[], None]) -> None:
    """Run ``fn`` after the answer is sent, so the answer takes the same time whether or not an email goes out."""
    threading.Thread(target=fn, daemon=True).start()


def email_link_text(cfg: Mapping[str, Any], link: str, minutes: int, name: str | None = None) -> str:
    return (f"Hi{' ' + name if name else ''},\n\nOpen this link to sign in to the Total Recall board at {cfg['public']}:\n\n{link}\n\n"
            f"It works once, for {minutes} minutes. If you did not ask for it, ignore this message: nothing happens without the link.\n")


def send_link(db_path: str, email: str, next_path: str = "/board", claim_of: Mapping[str, str] | None = None,
              env: Mapping[str, str] | None = None, browser: str | None = None) -> bool:
    """Email a one-time sign-in link to ``email`` if it is on the board, or if it is the email an admin set for the link-only person
    confirming (``claim_of``). Never to any other address. Returns whether one was sent. Called after the answer is sent
    (``background``), so the caller learns nothing from the timing. ``browser`` is the nonce in the asking browser's cookie: the link
    works only in that browser (``browser_matches``), so a link someone else asked for cannot sign this browser in."""
    cfg = config(env)
    email = people.normal_email(email)
    if not (cfg["smtp"] and email):
        return False
    confirming = None
    if claim_of:
        try:
            confirming = dict(claim_of) if _link_row(db_path, claim_of)["email"] == email else None
        except SignInError:
            confirming = None
    if not (confirming or known(db_path, email, env)):
        return False
    token = _put(db_path, "email", {"email": email, "next": safe_next(next_path), "claim": confirming,
                                    "browser": _hash(browser) if browser else None}, EMAIL_LINK_SECONDS)
    link = f"{cfg['public']}/auth/email/verify?t={token}"
    try:
        mailer(cfg["smtp"], email, "Your sign-in link for Total Recall", email_link_text(cfg, link, EMAIL_LINK_SECONDS // 60))
    except Exception as exc:
        log.warning("sign-in: the email could not be sent (%s)", type(exc).__name__)
        return False
    return True


def send_invite(db_path: str, email: str, name: str, inviter: str, env: Mapping[str, str] | None = None) -> bool:
    """An invitation by email: the board's address, how to sign in, and a one-time sign-in link that works for a day."""
    cfg = config(env)
    if not cfg["smtp"]:
        return False
    token = _put(db_path, "email", {"email": email, "next": "/board", "claim": None}, INVITE_SECONDS)
    body = (f"Hi {name or 'there'},\n\n{inviter or 'Someone'} invited you to their Total Recall board, the backlog their coding agents and "
            f"people work from.\n\nOpen this link to sign in (it works once, for 24 hours):\n\n{cfg['public']}/auth/email/verify?t={token}\n\n"
            f"Later, open {cfg['public']} and sign in as {email} with {invite_methods(cfg)}.\n")
    try:
        mailer(cfg["smtp"], email, "You are invited to a Total Recall board", body)
    except Exception as exc:
        log.warning("sign-in: the invitation could not be sent (%s)", type(exc).__name__)
        return False
    return True


def invite_methods(cfg: Mapping[str, Any]) -> str:
    words = [{"google": "Google", "github": "GitHub", "email": "an email link"}[m] for m in cfg["methods"]]
    return ", ".join(words[:-1]) + (" or " if len(words) > 1 else "") + words[-1] if words else "your verified email"


def invite_text(cfg: Mapping[str, Any], name: str, email: str) -> str:
    """What an admin sends someone invited by email when the board sends no mail itself."""
    return (f"Hi {name or 'there'}, you are invited to our Total Recall board. Open {cfg['public'] or 'the board'} and sign in as {email} "
            f"with {invite_methods(cfg)}.")


def browser_matches(kept: Mapping[str, Any], nonce: str | None) -> bool:
    """Is this the browser that asked for the link? An invitation, which no browser asked for, has no nonce and opens anywhere."""
    want = kept.get("browser")
    if not want:
        return True
    return bool(nonce) and (nonce or "").isascii() and hmac.compare_digest(_hash(nonce or "").encode(), str(want).encode())


def peek_email_link(db_path: str, token: str) -> dict[str, Any] | None:
    """What an emailed link is for, without using it up (a mail scanner that fetches it changes nothing)."""
    return _take(db_path, "email", token, peek=True)


def use_email_link(db_path: str, token: str) -> dict[str, Any] | None:
    """Use an emailed link up: {email, next, claim}, or None when unknown, used or expired."""
    return _take(db_path, "email", token)
