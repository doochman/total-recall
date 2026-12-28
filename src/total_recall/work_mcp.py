"""The work MCP: ten tools over the Hive's REST API, so any agent host can do the backlog loop without shell rules.

    total-recall mcp --work          stdio MCP server
    total-recall mcp --work --list   print the tool names and exit
    POST /mcp/work on the Hive       the same tools over HTTP, for agents that cannot run a local command (no ``attach``)

Environment: HIVE (default http://127.0.0.1:8000), HIVE_TOKEN (sent as a Bearer token when set), TR_AGENT (the agent name;
every tool that writes also takes an ``agent`` argument), TR_AI (the model, when the agent name does not say it), TR_PERSON (whose
agent this is, for the shared token only: a personal token already proves it).

There is deliberately no decide tool: agents never answer decisions (AGENTS.md). ``inbox`` shows what waits on a person.
``find`` reads the backlog and ``propose`` files what an agent found as a new card (or raises a decision as options for a person),
so an agent never needs curl to look around or to leave a finding behind. Results drop empty fields, so a model reads less.
``done`` hands a card in for review (status needs-review): a person accepts it in their inbox, or it closes when its pull request
merges. The tools are thin; the rules live in their descriptions because that is what the model reads.
"""
from __future__ import annotations

import contextvars
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from email.header import Header
from typing import Any

from .task_prs import waits

RULES = (
    "Rules: never take a decision (a decision card is answered by a person, never by you). Work to the card's Accept line and "
    "no further. Evidence says what is NOT proven as well as what is. Never merge; a person merges. Anything you ask a person "
    "is a choice: give options and the one you recommend."
)
KINDS = ("evidence", "note", "question", "handover", "opinion")
_OPTIONS = {"type": "array", "description": "Two to four choices for the person, each {key, label, detail}; the board adds "
            "'something else' and Trash.", "items": {"type": "object", "required": ["key", "label"],
                                                     "properties": {"key": {"type": "string"}, "label": {"type": "string"},
                                                                    "detail": {"type": "string"}}}}
_REC = {"type": "string", "description": "The key of the option you recommend; say why in the text."}
TIERS = ("local", "capable", "frontier")

