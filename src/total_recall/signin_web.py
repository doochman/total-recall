"""The sign-in pages and routes of the board (verified email; the logic is in ``signin.py``). The board's middleware, BoardAccess in
``tools/memory_explorer.py``, sends every ``/signin`` and ``/auth/...`` request here before it works out who is calling.

Routes (all off until a method is configured; then):

* ``GET  /signin?next=``                        the sign-in page: only the methods that are set up
* ``GET  /auth/{google,github}/start?next=``    to the provider, with state (cookie + server), PKCE and, for Google, a nonce
* ``GET  /auth/{google,github}/callback``       back from the provider: state checked and used up, code exchanged, session made
* ``POST /auth/pick``                           GitHub gave several verified emails on the board: the one the person picked
* ``POST /auth/email``  {email, next}           the same answer whatever the email; a one-time link if it is on the board
* ``GET  /auth/email/verify?t=``                a page with a button (a mail scanner fetching the link uses nothing)
* ``POST /auth/email/verify``  {t}              uses the link up and signs in
* ``POST /auth/signout``                        this browser; ``POST /auth/signout/everywhere``: every session of this person

Every POST passes the board's same-origin check first (BoardAccess).
"""
from __future__ import annotations

import html
import secrets
from typing import Any, Mapping
from urllib.parse import parse_qs, quote, urlsplit

from starlette.responses import HTMLResponse, Response

from total_recall import people, signin

SID, STATE, ELINK = "tr_sid", "tr_oauth", "tr_elink"


def _https_board() -> bool:
    return str(signin.config()["public"]).startswith("https://")


def cookie_name(base: str) -> str:
    """On an https board every sign-in cookie is ``__Host-`` prefixed: Secure, Path=/, no Domain, so no sibling host can set it."""
    return f"__Host-{base}" if _https_board() else base


def sid_name() -> str:
    """The session cookie's name."""
    return cookie_name(SID)


def set_cookie(base: str, value: str, max_age: int, path: str, scope, headers: Mapping[str, str]) -> str:
    if _https_board():
        return f"__Host-{base}={value}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}; Secure"
    return f"{base}={value}; Path={path}; HttpOnly; SameSite=Lax; Max-Age={max_age}{_secure(scope, headers)}"


def _esc(v: Any) -> str:
    return html.escape(str(v or ""), quote=True)


