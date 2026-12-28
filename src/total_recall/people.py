"""Who is at the board, and what they may do there: a small permission system with a host who is always admin.

Four roles, each with the rights of the one before it:

* **viewer**      reads the board of the projects they are given.
* **guest**       also comments, attaches a file, and *suggests* an answer to a decision (kept as a comment: someone who
                  may decide still decides).
* **maintainer**  also creates and edits cards, answers decisions, grooms, shelves and reorders.
* **admin**       everything: also deletes cards, manages people, sends prompts to this computer, and opens the memory store.

How a person is known, in this order:

0. **A verified email** (``signin.py``, off until configured): they sign in with Google, GitHub or a one-time emailed link, and a
   server-side session names the email. An email that is a login on the People page is that person; one in ``TR_BOARD_OWNERS`` is
   an admin; any other verified email is nobody (no access, no auto-join). An agent's Bearer token still comes first.
1. **A personal link.** An admin adds a person on the board's People page and gets a link (``/join?t=...``) to send them. Opening
   it once sets a cookie; agents and scripts can send the same token as ``Authorization: Bearer``. Works on any network.
2. **The private network.** Behind ``tailscale serve`` the proxy names the caller (``Tailscale-User-Login``): a login on the
   People page gets that person's role; a login in ``TR_BOARD_OWNERS`` is an admin.
3. **The desk.** A request that came through no proxy (this computer itself) is the **host**, and the host is always admin.
4. Anyone else who came through a proxy is a guest of ``TR_BOARD_GUEST_PROJECTS``, or sees nothing when that is empty.

Nothing changes until the board is shared: with no one on the People page and no ``TR_BOARD_OWNERS``, every caller is an
admin, as before. Publish the Explorer only on this computer (127.0.0.1) or behind a proxy that sets the headers above.

Settings (environment): TR_BOARD_OWNERS, TR_BOARD_GUEST_PROJECTS, TR_BOARD_DESK_NAME (the host's name, default "Owner").

**Server mode** (``TR_SERVER_MODE=1``, for a board that does not run on your own desk): 3 and "sharing is off, so everyone is an
admin" no longer apply. A caller is known only by a personal link, or by a login the private network names, and anyone else is
nobody (no role, sees nothing). The ``Tailscale-User-*`` headers are trusted only with ``TR_TRUST_TAILSCALE=1``, which you set when
``tailscale serve`` is the only way in (it sets those headers itself); off the desk any other proxy could pass them through.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from email.header import decode_header, make_header
from typing import Any, Mapping

ADMIN, MAINTAINER, GUEST, VIEWER = "admin", "maintainer", "guest", "viewer"
OWNER = ADMIN                      # the old name for the top role
ROLES = (VIEWER, GUEST, MAINTAINER, ADMIN)
CAPS = {
    VIEWER: {"read"},
    GUEST: {"read", "comment", "suggest"},
    MAINTAINER: {"read", "comment", "suggest", "decide", "edit"},
    ADMIN: {"read", "comment", "suggest", "decide", "edit", "delete", "people", "prompt", "memory", "loop"},
}

REFUSAL = "Your role on this board does not allow that. Ask the host to change it on the People page."

# What each role means, in one line a person reads where they choose it. The board page shows these words; it never invents its own.
ROLE_INFO = (
    {"id": VIEWER, "name": "Viewer", "can": "Can read the cards on their boards."},
    {"id": GUEST, "name": "Guest", "can": "Can read, comment, attach files and suggest an answer to a decision."},
    {"id": MAINTAINER, "name": "Maintainer", "can": "Can also create and edit cards, answer decisions, make boards and share their own boards."},
    {"id": ADMIN, "name": "Admin", "can": "Can do everything: invite people, set roles, delete cards and run the loop on this computer."},
)
SCOPES = {"all": "Every board, including boards made later.", "some": "Only the boards chosen."}


def role_info() -> list[dict[str, Any]]:
    """The roles, lowest first, each with its id, its name, one plain line of what it can do, and its capabilities."""
    return [{**r, "caps": sorted(CAPS[r["id"]])} for r in ROLE_INFO]


def role_name(role: str | None) -> str:
    return next((r["name"] for r in ROLE_INFO if r["id"] == role), (role or "").title())


def scope_of(person: Mapping[str, Any]) -> str:
    """"all" when a person sees every board (``projects`` is None), "some" when they see a list (perhaps empty)."""
    return "all" if person.get("projects") is None else "some"


class LastAdmin(Exception):
    """The change would leave a server-mode board with no admin who can manage people (409)."""


def _list(value: str | None) -> list[str]:
    return [p.strip() for p in (value or "").split(",") if p.strip()]


def _clean(name: str, limit: int = 40) -> str:
    """A display name: one line, no markup, at most ``limit`` characters."""
    return re.sub(r"[\x00-\x1f<>]", "", name).strip()[:limit]


def _decoded(value: str) -> str:
    """The proxy sends a non-ASCII name as an RFC 2047 encoded word."""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _on(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def settings(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    env = os.environ if env is None else env
    server = _on(env.get("TR_SERVER_MODE"))
    trust = env.get("TR_TRUST_TAILSCALE")
    return {"owners": {o.lower() for o in _list(env.get("TR_BOARD_OWNERS"))}, "guest_projects": _list(env.get("TR_BOARD_GUEST_PROJECTS")),
            "desk_name": _clean(env.get("TR_BOARD_DESK_NAME") or "Owner"), "server": server,
            # On the desk the headers are trusted as before; on a server only when the operator says tailscale serve is the way in.
            "trust_tailscale": _on(trust) if trust is not None else not server,
            # A sign-in proxy (oauth2-proxy, Cloudflare Access, Google IAP) in front of the board names the person in a header. It is
            # trusted only from the proxy's own addresses, so a caller that reaches the board another way cannot claim to be someone.
            "proxy_header": (env.get("TR_TRUST_PROXY_HEADER") or "").strip().lower(),
            "proxy_name_header": (env.get("TR_TRUST_PROXY_NAME_HEADER") or "").strip().lower(),
            "proxies": _list(env.get("TR_TRUSTED_PROXIES") or "127.0.0.1/32,::1/128")}


LOOPBACK = ("127.0.0.1", "::1", "localhost", "")


def open_door(env: Mapping[str, str] | None = None, bind: str | None = None) -> str | None:
    """Why anyone who reaches this board could be its admin, or None when that cannot happen. Off server mode, a caller with no
    name who did not come through a proxy is taken for the host (``_who``). That is only safe while the board listens on this
    computer alone: bound to a network address, every machine that reaches it directly is an admin (card c1ae3ca6)."""
    env = os.environ if env is None else env
    s = settings(env)
    if s["server"]:
        return None
    bind = (bind if bind is not None else env.get("TR_BOARD_BIND") or "").strip().lower()
    if bind in LOOPBACK:
        return None
    return (f"This board listens on {bind} and is not in server mode, so anyone who reaches that address directly, without a "
            "personal link or a sign-in, is an admin. Set TR_SERVER_MODE=1 (with HIVE_SECRET on the Hive), or listen on 127.0.0.1 "
            "behind tailscale serve or a sign-in proxy. See https://doochman.github.io/total-recall/docs/teams.html.")


def _from_proxy(client: str | None, proxies: list[str]) -> bool:
    import ipaddress
    if not client:
        return False
    try:
        ip = ipaddress.ip_address(client)
        return any(ip in ipaddress.ip_network(p, strict=False) for p in proxies)
    except ValueError:
        return False


def proxy_login(headers: Mapping[str, str], client: str | None, env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """The login and name a trusted sign-in proxy gives, or ("", ""). Google IAP writes "accounts.google.com:me@x.com"."""
    s = settings(env)
    if not s["proxy_header"] or not _from_proxy(client, s["proxies"]):
        return "", ""
    login = (headers.get(s["proxy_header"]) or "").strip().lower()
    login = login.split(":", 1)[1] if login.startswith("accounts.google.com:") else login
    name = _clean(_decoded(headers.get(s["proxy_name_header"]) or "")) if s["proxy_name_header"] else ""
    return login, name


NOBODY = {"name": "", "login": "", "role": "", "projects": [], "sharing": True}


# ── the People store (in the backlog's SQLite file) ────────────────────────────────────────────────────────────────────
_EXTRA = (("token_expires", "REAL"), ("token_used_at", "REAL"), ("token_made_at", "REAL"),
          # verified email sign-in (signin.py): the email an admin expects a link-only person to confirm, and how a login was last verified
          ("email", "TEXT"), ("verified_via", "TEXT"), ("verified_at", "REAL"))

# An email typed by a person (an invite, the address a link-only person should confirm). Tailscale logins such as "me@github" are
# still accepted as a plain login; only a field that says it is an email is held to this.
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")


def normal_email(value: Any) -> str:
    """An email in one comparable form, or "" when it is not one.

    Only plain ASCII is accepted, after trimming and lower-casing. Nothing is folded or dropped: the Kelvin sign is not "k", "\u00df"
    is not "ss", and a zero-width joiner, a soft hyphen or any other invisible character makes the address invalid rather than vanishing
    (each of those would let two different mailboxes compare equal). An internationalised domain is accepted in its ASCII ``xn--`` form."""
    raw = (value if isinstance(value, str) else "").strip()
    if not raw.isascii():
        return ""
    email = raw.lower()
    return email if len(email) <= 254 and EMAIL_RE.fullmatch(email) else ""


def is_link_login(login: str | None) -> bool:
    """A person known only by a personal link (``link:<8 hex>``), not yet by a verified email."""
    return (login or "").startswith("link:")


def _db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=5)
    conn.execute("CREATE TABLE IF NOT EXISTS board_people (login TEXT PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL, projects TEXT NOT NULL, "
                 "token_hash TEXT, created_at REAL NOT NULL, added_by TEXT)")
    have = {r[1] for r in conn.execute("PRAGMA table_info(board_people)")}
    for col, kind in _EXTRA:                       # a board from before link expiry gets the columns on first use
        if col not in have:
            conn.execute(f"ALTER TABLE board_people ADD COLUMN {col} {kind}")
    return conn


def link_days(env: Mapping[str, str] | None = None) -> float | None:
    """How long a personal link works: TR_LINK_DAYS (0 or "never": no limit). The default is 90 days in server mode, no limit on a desk."""
    env = os.environ if env is None else env
    raw = (env.get("TR_LINK_DAYS") or "").strip().lower()
    if raw in ("0", "never", "none"):
        return None
    if raw:
        return float(raw)
    return 90.0 if _on(env.get("TR_SERVER_MODE")) else None


def _expiry(now: float) -> float | None:
    days = link_days()
    return now + days * 86400 if days else None


USED_EVERY = 300   # seconds: "last used" is written at most this often per person


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


_COLS = "login, name, role, projects, token_hash, created_at, added_by, token_expires, token_used_at, token_made_at, email, verified_via, verified_at"


def _row(r) -> dict[str, Any]:
    projects = json.loads(r[3]) if r[3] else []
    return {"login": r[0], "name": r[1], "role": r[2], "projects": None if projects == ["*"] else projects,
            "scope": "all" if projects == ["*"] else "some", "has_link": bool(r[4]),
            "created_at": r[5], "added_by": r[6], "link_expires": r[7], "link_used_at": r[8], "link_made_at": r[9] or r[5],
            # link: known by a personal link only; email: the login is an email (verified once verified_at is set)
            "kind": "link" if is_link_login(r[0]) else "email", "email": r[10] or (r[0] if "@" in r[0] else None),
            "verified_via": r[11], "verified_at": r[12]}


def list_people(db_path: str) -> list[dict[str, Any]]:
    conn = _db(db_path)
    try:
        return [_row(r) for r in conn.execute(f"SELECT {_COLS} FROM board_people ORDER BY name")]
    finally:
        conn.close()


def any_people(db_path: str | None) -> bool:
    if not db_path:
        return False
    try:
        conn = _db(db_path)
        try:
            return conn.execute("SELECT 1 FROM board_people LIMIT 1").fetchone() is not None
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def _check(role: str, projects: Any) -> list[str]:
    if role not in ROLES:
        raise ValueError(f"role is one of {', '.join(ROLES)}")
    if projects in (None, "*", ["*"]):
        return ["*"]
    if isinstance(projects, str):
        projects = _list(projects)
    if not isinstance(projects, list) or not all(isinstance(p, str) and p for p in projects):
        raise ValueError("projects is a list of project names, or '*' for all of them")
    if "*" in projects:
        # ["a", "*"] would be stored as a list and mean "a, and a board called *", never "every board": say so instead.
        raise ValueError("Choose every board (\"*\") or a list of boards, not both.")
    return sorted(set(projects))


def _guard_last_admin(conn: sqlite3.Connection, login: str, new_role: str | None) -> None:
    """In server mode with no TR_BOARD_OWNERS, the People page's admins are the only people who can manage people: never leave none."""
    s = settings()
    if not s["server"] or s["owners"]:
        return
    r = conn.execute("SELECT role FROM board_people WHERE login = ?", (login,)).fetchone()
    if not r or r[0] != ADMIN or new_role == ADMIN:
        return
    admins = conn.execute("SELECT COUNT(*) FROM board_people WHERE role = ?", (ADMIN,)).fetchone()[0]
    if admins <= 1:
        raise LastAdmin("This is the board's last admin: make someone else an admin first, or nobody could manage people any more.")