_STR = {"type": "string"}
_AGENT = {"type": "string", "description": "Who is calling: your model name, e.g. claude-opus-5-6 (default: the TR_AGENT env var, else 'agent'). The card shows it as the AI; the person comes from the token."}
_CARD = {"type": "string", "description": "Card id, or its first 6+ characters (the 8-character short form works)."}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "inbox",
        "description": "Read only. What waits on a person (decisions, questions, reviews), most freeing first, optionally for one "
                       "project. Use it to know what is blocked on people; you cannot answer any of it. " + RULES,
        "inputSchema": {"type": "object", "properties": {"project": {**_STR, "description": "Backlog name, e.g. total-recall."}}},
    },
    {
        "name": "claim",
        "description": "Claim the next workable card of a project for your model tier, or one named card (it becomes "
                       "in-progress, held by you with a lease), and return the card together with its context pack: read the pack "
                       "before you start. Returns {\"task\": null} when nothing is workable. A card someone else holds on a live "
                       "lease is refused. Give the card back with `release` if you cannot finish. " + RULES,
        "inputSchema": {"type": "object", "properties": {
            "project": {**_STR, "description": "Backlog to take the next card from, e.g. total-recall (needed without card)."},
            "card": {**_CARD, "description": "Claim this card instead of the next one: its id, or its first 6+ characters."},
            "tier": {**_STR, "enum": list(TIERS), "description": "Only cards for a model this strong (local, capable, frontier)."},
            "budget": {"type": "integer", "description": "Context pack size in characters (default 16000)."},
            "agent": _AGENT}},
    },
    {
        "name": "context",
        "description": "Read only. The context pack for a card: the card, the decisions it depends on, what its blockers handed in, "
                       "related cards. " + RULES,
        "inputSchema": {"type": "object", "required": ["card"], "properties": {
            "card": _CARD, "budget": {"type": "integer", "description": "Size in characters, 1000 to 200000 (default 16000)."}}},
    },
    {
        "name": "evidence",
        "description": "Post to the card's timeline. kind is evidence (what you did and what it showed), note, question (to a person), "
                       "handover (for the next agent) or opinion. Evidence must say what is NOT proven. On a card you hold it also "
                       "renews your lease (two hours), so post progress on long work. A question needs options and recommended "
                       "(on a decision card it is about that card's own options): it opens a decision the card waits for. " + RULES,
        "inputSchema": {"type": "object", "required": ["card", "text"], "properties": {
            "card": _CARD, "text": {**_STR, "description": "What you did, what it showed, what is not proven."},
            "kind": {**_STR, "enum": list(KINDS), "description": "Default evidence."},
            "options": _OPTIONS, "recommended": _REC, "agent": _AGENT}},
    },
    {
        "name": "release",
        "description": "Give a card you hold back to the backlog (todo) with the reason. Use it when you are stuck, blocked on a "
                       "decision, or out of budget. If you need a person to choose (the reason asks something), give options and "
                       "recommended: that opens a decision the card waits for, and it comes back to the agents once answered. " + RULES,
        "inputSchema": {"type": "object", "required": ["card", "reason"], "properties": {
            "card": _CARD, "reason": _STR, "options": _OPTIONS, "recommended": _REC,
            "question": {**_STR, "description": "The question, if it is not the reason itself."}, "agent": _AGENT}},
    },
    {
        "name": "done",
        "description": "Post your evidence (if given) and hand the card in for review (status needs-review): a person accepts it "
                       "in their inbox, or it closes when its pull request merges. Only when its Accept line passes. The result "
                       "says closed_with_open_blockers when cards that block it are still open: then say so on the card. A "
                       "decision or a person step is refused: agents never decide. " + RULES,
        "inputSchema": {"type": "object", "required": ["card"], "properties": {
            "card": _CARD, "evidence": {**_STR, "description": "Evidence to post first: what passed, what is not proven."},
            "summary": {**_STR, "description": "Hand-in note for the next session: what you did and learned. Stored as one memory linked to the card."},
            "files": {"type": "array", "items": {"type": "string"}, "description": "Files changed (with the hand-in note)."},
            "checks": {"type": "array", "items": {"type": "string"}, "description": "Checks run and their result (with the hand-in note)."},
            "agent": _AGENT}},
    },
    {
        "name": "find",
        "description": "Read only. Look through a backlog: open cards by default (not done or rejected), filtered by words in the "
                       "title and text, status, epic or badge, most urgent first. One short line per card; read one in full with "
                       "`context`. Without project it lists the boards you can see. Use it before `propose`, so you do not file a "
                       "card that exists. " + RULES,
        "inputSchema": {"type": "object", "properties": {
            "project": {**_STR, "description": "Backlog name, e.g. total-recall. Leave it out to list your boards."},
            "text": {**_STR, "description": "Words that must all appear in the title or text (any case)."},
            "status": {**_STR, "enum": ["open", "all", "todo", "in-progress", "needs-review", "done", "rejected"],
                       "description": "Default open: everything not done or rejected."},
            "epic": {**_STR, "description": "Only cards of this epic."},
            "badge": {**_STR, "description": "Only cards with this badge (bug, no-regret, big-ticket, decision, ...)."},
            "limit": {"type": "integer", "description": "Most cards to return, 1 to 200 (default 25)."}}},
    },
    {
        "name": "propose",
        "description": "File what you found as a new card in a backlog (status todo): a bug, a gap, a follow-up outside your card's "
                       "Accept line. Give what is wrong, what to do and an Accept line a person can check. To ask a person to "
                       "choose, give options (2 to 5) and the one you recommend: it becomes a decision card in their inbox, and "
                       "you still never answer it. New cards start low (priority 200) unless you say otherwise; a person ranks "
                       "them. Look with `find` first. " + RULES,
        "inputSchema": {"type": "object", "required": ["project", "title", "what", "accept"], "properties": {
            "project": {**_STR, "description": "Backlog name, e.g. total-recall."},
            "title": {**_STR, "description": "One line that says the outcome, not the activity."},
            "what": {**_STR, "description": "What is wrong or missing, and how you know (file, command, output)."},
            "do": {**_STR, "description": "The change you suggest, as concretely as you can."},
            "accept": {**_STR, "description": "How a person checks it is done: a command, a test or a thing to see."},
            "badge": {**_STR, "description": "bug, no-regret, big-ticket, ... (ignored for a decision)."},
            "priority": {"type": "integer", "description": "Lower is more urgent. Default 200 (after the planned work)."},
            "blocked_by": {"type": "array", "items": _STR, "description": "Ids of cards that must close first."},
            "options": {"type": "array", "description": "For a decision: 2 to 5 choices.", "items": {"type": "object",
                        "required": ["key", "label"], "properties": {"key": _STR, "label": _STR, "detail": _STR}}},
            "recommended": {**_STR, "description": "For a decision: the key of the option you recommend, and say why in what."},
            "not_a_duplicate": {"type": "boolean", "description": "Only after propose named cards that read like yours and you read them"},
            "new_board": {"type": "boolean", "description": "Only to start a board whose name is close to one that exists (a "
                          "likely typo is refused otherwise)."},
            "agent": _AGENT}},
    },
    {
        "name": "ask_team",
        "description": "Your card needs another team's work: file a request on their board, and your card waits on it. A person "
                       "on their team accepts it (then it is work for their agents) or declines it (the reason comes back to your "
                       "card as a question). You can read the request and comment on it; you cannot work it. Without board it lists "
                       "the boards you may ask. Use it instead of waiting on a card id from a board you cannot open (refused). " + RULES,
        "inputSchema": {"type": "object", "required": ["card"], "properties": {
            "card": {**_CARD, "description": "Your card that needs it."},
            "board": {**_STR, "description": "Their board's name. Leave it out to list the boards you may ask."},
            "title": {**_STR, "description": "What you need from them, as an outcome."},
            "what": {**_STR, "description": "Why your card needs it, and what you know (file, endpoint, error)."},
            "accept": {**_STR, "description": "How both teams will know it is done: a command, a test, a thing to see."},
            "agent": _AGENT}},
    },
    {
        "name": "attach",
        "description": "Attach a file (a screenshot, a log, a document) to the card's timeline, with a caption: give path (a file "
                       "on the machine that runs the tools, stdio only) or name and data (its bytes as base64, which works over "
                       "HTTP too). Up to 15 MB. Returns markdown to put the picture in your evidence. " + RULES,
        "inputSchema": {"type": "object", "required": ["card"], "properties": {
            "card": _CARD, "path": {**_STR, "description": "The file's path on this machine (stdio only)."},
            "name": {**_STR, "description": "With data: the file's name, e.g. board-390px.png (its extension says its type)."},
            "data": {**_STR, "description": "With name: the file's bytes, base64."},
            "caption": {**_STR, "description": "What it shows."}, "agent": _AGENT}},
    },
]
TOOL_NAMES = [t["name"] for t in TOOLS]
LOCAL_ONLY: set[str] = set()   # tools never offered over HTTP (attach is: over HTTP it takes data, never a path)