_CSS = """
:root{color-scheme:light dark;--bg:#F5F2EC;--card:#fff;--ink:#1B1A22;--mute:#55525F;--line:#DDD8CE;--acc:#5B45E0;--bad:#B3261E}
@media (prefers-color-scheme:dark){:root{--bg:#15141A;--card:#1F1E26;--ink:#F1EFF6;--mute:#B4B0C0;--line:#34323D;--acc:#9D8CFF;--bad:#FF8A80}}
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--ink);
font:17px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;padding:1rem}
main{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:2rem 1.6rem;width:min(27rem,100%)}
h1{font-size:1.45rem;margin:0 0 .35rem}p{margin:.3rem 0 1rem;color:var(--mute)}p b{color:var(--ink)}
.brand{font-weight:750;letter-spacing:.01em;color:var(--acc);margin-bottom:1rem;font-size:.95rem}
.btn{display:flex;align-items:center;justify-content:center;gap:.6rem;width:100%;min-height:48px;padding:.65rem 1rem;margin:.55rem 0;
font:inherit;font-weight:650;color:var(--ink);background:var(--card);border:1px solid var(--line);border-radius:12px;text-decoration:none;cursor:pointer}
.btn:hover{border-color:var(--acc)}.btn:focus-visible,input:focus-visible{outline:3px solid var(--acc);outline-offset:2px}
.btn--primary{background:var(--acc);border-color:var(--acc);color:#fff}
.or{display:flex;align-items:center;gap:.6rem;color:var(--mute);font-size:.9rem;margin:1rem 0 .4rem}.or:before,.or:after{content:"";flex:1;border-top:1px solid var(--line)}
label{display:block;font-weight:650;margin:.4rem 0 .25rem}input[type=email]{width:100%;min-height:48px;padding:.6rem .8rem;font:inherit;color:var(--ink);
background:var(--bg);border:1px solid var(--line);border-radius:12px}
.small{font-size:.88rem}.bad{color:var(--bad);font-weight:650}.foot{margin-top:1.2rem;font-size:.9rem}.foot a{color:var(--acc)}
svg{width:20px;height:20px;flex:none}
"""
_ICON = {
    "google": '<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 '
              '12-12c3 0 5.8 1.1 7.9 3l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z"/><path fill="#FF3D00" '
              'd="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3 0 5.8 1.1 7.9 3l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z"/><path fill="#4CAF50" '
              'd="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z"/><path fill="#1976D2" '
              'd="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z"/></svg>',
    "github": '<svg viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M8 0C3.6 0 0 3.6 0 8c0 3.5 2.3 6.5 5.5 7.6.4.1.5-.2.5-.4v-1.4c-2.2.5-2.7-1-2.7-1-.4-.9-.9-1.2-.9-1.2'
              '-.7-.5.1-.5.1-.5.8.1 1.2.8 1.2.8.7 1.2 1.9.9 2.3.7.1-.5.3-.9.5-1.1-1.8-.2-3.6-.9-3.6-4 0-.9.3-1.6.8-2.1-.1-.2-.4-1 .1-2.1 0 0 .7-.2 2.2.8.6-.2 1.3-.3 2-.3s1.4.1 2 .3'
              'c1.5-1 2.2-.8 2.2-.8.4 1.1.2 1.9.1 2.1.5.6.8 1.3.8 2.1 0 3.1-1.9 3.7-3.6 3.9.3.3.5.8.5 1.5v2.2c0 .2.1.5.6.4C13.7 14.5 16 11.5 16 8c0-4.4-3.6-8-8-8z"/></svg>',
}


def page(title: str, body: str, status: int = 200, headers: Mapping[str, str] | None = None, cookies: list[str] | None = None) -> Response:
    doc = (f"<!DOCTYPE html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
           f"<meta name=referrer content=same-origin><title>{_esc(title)} · Total Recall</title><style>{_CSS}</style></head>"
           f"<body><main><div class=brand>Total Recall</div>{body}</main></body></html>")
    resp = HTMLResponse(doc, status_code=status, headers={"Cache-Control": "no-store", **(headers or {})})
    for c in cookies or []:
        resp.headers.append("set-cookie", c)
    return resp


def _redirect(to: str, cookies: list[str] | None = None) -> Response:
    resp = Response("", status_code=303, headers={"Location": to, "Cache-Control": "no-store"})
    for c in cookies or []:
        resp.headers.append("set-cookie", c)
    return resp


def _secure(scope, headers: Mapping[str, str]) -> str:
    """Secure on https: as the proxy says (X-Forwarded-Proto), or when the request reached the board at its https public address."""
    public = urlsplit(signin.config()["public"] or "")
    at_public = public.scheme == "https" and headers.get("host", "").lower() == public.netloc.lower()
    return "; Secure" if headers.get("x-forwarded-proto") == "https" or scope.get("scheme") == "https" or at_public else ""


def _clear(base: str, path: str = "/") -> str:
    """Forget a cookie. ``tr_person`` (the personal link's, from before sign-in) is never prefixed."""
    if base != "tr_person" and _https_board():
        return f"__Host-{base}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0; Secure"
    return f"{base}=; Path={path}; HttpOnly; SameSite=Lax; Max-Age=0"


def methods_html(cfg: Mapping[str, Any], next_path: str, email: str = "") -> str:
    """The buttons and the email form, only for what is set up."""
    nq = quote(signin.safe_next(next_path), safe="/")
    parts = [f'<a class="btn" href="/auth/{m}/start?next={nq}">{_ICON[m]}<span>Continue with {signin.PROVIDERS[m]["label"]}</span></a>'
             for m in ("google", "github") if cfg.get(m)]
    if cfg.get("smtp"):
        if parts:
            parts.append('<div class="or">or</div>')
        parts.append(f'<form method="post" action="/auth/email"><input type="hidden" name="next" value="{_esc(signin.safe_next(next_path))}">'
                     f'<label for="em">Your email</label><input type="email" id="em" name="email" required autocomplete="email" '
                     f'inputmode="email" placeholder="you@example.com" value="{_esc(email)}"><button class="btn btn--primary">Email me a sign-in link</button></form>')
    return "".join(parts)