def add_person(db_path: str, name: str, role: str, projects: Any = None, login: str | None = None, by: str = "host",
               link: bool = True) -> tuple[dict[str, Any], str | None]:
    """Add someone. Returns the person and a token for their personal link (shown once; only its hash is kept). With ``link=False``
    (someone invited by email who signs in with it) no token is made and None is returned: an agent token can be made later."""
    name = _clean(name or "")
    if not name:
        raise ValueError("a person needs a name")
    projs = _check(role, projects)
    login = (login or "").strip().lower() or "link:" + secrets.token_hex(4)
    if not link and is_link_login(login):
        raise ValueError("Someone without a personal link needs an email to sign in with.")
    token = secrets.token_urlsafe(24) if link else None
    conn = _db(db_path)
    try:
        if conn.execute("SELECT 1 FROM board_people WHERE login = ?", (login,)).fetchone():
            raise ValueError(f"{login} is already on the board")
        now = time.time()
        conn.execute(f"INSERT INTO board_people ({_COLS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (login, name, role, json.dumps(projs), _hash(token) if token else None, now, by[:80], _expiry(now) if token else None, None,
                      now, None, None, None))
        conn.commit()
    finally:
        conn.close()
    return next(p for p in list_people(db_path) if p["login"] == login), token


def update_person(db_path: str, login: str, role: str | None = None, projects: Any = "keep", name: str | None = None,
                  email: str | None = None) -> dict[str, Any]:
    """Change a person's role, boards or name. ``email`` (link-only people): the address they are asked to confirm ("" clears it)."""
    conn = _db(db_path)
    try:
        r = conn.execute("SELECT login, name, role, projects FROM board_people WHERE login = ?", (login,)).fetchone()
        if r is None:
            raise KeyError(login)
        if email is not None:
            if not is_link_login(login):
                raise ValueError("This person already signs in with their email; it cannot be changed here.")
            wanted = normal_email(email) if email.strip() else ""
            if email.strip() and not wanted:
                raise ValueError("That is not an email address.")
            if wanted and conn.execute("SELECT 1 FROM board_people WHERE login = ? OR (email = ? AND login != ?)", (wanted, wanted, login)).fetchone():
                raise ValueError(f"{wanted} is already someone else's on the People page.")
            conn.execute("UPDATE board_people SET email = ? WHERE login = ?", (wanted or None, login))
        new_role = role or r[2]
        if new_role != r[2]:
            _guard_last_admin(conn, login, new_role)
        projs = json.loads(r[3]) if projects == "keep" else _check(new_role, projects)
        _check(new_role, projs)
        conn.execute("UPDATE board_people SET role = ?, projects = ?, name = ? WHERE login = ?", (new_role, json.dumps(projs), _clean(name or r[1]), login))
        conn.commit()
    finally:
        conn.close()
    return next(p for p in list_people(db_path) if p["login"] == login)