# Where the tools reach the Hive, and with whose token. Over stdio that is HIVE and HIVE_TOKEN; over HTTP (POST /mcp/work) the
# Hive sets it per call to itself with the caller's own token, so a teammate's agent keeps to that teammate's boards.
_CONN: contextvars.ContextVar[tuple[str, str] | None] = contextvars.ContextVar("work_mcp_conn", default=None)
_REMOTE: contextvars.ContextVar[bool] = contextvars.ContextVar("work_mcp_remote", default=False)
_WHO: contextvars.ContextVar[str] = contextvars.ContextVar("work_mcp_agent", default="")   # the agent of the call in hand
# Over HTTP, the caller's X-TR-Agent header names the agent when a tool call does not: one header, every change signed.
_CALLER: contextvars.ContextVar[str] = contextvars.ContextVar("work_mcp_caller", default="")
_SAID: contextvars.ContextVar[dict | None] = contextvars.ContextVar("work_mcp_said", default=None)   # its X-TR-Person and X-TR-AI, over HTTP
_CLIENT = [""]   # over stdio: the name the MCP client gave at initialize ("claude-code"), when nothing better says which AI this is


class WorkError(Exception):
    """A Hive refusal or an unreachable Hive, said in words the model can act on."""


def _hive() -> str:
    conn = _CONN.get()
    return conn[0] if conn else os.environ.get("HIVE", "http://127.0.0.1:8000").rstrip("/")


def _token() -> str:
    conn = _CONN.get()
    return conn[1] if conn else os.environ.get("HIVE_TOKEN", "")


def _agent(args: dict) -> str:
    return str(args.get("agent") or _CALLER.get() or os.environ.get("TR_AGENT") or "agent")


def _identity() -> dict[str, str]:
    """The person and the AI this call says it is for. With a personal token the Hive takes the person from the token and ignores
    the one named here; on the shared token it is kept as stated, not signed in."""
    if _REMOTE.get():
        return {k: v for k, v in (_SAID.get() or {}).items() if v}
    ai = os.environ.get("TR_AI") or ("" if _who_ai(_WHO.get()) else _CLIENT[0])
    return {k: v for k, v in (("X-TR-Person", os.environ.get("TR_PERSON", "").strip()), ("X-TR-AI", ai)) if v}


def _who_ai(agent: str) -> str:
    from .who import ai_name
    return ai_name(agent)