def signin_page(cfg: Mapping[str, Any], next_path: str = "/board", note: str = "", status: int = 200) -> Response:
    if not cfg["on"]:
        return page("Sign in", "<h1>Sign in</h1><p>This board does not offer sign-in with an email. Ask the person who runs it for access.</p>", 404)
    return page("Sign in", f"<h1>Sign in</h1><p>Use the email address this board knows you by.</p>{note}{methods_html(cfg, next_path)}"
                "<p class='small foot'>Nothing is posted anywhere; the board only learns your verified email address.</p>", status)


def no_access_page(email: str, cookies: list[str] | None = None) -> Response:
    """A verified email the board does not know. It names no one on the board (a stranger learns nothing), and leaves no session."""
    return page("No access yet", f"<h1>You don't have access yet</h1><p>Signed in as <b>{_esc(email)}</b>.</p>"
                "<p>This board does not know that address yet. Ask the board's owner to add it on the People page, then sign in again.</p>"
                "<form method=post action=/auth/signout><button class=btn>Sign in with another account</button></form>", 403, cookies=cookies)


def confirm_page(cfg: Mapping[str, Any], person: Mapping[str, Any], token: str, require: bool) -> Response:
    """A link-only person opened their old link: ask them to confirm their email once, gently. Every button is a POST carrying a
    value derived from the link (``signin.claim_from_link``), so another site cannot start a confirmation in their name. With an
    email an admin set, signing in with it moves them at once; without one, an admin approves the move first."""
    want, csrf = person.get("email"), signin.claim_csrf(token)
    hidden = f'<input type="hidden" name="csrf" value="{_esc(csrf)}">'
    buttons = "".join(f'<button class="btn" name="provider" value="{m}">{_ICON[m]}<span>Continue with {signin.PROVIDERS[m]["label"]}</span></button>'
                      for m in ("google", "github") if cfg.get(m))
    parts = [f'<form method="post" action="/auth/claim">{hidden}{buttons}</form>'] if buttons else []
    if cfg.get("smtp") and want:     # the email link only to the address an admin set: never to one the link holder types
        if parts:
            parts.append('<div class="or">or</div>')
        parts.append(f'<form method="post" action="/auth/email"><input type="hidden" name="claim" value="{_esc(csrf)}">'
                     f'<input type="hidden" name="email" value="{_esc(want)}"><button class="btn btn--primary">Email a sign-in link to {_esc(want)}</button></form>')
    if want:
        what = f"sign in as <b>{_esc(want)}</b>. Your role, your boards and your history stay as they are, and your old link stops working."
    else:
        what = ("sign in with the email address you use. The board's owner then approves the change; until then nothing changes, and your "
                "role, boards and history stay as they are.")
    later = "" if require else "<p class='foot'><a href='/board'>Not now, open the board</a> (your link keeps working for the moment)</p>"
    if not parts:
        parts = ["<p>Ask the board's owner to set the email you use on the People page, then open your link again.</p>"]
    return page("Confirm it's you", f"<h1>Confirm it's you, {_esc(person.get('name'))}</h1><p>This board now signs people in with a verified "
                f"email instead of a personal link. Confirm once: {what}</p>{''.join(parts)}{later}")


def pending_page(email: str, require: bool) -> Response:
    later = "" if require else " Until then, your personal link keeps working."
    return page("Waiting for approval", f"<h1>Almost there</h1><p>You confirmed <b>{_esc(email)}</b>. The board's owner approves the change on "
                f"the People page; after that, sign in with that address.{later}</p><p><a class=btn href='/board'>Open the board</a></p>")