def remove_person(db_path: str, login: str) -> bool:
    conn = _db(db_path)
    try:
        _guard_last_admin(conn, login, None)
        n = conn.execute("DELETE FROM board_people WHERE login = ?", (login,)).rowcount
        try:
            conn.execute("DELETE FROM board_sessions WHERE login = ?", (login,))   # signed-in browsers stop at once (signin.py)
        except sqlite3.OperationalError:
            pass                                                                    # no sign-in ever happened on this board
        conn.commit()
        return n > 0
    finally:
        conn.close()


def new_link(db_path: str, login: str) -> str:
    """A fresh token for someone's personal link; the old link stops working."""
    token = secrets.token_urlsafe(24)
    conn = _db(db_path)
    try:
        now = time.time()
        if conn.execute("UPDATE board_people SET token_hash = ?, token_expires = ?, token_used_at = NULL, token_made_at = ? WHERE login = ?",
                        (_hash(token), _expiry(now), now, login)).rowcount == 0:
            raise KeyError(login)
        conn.commit()
    finally:
        conn.close()
    return token


def _one(db_path: str | None, where: str, value: str) -> dict[str, Any] | None:
    if not (db_path and value):
        return None
    conn = _db(db_path)
    try:
        r = conn.execute(f"SELECT {_COLS} FROM board_people WHERE {where} = ?", (value,)).fetchone()
    finally:
        conn.close()
    return _row(r) if r else None