def http(method: str, path: str, body: dict | None = None, raw: bytes | None = None) -> Any:
    """One call to the Hive; JSON in (or the raw bytes of a file), JSON out."""
    headers = {} if raw is not None else {"Content-Type": "application/json"}
    if _token():
        headers["Authorization"] = f"Bearer {_token()}"
    if _WHO.get():
        headers["X-TR-Agent"] = _WHO.get()   # so the ledger names the agent on every change, not "api"
    headers.update({k: v if v.isascii() or _REMOTE.get() else Header(v, "utf-8").encode() for k, v in _identity().items()})
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(_hive() + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf8", "replace")
        try:
            detail = json.loads(text).get("detail")
        except (ValueError, AttributeError):
            detail = None
        if e.code == 404 and path.startswith("/api/tasks/"):
            ref = urllib.parse.unquote(path[len("/api/tasks/"):].split("/")[0].split("?")[0])
            raise WorkError(no_card(ref)) from None
        if not isinstance(detail, str):
            try:
                detail = json.loads(text).get("error")
            except (ValueError, AttributeError):
                detail = None
        # The words the Hive gave, not the URL: the query string holds the agent and the reason, which say nothing new.
        said = detail if isinstance(detail, str) else text[:400]
        raise WorkError(said if e.code in (403, 409, 422) else f"{e.code} {method} {path.split('?')[0]}: {said}") from None
    except (urllib.error.URLError, OSError) as e:
        raise WorkError(f"The Hive at {_hive()} is not answering ({getattr(e, 'reason', e)}). Nothing was changed.") from None


def _q(**kw: Any) -> str:
    kw = {k: v for k, v in kw.items() if v not in (None, "")}
    return "?" + urllib.parse.urlencode(kw) if kw else ""


def no_card(ref: str) -> str:
    """What to say when no card has this id: ids shorter than six characters are never looked up."""
    if len(ref) < 6:
        return f"no card {ref}: a short id needs 6 or more characters (the first 8 that the board shows work)"
    return f"no card starts with {ref}"


PERSONS = {"decide": "A decision is a person's: it waits in their inbox. Raise what you need with `evidence` (kind question, with options and recommended) "
                     "or give the card back with `release`.",
           "you": "A person step is a person's: it waits in their inbox. Say what you found with `evidence`."}


def persons(task: dict) -> str | None:
    """The refusal for a card only a person may close (a decision, a person step), else None."""
    meta = task.get("metadata") or {}
    if meta.get("kind") == "decide" or str(task.get("title", "")).startswith("DECIDE"):
        return PERSONS["decide"]
    return PERSONS["you"] if meta.get("kind") in ("you", "person") else None


MAX_ATTACH = 15 * 1024 * 1024   # task_files.MAX_BYTES


def _card(args: dict) -> str:
    c = str(args.get("card") or "").strip()
    if not c:
        raise WorkError("card is required")
    return urllib.parse.quote(c, safe="")


OPEN = ("in-progress", "needs-review", "todo")   # the order find lists open cards in


def _ask(args: dict) -> dict:
    """The choice a question brings, as the Hive takes it (task_decisions.person_card_problem): options and recommended."""
    if not args.get("options"):
        return {}
    return {"options": args["options"], "recommended": args.get("recommended")}


def lean(v: Any, top: bool = True) -> Any:
    """Drop what says nothing (None, "", [], {}) below the top level: fewer tokens for the model, the same facts. The top level
    is kept whole, because its keys are the tool's answer ({"task": null} means nothing is workable)."""
    if isinstance(v, dict):
        out = {k: lean(x, False) for k, x in v.items()}
        return out if top else {k: x for k, x in out.items() if x not in (None, "", [], {})}
    if isinstance(v, list):
        return [lean(x, False) for x in v]
    return v


# In the inbox an agent only needs to know what waits and why: the buttons are for the person.
_INBOX_DROP = ("choices", "choice_rec", "waited_seconds", "lenses", "suggestions", "trust_level")


def _row(t: dict) -> dict:
    m = t.get("metadata") or {}
    return {"id": t["id"][:8], "status": t.get("status"), "priority": t.get("priority"), "title": t.get("title"),
            "epic": m.get("epic"), "badge": m.get("badge"), "kind": m.get("kind"),
            "made_by": ((t.get("who") or {}).get("made") or {}).get("text"), "held_by": held_by(t),
            "shelved": bool(m.get("shelf")) or None, "blocked": bool(t.get("open_blockers") or m.get("waits_for_pr")) or None}


def held_by(t: dict) -> str | None:
    """Who holds a card in progress, in the Hive's words; also when nobody does or the lease ran out: then it is free to take."""
    h = (t.get("who") or {}).get("held")
    if h:
        if h.get("state") != "held":
            return h.get("text")
        agent, person = str(h.get("agent") or ""), str(h.get("person") or "")
        return agent if not person or person in agent else f"{agent} ({person})"       # the agent's own name, so it knows itself
    return (t.get("metadata") or {}).get("claimed_by") if t.get("status") == "in-progress" else None


def when(at: Any) -> str | None:
    """An epoch as words a model reads without arithmetic: '2026-12-21 18:44 UTC (in 2h 0m)'."""
    try:
        at = float(at)
    except (TypeError, ValueError):
        return None
    left = int(at - time.time())
    span = f"{abs(left) // 3600}h {abs(left) % 3600 // 60}m"
    stamp = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at))
    return f"{stamp} ({'in ' + span if left >= 0 else span + ' ago'})"