def other_browser_page(cfg: Mapping[str, Any], email: str) -> Response:
    """The link was asked for in another browser: say so, and offer a fresh one here. (Someone else's link never signs you in.)"""
    return page("Open it where you asked", "<h1>Open this link in the browser you asked from</h1><p>For your safety, a sign-in link "
                "works only in the browser that asked for it. Open it there, or ask for a new link here.</p>" + methods_html(cfg, "/board", email),
                403)


def error_page(msg: str, status: int = 400) -> Response:
    return page("Sign-in stopped", f"<h1>Sign-in stopped</h1><p class=bad>{_esc(msg)}</p><p><a class='btn btn--primary' href='/signin'>Start again</a></p>", status)


async def _form(receive) -> dict[str, str]:
    body, more = b"", True
    while more:
        msg = await receive()
        body += msg.get("body", b"")
        more = msg.get("more_body", False)
        if len(body) > 8192:
            break
    return {k: v[0] for k, v in parse_qs(body[:8192].decode("utf-8", "replace")).items()}


def session_cookie_value(headers: Mapping[str, str]) -> str | None:
    """The session id this browser sent."""
    return _cookie(headers, cookie_name(SID))


def _query(scope) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(scope.get("query_string", b"").decode("latin-1")).items()}


def _cookie(headers: Mapping[str, str], name: str) -> str | None:
    for part in headers.get("cookie", "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == name and v:
            return v
    return None


def caller(scope, headers: Mapping[str, str]) -> str:
    """The caller's address for rate limits. Behind a trusted proxy (TR_TRUSTED_PROXIES: tailscale serve, oauth2-proxy) every request
    comes from the proxy, so the address it forwards (the last X-Forwarded-For hop, the one it added) is used instead."""
    client = (scope.get("client") or ("",))[0] or "?"
    forwarded = [h.strip() for h in headers.get("x-forwarded-for", "").split(",") if h.strip()]
    if forwarded and people._from_proxy(client, people.settings()["proxies"]):
        return forwarded[-1][:64]
    return client


def _signed_in(db_path: str, scope, headers: Mapping[str, str], cfg: Mapping[str, Any], result: Mapping[str, Any]) -> Response:
    """A sign-in finished. The browser's previous session (another account, perhaps) ends either way. A known person gets a session
    cookie (and an old link's cookie is forgotten if they moved); an unknown email gets the no-access page and no session at all."""
    signin.end_session(db_path, session_cookie_value(headers))
    if not result.get("sid"):
        return no_access_page(result["email"], [_clear(SID)])
    cookies = [set_cookie(SID, result["sid"], int(cfg["session_days"] * 86400), "/", scope, headers)]
    if result.get("moved"):
        cookies.append(_clear("tr_person"))
    return _redirect(signin.safe_next(result.get("next") or "/board"), cookies)


async def handle(scope, receive, send, db_path: str, headers: Mapping[str, str], link_token: str | None) -> None:
    """Answer one /signin or /auth/... request. ``link_token`` is a personal link's cookie in this browser: with the CSRF value of the
    confirmation page's forms, the proof that a link-only person is confirming their email."""
    resp = await _route(scope, receive, db_path, headers, link_token)
    await resp(scope, receive, send)


def _claimed(db_path: str, scope, headers: Mapping[str, str], cfg: Mapping[str, Any], c: Mapping[str, Any], emails: list[str],
             primary: str | None, via: str, next_path: str) -> Response:
    """A link-only person signed in from their confirmation page: moved (signed in), known (signed in as that person), or pending."""
    out = signin.claim(db_path, c, emails, primary, via)
    if out["outcome"] == "pending":
        return pending_page(out["email"], cfg["require_verified"])
    result = signin.finish(db_path, out["email"], via)
    return _signed_in(db_path, scope, headers, cfg, {**result, "next": next_path, "moved": out["outcome"] == "moved"})


async def _route(scope, receive, db_path: str, headers: Mapping[str, str], link_token: str | None) -> Response:
    cfg = signin.config()
    path, method, q = scope["path"], scope["method"], _query(scope)
    sid = session_cookie_value(headers)

    if path in ("/auth/signout", "/auth/signout/everywhere") and method == "POST":
        if cfg["on"]:                  # off: no sessions exist, and nothing is written (no tables are made)
            s = signin.session(db_path, sid)
            if s and path.endswith("/everywhere"):
                signin.end_all(db_path, s["login"])
            signin.end_session(db_path, sid)
        return _redirect("/signin" if cfg["on"] else "/board", [_clear(SID), _clear("tr_person")])
    if not cfg["on"]:
        return page("Sign in", "<h1>Not set up</h1><p>This board does not offer sign-in with an email.</p>", 404)

    if path == "/signin" and method in ("GET", "HEAD"):
        return signin_page(cfg, q.get("next", "/board"))

    if path == "/auth/claim" and method in ("GET", "HEAD"):        # the confirmation page again (Settings > You links here)
        person = people.by_token(db_path, link_token) if link_token else None
        if not person or not people.is_link_login(person["login"]):
            return _redirect("/signin")
        return confirm_page(cfg, person, link_token or "", cfg["require_verified"])
    if path == "/auth/claim" and method == "POST":
        form = await _form(receive)
        c = signin.claim_from_link(db_path, link_token, form.get("csrf"))
        provider = form.get("provider", "")
        if not c:
            return error_page("This confirmation did not come from your link's page. Open your personal link again.", 403)
        try:
            url, state = signin.begin(db_path, provider, "/board", c)
        except signin.SignInError as exc:
            return error_page(str(exc), 404)
        return _redirect(url, [set_cookie(STATE, state, signin.STATE_SECONDS, "/auth/", scope, headers)])

    for provider in ("google", "github"):
        if path == f"/auth/{provider}/start" and method in ("GET", "HEAD"):
            try:
                url, state = signin.begin(db_path, provider, q.get("next", "/board"))      # a plain sign-in: it never moves a row
            except signin.SignInError as exc:
                return error_page(str(exc), 404)
            cookie = set_cookie(STATE, state, signin.STATE_SECONDS, "/auth/", scope, headers)
            return _redirect(url, [cookie])
        if path == f"/auth/{provider}/callback" and method in ("GET", "HEAD"):
            clear = _clear(STATE, "/auth/")
            if q.get("error"):
                return page("Sign-in cancelled", "<h1>Sign-in cancelled</h1><p>Nothing changed.</p><p><a class='btn' href='/signin'>Back to sign in</a></p>",
                            400, cookies=[clear])
            try:
                got = signin.complete(db_path, provider, q.get("state", ""), _cookie(headers, cookie_name(STATE)), q.get("code", ""), q.get("iss"))
                if got["claim"]:
                    resp = _claimed(db_path, scope, headers, cfg, got["claim"], got["emails"], got["primary"], provider, got["next"])
                    resp.headers.append("set-cookie", clear)
                    return resp
                emails = signin.choose(db_path, got["emails"], got["primary"])
                if len(emails) > 1:
                    key = signin.keep_choice(db_path, emails, provider, got["next"])
                    buttons = "".join(f'<button class="btn" name="email" value="{_esc(e)}">{_esc(e)}</button>' for e in emails)
                    return page("Which email?", f"<h1>Which email is you here?</h1><p>Your {signin.PROVIDERS[provider]['label']} account has "
                                f"several verified addresses this board knows.</p><form method=post action=/auth/pick><input type=hidden name=k "
                                f"value='{_esc(key)}'>{buttons}</form>", cookies=[clear])
                result = signin.finish(db_path, emails[0], provider)
            except signin.SignInError as exc:
                resp = error_page(str(exc))
                resp.headers.append("set-cookie", clear)
                return resp
            resp = _signed_in(db_path, scope, headers, cfg, {**result, "next": got["next"]})
            resp.headers.append("set-cookie", clear)
            return resp

    if path == "/auth/pick" and method == "POST":
        form = await _form(receive)
        kept = signin.take_choice(db_path, form.get("k", ""))
        chosen = people.normal_email(form.get("email", ""))
        if not kept or chosen not in kept["emails"]:
            return error_page("This choice has expired. Start again.")
        try:
            result = signin.finish(db_path, chosen, kept["via"])
        except signin.SignInError as exc:
            return error_page(str(exc))
        return _signed_in(db_path, scope, headers, cfg, {**result, "next": kept["next"]})

    if path == "/auth/email" and method == "POST":
        if not cfg["smtp"]:
            return error_page("This board does not send sign-in emails.", 404)
        form = await _form(receive)
        email = people.normal_email(form.get("email", ""))
        if not email:
            return signin_page(cfg, form.get("next", "/board"), "<p class=bad>That is not an email address.</p>", 422)
        ip = caller(scope, headers)
        # This browser's nonce: the link works only where it was asked for. Kept across requests, so every link asked from here works here.
        nonce = _cookie(headers, cookie_name(ELINK)) or ""
        if not (nonce.isascii() and 20 <= len(nonce) <= 64):
            nonce = secrets.token_urlsafe(24)
        elink = set_cookie(ELINK, nonce, signin.EMAIL_LINK_SECONDS, "/auth/email", scope, headers)
        wait = signin.limit(db_path, [("pair", f"{email}|{ip}|{nonce}"), ("ip", ip), ("email", email)])
        if wait:
            minutes = max(1, -(-wait // 60))
            other = methods_html({**cfg, "smtp": None}, form.get("next", "/board"))
            return page("Slow down", f"<h1>Too many sign-in emails</h1><p>Try again in {minutes} minute{'s' if minutes != 1 else ''}."
                        f"{' Or sign in another way:' if other else ''}</p>{other}", 429, headers={"Retry-After": str(wait)}, cookies=[elink])
        nxt = form.get("next", "/board")
        # Only the confirmation page's form (with its CSRF value) makes this a link-only person's confirmation, and then the link goes
        # only to the email an admin set for them (signin.send_link).
        c = signin.claim_from_link(db_path, link_token, form.get("claim")) if form.get("claim") else None

        def send() -> None:
            signin.send_link(db_path, email, nxt, c, browser=nonce)
        signin.background(send)
        return page("Check your email", f"<h1>Check your email</h1><p>If <b>{_esc(email)}</b> can sign in to this board, a sign-in link is on "
                    "its way. It works once, for 15 minutes.</p><p class=small>Nothing arrived? Check the address and your spam folder, or ask the "
                    "person who runs this board.</p><p class=small>Open the link in this browser.</p><p><a class=btn href='/signin'>Back</a></p>",
                    cookies=[elink])

    if path == "/auth/email/verify" and method in ("GET", "HEAD"):
        kept = signin.peek_email_link(db_path, q.get("t", ""))
        if not kept:
            return error_page("This sign-in link has expired or was already used. Ask for a new one.", 410)
        if not signin.browser_matches(kept, _cookie(headers, cookie_name(ELINK))):
            return other_browser_page(cfg, kept["email"])
        return page("Sign in", f"<h1>Sign in to Total Recall</h1><p>as <b>{_esc(kept['email'])}</b></p><form method=post action=/auth/email/verify>"
                    f"<input type=hidden name=t value='{_esc(q.get('t', ''))}'><button class='btn btn--primary'>Sign in</button></form>"
                    "<p class=small>Not you? Close this page: nothing happens until the button is pressed.</p>")
    if path == "/auth/email/verify" and method == "POST":
        form = await _form(receive)
        seen = signin.peek_email_link(db_path, form.get("t", ""))
        if seen and not signin.browser_matches(seen, _cookie(headers, cookie_name(ELINK))):
            return other_browser_page(cfg, seen["email"])          # not used up: the person can still open it where they asked
        kept = signin.use_email_link(db_path, form.get("t", "")) if seen else None
        if not kept:
            return error_page("This sign-in link has expired or was already used. Ask for a new one.", 410)
        try:
            if kept.get("claim"):
                return _claimed(db_path, scope, headers, cfg, kept["claim"], [kept["email"]], kept["email"], "email", kept.get("next") or "/board")
            result = signin.finish(db_path, kept["email"], "email")
        except signin.SignInError as exc:
            return error_page(str(exc))
        return _signed_in(db_path, scope, headers, cfg, {**result, "next": kept.get("next")})

    return page("Not found", "<h1>Not found</h1>", 404)