def by_token(db_path: str | None, token: str | None) -> dict[str, Any] | None:
    """The person behind a personal link's token, unless it expired. Notes when it was last used (at most every USED_EVERY seconds)."""
    person = _one(db_path, "token_hash", _hash(token)) if token else None
    if not person:
        return None
    now = time.time()
    if person.get("link_expires") and person["link_expires"] < now:
        return None
    if db_path and (person.get("link_used_at") or 0) < now - USED_EVERY:
        try:
            conn = _db(db_path)
            try:
                conn.execute("UPDATE board_people SET token_used_at = ? WHERE login = ?", (now, person["login"]))
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error:
            pass                                    # a busy database never refuses a person because of the note
    return person


def by_login(db_path: str | None, login: str) -> dict[str, Any] | None:
    """The person with this login. A link-only login that has since moved to a verified email (signin.adopt) finds the new row, so a
    bridge configured with the old login (TR_TRELLO_MEMBERS) keeps working."""
    found = _one(db_path, "login", login)
    if found or not (db_path and is_link_login(login)):
        return found
    conn = _db(db_path)
    try:
        r = conn.execute("SELECT new_login FROM board_people_moves WHERE old_login = ?", (login,)).fetchone()
    except sqlite3.OperationalError:
        r = None
    finally:
        conn.close()
    return _one(db_path, "login", r[0]) if r else None