def brief(task: dict) -> dict:
    """The card as an agent needs it after a claim: the context pack already carries its text, so it is not sent twice."""
    m = task.get("metadata") or {}
    out = {"id": task.get("id"), "short": str(task.get("id") or "")[:8], "title": task.get("title"), "status": task.get("status"),
           "priority": task.get("priority"), "project": m.get("project"), "epic": m.get("epic"), "badge": m.get("badge"),
           "made_by": ((task.get("who") or {}).get("made") or {}).get("text"),
           "held_by": held_by(task), "lease_until": when(m.get("lease_expires")),
           "open_blockers": [b[:8] for b in task.get("open_blockers") or []], "branch": task.get("branch"),
           "waits_for_pr": [p["url"] for p in waits(m)]}
    return out


def board_names() -> list[str]:
    """The boards this token sees (archived ones left out)."""
    try:
        got = http("GET", "/api/boards")
    except WorkError:
        return []
    return [str(b.get("name")) for b in got.get("boards") or [] if b.get("name") and not b.get("archived")]


def unknown_board(project: str) -> str | None:
    """None when the board exists (or nothing is known), else what to say: the boards there are, and the likely one meant."""
    names = board_names()
    if not names or project in names:
        return None
    import difflib
    near = difflib.get_close_matches(project, names, n=1, cutoff=0.6)
    return (f"There is no board called {project}." + (f" Did you mean {near[0]}?" if near else "")
            + f" Your boards: {', '.join(sorted(names))}.")


def _boards() -> dict:
    """Where am I: the boards this token may see, with how many cards each holds."""
    got = http("GET", "/api/boards")
    rows = [{"name": b.get("name"), "title": b.get("title") if b.get("title") != b.get("name") else None, "cards": b.get("count")}
            for b in got.get("boards") or [] if not b.get("archived")]
    return {"boards": rows, "message": "Name one as project to look through it."}


def _find(args: dict) -> dict:
    project = str(args.get("project") or "").strip()
    if not project:
        return _boards()
    status = str(args.get("status") or "open")
    try:
        limit = max(1, min(200, int(args.get("limit") or 25)))
    except (TypeError, ValueError):
        raise WorkError("limit must be a number from 1 to 200") from None
    one = None if status == "all" else status
    # The Hive searches (q) and keeps to open cards itself, so only what matches comes over the wire.
    got = http("GET", "/api/tasks" + _q(project=project, status=one, q=str(args.get("text") or "").strip(), limit=10000))
    cards = got.get("results") or []
    for key in ("epic", "badge"):
        if args.get(key):
            cards = [t for t in cards if str((t.get("metadata") or {}).get(key) or "").lower() == str(args[key]).lower()]

    def rank(t: dict) -> tuple:
        st = t.get("status")
        try:
            pr = float(t.get("priority") or 999)
        except (TypeError, ValueError):
            pr = 999.0
        return (OPEN.index(st) if st in OPEN else len(OPEN), pr)

    cards.sort(key=rank)
    out = {"project": project, "count": len(cards), "cards": [_row(t) for t in cards[:limit]]}
    if len(cards) > limit:
        out["more"] = f"{len(cards) - limit} more: narrow with text, epic or badge, or raise limit"
    if not cards:
        out["message"] = unknown_board(project) or f"No card in {project} matches."
    return out


def _propose(args: dict) -> dict:
    project, title = str(args.get("project") or "").strip(), str(args.get("title") or "").strip()
    what, accept = str(args.get("what") or "").strip(), str(args.get("accept") or "").strip()
    missing = [k for k, v in (("project", project), ("title", title), ("what", what), ("accept", accept)) if not v]
    if missing:
        raise WorkError(f"{', '.join(missing)} required: a card a person cannot check is not a card")
    wrong = unknown_board(project)
    if wrong and "Did you mean" in wrong and not args.get("new_board"):
        raise WorkError(wrong + " Nothing was filed. To start a new board of that name, call again with new_board true.")
    alike: list[dict] = []
    if not args.get("not_a_duplicate") and not args.get("options"):   # a decision reads like the card it is about
        try:
            alike = http("POST", "/api/tasks/similar", {"title": title, "description": what}).get("similar") or []
        except WorkError:                                        # an older Hive does not know the question
            alike = []
    twins = [a for a in alike if a.get("close")]
    if twins:
        raise WorkError("Nothing was filed yet: these cards read like yours. " + "; ".join(
            f"{str(a['id'])[:8]} [{a['project']}] {a['title']} ({a['became']})" for a in twins)
            + ". Read them (context). If yours is the same work, add to that card instead; if it is not, call again with not_a_duplicate true.")
    parts = [f"**What.** {what}"]
    if str(args.get("do") or "").strip():
        parts.append(f"**Do.** {str(args['do']).strip()}")
    parts.append(f"**Accept.** {accept}")
    meta: dict[str, Any] = {"source": "work-mcp"}   # created_by: the Hive fills it from X-TR-Agent and the token's person
    options = args.get("options")
    if options:
        if not args.get("recommended"):
            raise WorkError("a decision needs recommended: the key of the option you would pick (a person still decides)")
        meta.update(kind="decide", badge="decision", options=options, recommended=args["recommended"])
    elif args.get("badge"):
        meta["badge"] = str(args["badge"])
    if args.get("blocked_by"):
        meta["blocked_by"] = [str(b) for b in args["blocked_by"]]
    try:
        priority = int(args["priority"]) if args.get("priority") is not None else (2 if options else 200)
    except (TypeError, ValueError):
        raise WorkError("priority must be a whole number (lower is more urgent)") from None
    task = http("POST", "/api/tasks", {"title": title, "description": "\n\n".join(parts), "priority": priority,
                                      "project": project, "metadata": meta})
    out = {"id": task.get("id"), "short": str(task.get("id", ""))[:8], "title": task.get("title"), "priority": priority,
           "kind": "decision (waits in a person's inbox)" if options else "card (todo)"}
    if wrong:
        out["note"] = f"{project} is a new board: this is its first card."
    if alike:
        out["reads_like"] = [f"{str(a['id'])[:8]} {a['title']} ({a['became']})" for a in alike[:3]]
    return out


def has_evidence(card: str) -> bool:
    got = http("GET", f"/api/tasks/{card}/comments")
    rows = got if isinstance(got, list) else (got.get("comments") or got.get("results") or [])
    return any(c.get("kind") == "evidence" for c in rows if isinstance(c, dict))


def not_yours(task: dict, agent: str, act: str) -> str:
    """Why an agent may not act on a card it does not hold, in words that say what to do instead."""
    m, st, short = task.get("metadata") or {}, task.get("status"), str(task.get("id") or "")[:8]
    if st == "in-progress" and m.get("claimed_by"):
        return f"{short} is held by {m['claimed_by']}, not {agent}: only its holder can {act} it."
    if st == "needs-review":
        return f"{short} is handed in (needs-review): a person accepts it or sends it back; there is nothing to {act}."
    if st in ("done", "rejected"):
        return f"{short} is {st}: there is nothing to {act}."
    return f"{short} is {st} and held by no one: claim it first (claim with card {short})."