# ── who is calling ─────────────────────────────────────────────────────────────────────────────────────────────────────
def who(headers: Mapping[str, str], env: Mapping[str, str] | None = None, db_path: str | None = None, token: str | None = None,
        client: str | None = None, session: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The person behind a request. ``headers`` has lower-case names; ``token`` is the personal link's token (cookie or Bearer);
    ``client`` is the address the request came from (a sign-in proxy is trusted only from its own); ``session`` is a verified-email
    sign-in (signin.session: login, email, via). Returns name, login, role, projects (None: every project), scope ("all" or "some",
    the same fact in words) and ``via``: how they are known (token, session, tailscale, proxy, desk, or "" for nobody)."""
    person = _who(headers, env, db_path, token, client, session)
    person["scope"] = scope_of(person)
    return person


def desk_name(db_path: str | None, env: Mapping[str, str] | None = None) -> str:
    """The host's name: what they set in Settings > You (board setting desk_name), else TR_BOARD_DESK_NAME, else "Owner"."""
    if db_path:
        try:
            from . import board_settings
            saved = _clean(str(board_settings.get(db_path, "desk_name", "") or ""))
            if saved:
                return saved
        except (sqlite3.Error, OSError, ValueError):
            pass
    return settings(env)["desk_name"]


def _who(headers: Mapping[str, str], env: Mapping[str, str] | None, db_path: str | None, token: str | None,
         client: str | None, session: Mapping[str, Any] | None = None) -> dict[str, Any]:
    s = settings(env)
    s["desk_name"] = desk_name(db_path, env)
    person = by_token(db_path, token)
    if person:
        return {"name": person["name"], "login": person["login"], "role": person["role"], "projects": person["projects"], "sharing": True,
                "via": "token"}
    if session and session.get("login"):
        # A verified email: that person on the People page, an owner, or nobody. Never a guest, never an automatic join.
        login, email, via = session["login"], session.get("email") or session["login"], "session:" + (session.get("via") or "email")
        person = by_login(db_path, login)
        if person:
            return {"name": person["name"], "login": person["login"], "role": person["role"], "projects": person["projects"],
                    "sharing": True, "email": email, "via": via}
        if login in s["owners"]:
            return {"name": login.split("@")[0], "login": login, "role": ADMIN, "projects": None, "sharing": True, "email": email, "via": via}
        network = (headers.get("tailscale-user-login") or "").strip() if s["trust_tailscale"] else ""
        if not (network or proxy_login(headers, client, env)[0]):
            return {**NOBODY, "login": login, "email": email, "via": via}
        # else: the private network or a sign-in proxy also names this caller, and that verified identity decides (below)
    login = (headers.get("tailscale-user-login") or "").strip().lower() if s["trust_tailscale"] else ""
    name = _clean(_decoded(headers.get("tailscale-user-name") or "")) if s["trust_tailscale"] else ""
    via = "tailscale" if login else "proxy"
    if not login:
        login, name = proxy_login(headers, client, env)
    forwarded = bool(headers.get("x-forwarded-for") or headers.get("x-forwarded-host"))
    if s["server"] and not login:
        return dict(NOBODY)   # server mode: only a personal link or a login the private network names is anyone
    if not (s["owners"] or any_people(db_path)) and not s["server"]:
        # Sharing is off: one board, one kind of person. A name from the proxy is still used for attribution.
        return {"name": name or s["desk_name"], "login": login, "role": ADMIN, "projects": None, "sharing": False, "host": not forwarded}
    if login:
        person = by_login(db_path, login)
        if person:
            if not person.get("verified_at") and db_path:
                _note_verified(db_path, login, via)    # the private network or the sign-in proxy verified this login: say so once
            return {"name": person["name"] or name, "login": login, "role": person["role"], "projects": person["projects"], "sharing": True,
                    "via": via}
        if login in s["owners"]:
            return {"name": name or login.split("@")[0], "login": login, "role": ADMIN, "projects": None, "sharing": True, "via": via}
    if not login and not forwarded:
        return {"name": s["desk_name"], "login": "", "role": ADMIN, "projects": None, "sharing": True, "host": True}
    typed = _clean(headers.get("x-board-name") or "")
    return {"name": name or typed or (login.split("@")[0] if login else ""), "login": login, "role": GUEST,
            "projects": list(s["guest_projects"]), "sharing": True}


def _note_verified(db_path: str, login: str, via: str) -> None:
    try:
        conn = _db(db_path)
        try:
            conn.execute("UPDATE board_people SET verified_via = ?, verified_at = ? WHERE login = ? AND verified_at IS NULL", (via, time.time(), login))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass                                        # a busy database never refuses a person because of the note


def can(person: Mapping[str, Any], cap: str) -> bool:
    return cap in CAPS.get(person.get("role") or "", set())


# What each call needs. Paths are matched in order; anything not listed is the memory store: admin only.
_RULES: list[tuple[str, re.Pattern, str]] = [
    ("GET", re.compile(r"^/(vision|proposals/[^/]+|nightshift)$"), "edit"),       # the plan and the night shift: people who run the board
    ("GET", re.compile(r"^/(board|whoami|whoami/agent|settings|health|favicon\.(ico|svg)|clock|login|logout|sw\.js|static/[^/]+|tasks|tasks/projects|inbox|groom|prs|insights|pilot|ladder|export"
                       r"|tasks/[^/]+/(comments|attachments|history)|attachments/[^/]+|timers/[^/]+/report)$"), "read"),
    ("GET", re.compile(r"^/leaderboard$"), "read"),                                 # the week, on the boards the person sees (leaders.py)
    ("GET", re.compile(r"^/loose-ends$"), "read"),                                 # cards whose status is not true any more (proof.py)
    ("POST", re.compile(r"^/loose-ends(/undo)?$"), "people"),                      # put them right in bulk: admins
    ("POST", re.compile(r"^/tasks/similar$"), "read"),                             # look before you file: changes nothing (similar.py)
    ("POST", re.compile(r"^/presence$"), "read"),
    ("PUT", re.compile(r"^/whoami/name$"), "read"),                                    # your own name: anyone the board knows
    ("GET", re.compile(r"^/(boards|roles|boards/[A-Za-z0-9._-]+/access)$"), "read"),
    ("GET", re.compile(r"^/(portfolio|portfolio\.json|teams|request-boards)$"), "read"),           # teams and the portfolio: what the person sees (teams.py)   # the boards a person sees, who sees one, the roles
    ("PATCH", re.compile(r"^/boards/[A-Za-z0-9._-]+/access$"), "edit"),                # share a board: its creator or an admin (boards.py)
    ("*", re.compile(r"^/boards/[A-Za-z0-9._-]+/webhooks(/[a-f0-9]+(/test)?)?$"), "edit"),   # its webhooks: creator, admin or team lead (board_hooks.py)
    ("*", re.compile(r"^/teams(/[a-z0-9-]+)?$"), "edit"),                           # make or change a team: admins, a lead its members (teams.py)
    ("PUT", re.compile(r"^/boards/[A-Za-z0-9._-]+/access$"), "edit"),
    ("PUT", re.compile(r"^/settings/links/[A-Za-z0-9._-]+$"), "edit"),           # a board's links: its creator or an admin (boards.py)
    ("POST", re.compile(r"^/boards$"), "edit"),                                    # create one (boards.py: share_with is an admin's)
    ("PATCH", re.compile(r"^/boards/[a-z0-9-]+$"), "edit"),                        # its creator or an admin (checked in boards.py)
    ("POST", re.compile(r"^/tasks/[^/]+/(comments|attachments)$"), "comment"),
    ("POST", re.compile(r"^/tasks/[^/]+/decide$"), "suggest"),
    ("POST", re.compile(r"^/tasks/[^/]+/(act|let-go)$"), "edit"),                 # a person's choice on a card: back, later, done, trash
    ("POST", re.compile(r"^/tasks/[^/]+/join(/undo)?$"), "edit"),                 # join a card into another of the same board (task_join.py)
    ("POST", re.compile(r"^/(tasks|tasks/draft|tasks/reorder|shelf|tasks/[^/]+/(groom|unshelve|ask))$"), "edit"),
    ("PATCH", re.compile(r"^/tasks/[^/]+$"), "edit"),
    ("DELETE", re.compile(r"^/attachments/[^/]+$"), "edit"),
    ("DELETE", re.compile(r"^/tasks/[^/]+$"), "delete"),
    ("POST", re.compile(r"^/ai/test$"), "edit"),                       # asking a model: the people who may draft and groom cards
    ("POST", re.compile(r"^/prompts$"), "prompt"),
    ("*", re.compile(r"^/(loop|backups)(/[a-z]+)?$"), "loop"),        # the loop service and backups: they act on the host's computer
    ("*", re.compile(r"^/people(/.*)?$"), "people"),
    ("PUT", re.compile(r"^/settings/[a-z]+(/[A-Za-z0-9._-]+)?$"), "people"),              # the board's settings: the host
]


def needs(method: str, path: str) -> str:
    """The capability a call needs: read, comment, suggest, edit, delete, prompt, people, or memory (everything else)."""
    m = "GET" if method == "HEAD" else method
    for meth, pat, cap in _RULES:
        if meth in (m, "*") and pat.match(path):
            return cap
    return "memory"


def may(person: Mapping[str, Any], method: str, path: str) -> bool:
    """May this person make this call at all? (Which project a card belongs to is checked separately.)"""
    return can(person, needs(method, path))


def sees(person: Mapping[str, Any], project: str | None) -> bool:
    """May this person see a card of this project?"""
    return person.get("projects") is None or (project or "") in (person.get("projects") or [])