def call_tool(name: str, args: dict) -> Any:
    _WHO.set(_agent(args))
    if _REMOTE.get() and name in LOCAL_ONLY:
        raise WorkError(f"{name} reads a file on the machine that runs the tools, so it is not offered over HTTP: "
                        "run `total-recall mcp --work` locally to attach files")
    if name == "find":
        return _find(args)
    if name == "ask_team":
        card = _card(args)
        board = str(args.get("board") or "").strip()
        if not board:
            return http("GET", "/api/request-boards")
        title, accept = str(args.get("title") or "").strip(), str(args.get("accept") or "").strip()
        if not title or not accept:
            raise WorkError("title and accept are required: say what you need and how both teams will know it is done")
        what = str(args.get("what") or "").strip()
        got = http("POST", f"/api/tasks/{card}/ask", {"board": board, "title": title,
                                                        "description": (what + "\n\n" if what else "") + "**Accept.** " + accept})
        req = got.get("request") or {}
        return {"request": brief(req) if req else None, "waiting": got.get("waiting"),
                "next": "Your card waits on it. Release it, or work on what does not need it; its delivery is noted on your card."}
    if name == "propose":
        return _propose(args)
    if name == "inbox":
        got = http("GET", "/api/inbox" + _q(project=args.get("project")))
        for item in got.get("items") or []:
            for k in _INBOX_DROP:
                item.pop(k, None)
        return got
    if name == "claim":
        project = str(args.get("project") or "").strip()
        if args.get("card"):
            got = http("POST", f"/api/tasks/{_card(args)}/claim" + _q(agent=_agent(args)))
            task = got["task"]
            pack = http("GET", f"/api/tasks/{task['id']}/context" + _q(budget=args.get("budget")))
            out = {"task": brief(task), "context": pack, "reminder": RULES}
            if task.get("open_blockers"):
                out["warning"] = "Cards that block it are still open: " + ", ".join(b[:8] for b in task["open_blockers"])
            elif out["task"]["waits_for_pr"]:
                out["warning"] = "It waits for a pull request that is not merged yet: " + ", ".join(out["task"]["waits_for_pr"])
            return out
        if not project:
            raise WorkError("project is required: say which backlog (or name a card)")
        if args.get("tier") and args["tier"] not in TIERS:
            raise WorkError(f"tier must be one of {', '.join(TIERS)}")
        got = http("POST", "/api/tasks/next" + _q(project=project, agent=_agent(args), tier=args.get("tier")))
        task = got.get("task")
        if not task:
            return {"task": None, "message": unknown_board(project) or f"Nothing workable in {project} for this tier."}
        pack = http("GET", f"/api/tasks/{task['id']}/context" + _q(budget=args.get("budget")))
        return {"task": brief(task), "context": pack, "reminder": RULES}
    if name == "context":
        return http("GET", f"/api/tasks/{_card(args)}/context" + _q(budget=args.get("budget")))
    if name == "evidence":
        kind = args.get("kind") or "evidence"
        if kind not in KINDS:
            raise WorkError(f"kind must be one of {', '.join(KINDS)}")
        text = str(args.get("text") or "").strip()
        if not text:
            raise WorkError("text is required")
        got = http("POST", f"/api/tasks/{_card(args)}/comments", {"body": text, "author": _agent(args), "kind": kind, **_ask(args)})
        try:   # progress on a card you hold renews its lease, so a long card is not taken from you mid-work
            hb = http("POST", f"/api/tasks/{_card(args)}/heartbeat" + _q(agent=_agent(args)))
            if isinstance(got, dict) and isinstance(hb, dict) and (hb.get("metadata") or {}).get("lease_expires"):
                got["lease_renewed_until"] = hb["metadata"]["lease_expires"]
                got["lease"] = when(hb["metadata"]["lease_expires"])
        except WorkError:
            pass   # not held by you (or not held at all): the comment stands, nothing else changes
        return got
    if name == "release":
        reason = str(args.get("reason") or "").strip()
        if not reason:
            raise WorkError("reason is required: say why you are giving the card back")
        ask = _ask(args)
        if args.get("question") and ask:
            ask["question"] = str(args["question"])
        try:
            return http("POST", f"/api/tasks/{_card(args)}/release" + _q(agent=_agent(args), reason=reason), ask or None)
        except WorkError as exc:
            if "not held" not in str(exc):
                raise
            raise WorkError(not_yours(http("GET", f"/api/tasks/{_card(args)}"), _agent(args), "give back")) from None
    if name == "done":
        card = _card(args)
        current = http("GET", f"/api/tasks/{card}")
        refusal = persons(current)
        if refusal:
            raise WorkError(refusal)
        text = str(args.get("evidence") or "").strip()
        if current.get("status") in ("needs-review", "done", "rejected"):
            # Handed in already: a second done must not write a second hand-in note. New evidence still lands.
            if text:
                http("POST", f"/api/tasks/{card}/comments", {"body": text, "author": _agent(args), "kind": "evidence"})
            return {"id": current.get("id"), "title": current.get("title"), "status": current.get("status"),
                    "message": f"Already {current.get('status')}: nothing handed in twice." + (" Your evidence was added." if text else "")}
        if not text and not has_evidence(card):
            raise WorkError("Done means proven: give evidence (what you ran, what it showed, and what is not proven), "
                            "or post it first with the evidence tool. Nothing was handed in.")
        if text:
            http("POST", f"/api/tasks/{card}/comments", {"body": text, "author": _agent(args), "kind": "evidence"})
        task = http("PATCH", f"/api/tasks/{card}", {"status": "needs-review"})
        out: dict[str, Any] = {"id": task.get("id"), "title": task.get("title"), "status": task.get("status"),
                               "closed_with_open_blockers": task.get("closed_with_open_blockers") or [],
                               "message": "Handed in for review: a person accepts it in their inbox, or it closes when its pull "
                                          "request merges."}
        if out["closed_with_open_blockers"]:
            out["warning"] = "Handed in while cards that block it are still open: say so on the card."
        if str(args.get("summary") or "").strip():
            h = http("POST", f"/api/tasks/{card}/handoff", {"summary": args["summary"], "files": args.get("files"), "checks": args.get("checks"),
                                                           "by": _agent(args)})
            out["hand_in"] = h
        else:
            out["hand_in"] = "no hand-in note (give summary, files and checks to leave one for the next session)"
        return out
    if name == "attach":
        card = _card(args)
        if args.get("data") is not None:
            import base64
            import binascii
            fname = os.path.basename(str(args.get("name") or "").strip())
            if not fname:
                raise WorkError("name is required with data: the file's name, e.g. shot.png. Nothing was attached.")
            try:
                data = base64.b64decode(str(args["data"]), validate=True)
            except (binascii.Error, ValueError):
                raise WorkError("data must be the file's bytes as base64. Nothing was attached.") from None
            if len(data) > MAX_ATTACH:
                raise WorkError(f"{fname} is {len(data) // (1024 * 1024)} MB: attachments are up to 15 MB. Nothing was attached.")
            got = http("POST", f"/api/tasks/{card}/attachments" + _q(name=fname, caption=args.get("caption"), by=_agent(args)), raw=data)
            return {"id": got.get("id"), "name": got.get("name"),
                    "markdown": f"![{args.get('caption') or got.get('name')}](/attachments/{got.get('id')})"}
        if _REMOTE.get():
            raise WorkError("over HTTP attach takes name and data (the bytes as base64), not a path: the server cannot read your files")
        path = os.path.expanduser(str(args.get("path") or "").strip())
        if not path:
            raise WorkError("path (a file on this machine) or name and data (base64) is required: the file to attach")
        try:
            size = os.path.getsize(path)
            if size > MAX_ATTACH:
                raise WorkError(f"{path} is {size // (1024 * 1024)} MB: attachments are up to 15 MB. Nothing was attached.")
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            raise WorkError(f"cannot read {path}: {e.strerror}. Nothing was attached.") from None
        got = http("POST", f"/api/tasks/{card}/attachments" + _q(name=os.path.basename(path), caption=args.get("caption"),
                                                                 by=_agent(args)), raw=data)
        return {"id": got.get("id"), "name": got.get("name"), "markdown": f"![{args.get('caption') or got.get('name')}](/attachments/{got.get('id')})"}
    raise WorkError(f"unknown tool {name}")


PROTOCOL = "2024-11-05"
SUPPORTED = ("2025-06-18", "2025-03-26", "2024-11-05")


def handle(msg: dict) -> dict | None:
    """One JSON-RPC 2.0 message in, the response out (None for a notification). Hand-rolled on purpose: the official `mcp`
    package changed its server API between 1.x and 2.x, and a handful of tools do not need it."""
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}

    def ok(result: Any) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def fail(code: int, text: str) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}

    if mid is None:  # a notification (initialized, cancelled): no answer
        return None
    if method == "initialize":
        asked = params.get("protocolVersion")
        if not _REMOTE.get():
            _CLIENT[0] = str((params.get("clientInfo") or {}).get("name") or "")[:60]
        return ok({"protocolVersion": asked if asked in SUPPORTED else PROTOCOL, "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "total-recall-work", "version": "0.1.0"},
                   "instructions": RULES})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": [t for t in TOOLS if not (_REMOTE.get() and t["name"] in LOCAL_ONLY)]})
    if method == "tools/call":
        name = params.get("name")
        if name not in TOOL_NAMES:
            return fail(-32602, f"unknown tool {name}")
        try:
            result = call_tool(name, params.get("arguments") or {})
        except WorkError as exc:
            return ok({"content": [{"type": "text", "text": str(exc)}], "isError": True})
        except Exception as exc:  # a tool must never take the server down
            return ok({"content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}], "isError": True})
        return ok({"content": [{"type": "text", "text": json.dumps(lean(result), indent=1)}], "isError": False})
    return fail(-32601, f"method not found: {method}")


MAX_BATCH = 50   # messages in one HTTP batch: each may call the Hive, so a batch is bounded


def handle_remote(msg: Any, base: str, token: str, agent: str = "", said: dict | None = None) -> Any:
    """One JSON-RPC message (or a batch) that arrived over HTTP: the tools call the Hive at base with the caller's token.
    agent is the caller's X-TR-Agent header: the name a tool call signs with when it does not give one. said holds its X-TR-Person
    and X-TR-AI headers, passed on as they came.
    Run it in a worker thread: the tools make blocking HTTP calls back to the Hive."""
    _CONN.set((base.rstrip("/"), token))
    _REMOTE.set(True)
    _CALLER.set(str(agent or "").strip()[:60])
    _SAID.set({k: str(v).strip()[:80] for k, v in (said or {}).items() if v})
    if isinstance(msg, list):
        if not msg or len(msg) > MAX_BATCH:
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": f"a batch holds 1 to {MAX_BATCH} messages"}}
        outs = [handle(m) if isinstance(m, dict) else {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
                for m in msg]
        return [o for o in outs if o is not None] or None
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    return handle(msg)


def serve(stdin: Any = None, stdout: Any = None) -> None:
    """The stdio transport: one JSON message per line in, one per line out."""
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            out: dict | None = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            out = handle(msg) if isinstance(msg, dict) else {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
        if out is not None:
            stdout.write(json.dumps(out) + "\n")
            stdout.flush()


def main(list_only: bool = False) -> None:
    if list_only:
        print("\n".join(TOOL_NAMES))
        return
    serve()
