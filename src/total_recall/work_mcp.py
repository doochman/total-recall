"""The work MCP: seven tools over the Hive's REST API, so any agent host can do the backlog loop without shell rules.

    total-recall mcp --work          stdio MCP server
    total-recall mcp --work --list   print the seven tool names and exit

Environment: HIVE (default http://127.0.0.1:8000), HIVE_TOKEN (sent as a Bearer token when set), TR_AGENT (the agent name;
every tool that writes also takes an ``agent`` argument).

There is deliberately no decide tool: agents never answer decisions (AGENTS.md). ``inbox`` shows what waits on a person.
``done`` hands a card in for review (status needs-review): a person accepts it in their inbox, or it closes when its pull request
merges. The tools are thin; the rules live in their descriptions because that is what the model reads.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

RULES = (
    "Rules: never take a decision (a decision card is answered by a person, never by you). Work to the card's Accept line and "
    "no further. Evidence says what is NOT proven as well as what is. Never merge; a person merges."
)
KINDS = ("evidence", "note", "question", "handover", "opinion")
TIERS = ("local", "capable", "frontier")

_STR = {"type": "string"}
_AGENT = {"type": "string", "description": "Agent name for this call (default: the TR_AGENT env var, else 'agent')."}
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
                       "handover (for the next agent) or opinion. Evidence must say what is NOT proven. " + RULES,
        "inputSchema": {"type": "object", "required": ["card", "text"], "properties": {
            "card": _CARD, "text": {**_STR, "description": "What you did, what it showed, what is not proven."},
            "kind": {**_STR, "enum": list(KINDS), "description": "Default evidence."}, "agent": _AGENT}},
    },
    {
        "name": "release",
        "description": "Give a card you hold back to the backlog (todo) with the reason; the reason is posted as a question for a "
                       "person. Use it when you are stuck, blocked on a decision, or out of budget. " + RULES,
        "inputSchema": {"type": "object", "required": ["card", "reason"], "properties": {
            "card": _CARD, "reason": _STR, "agent": _AGENT}},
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
        "name": "attach",
        "description": "Attach a file from this machine (a screenshot, a log, a document) to the card's timeline, with a caption. "
                       "Up to 15 MB. " + RULES,
        "inputSchema": {"type": "object", "required": ["card", "path"], "properties": {
            "card": _CARD, "path": {**_STR, "description": "The file's path on this machine."},
            "caption": {**_STR, "description": "What it shows."}, "agent": _AGENT}},
    },
]
TOOL_NAMES = [t["name"] for t in TOOLS]


class WorkError(Exception):
    """A Hive refusal or an unreachable Hive, said in words the model can act on."""


def _hive() -> str:
    return os.environ.get("HIVE", "http://127.0.0.1:8000").rstrip("/")


def _agent(args: dict) -> str:
    return str(args.get("agent") or os.environ.get("TR_AGENT") or "agent")


def http(method: str, path: str, body: dict | None = None, raw: bytes | None = None) -> Any:
    """One call to the Hive; JSON in (or the raw bytes of a file), JSON out."""
    headers = {} if raw is not None else {"Content-Type": "application/json"}
    if os.environ.get("HIVE_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['HIVE_TOKEN']}"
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
        raise WorkError(f"{e.code} {method} {path}: {detail if isinstance(detail, str) else text[:400]}") from None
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


PERSONS = {"decide": "A decision is a person's: it waits in their inbox. Raise what you need with `evidence` (kind question) "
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


def call_tool(name: str, args: dict) -> Any:
    if name == "inbox":
        return http("GET", "/api/inbox" + _q(project=args.get("project")))
    if name == "claim":
        project = str(args.get("project") or "").strip()
        if args.get("card"):
            got = http("POST", f"/api/tasks/{_card(args)}/claim" + _q(agent=_agent(args)))
            task = got["task"]
            pack = http("GET", f"/api/tasks/{task['id']}/context" + _q(budget=args.get("budget")))
            out = {"task": task, "context": pack, "reminder": RULES}
            if task.get("open_blockers"):
                out["warning"] = "Cards that block it are still open: " + ", ".join(b[:8] for b in task["open_blockers"])
            return out
        if not project:
            raise WorkError("project is required: say which backlog (or name a card)")
        if args.get("tier") and args["tier"] not in TIERS:
            raise WorkError(f"tier must be one of {', '.join(TIERS)}")
        got = http("POST", "/api/tasks/next" + _q(project=project, agent=_agent(args), tier=args.get("tier")))
        task = got.get("task")
        if not task:
            return {"task": None, "message": f"Nothing workable in {project} for this tier."}
        pack = http("GET", f"/api/tasks/{task['id']}/context" + _q(budget=args.get("budget")))
        return {"task": task, "context": pack, "reminder": RULES}
    if name == "context":
        return http("GET", f"/api/tasks/{_card(args)}/context" + _q(budget=args.get("budget")))
    if name == "evidence":
        kind = args.get("kind") or "evidence"
        if kind not in KINDS:
            raise WorkError(f"kind must be one of {', '.join(KINDS)}")
        text = str(args.get("text") or "").strip()
        if not text:
            raise WorkError("text is required")
        return http("POST", f"/api/tasks/{_card(args)}/comments", {"body": text, "author": _agent(args), "kind": kind})
    if name == "release":
        reason = str(args.get("reason") or "").strip()
        if not reason:
            raise WorkError("reason is required: say why you are giving the card back")
        return http("POST", f"/api/tasks/{_card(args)}/release" + _q(agent=_agent(args), reason=reason))
    if name == "done":
        card = _card(args)
        refusal = persons(http("GET", f"/api/tasks/{card}"))
        if refusal:
            raise WorkError(refusal)
        text = str(args.get("evidence") or "").strip()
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
        path = os.path.expanduser(str(args.get("path") or "").strip())
        if not path:
            raise WorkError("path is required: the file to attach")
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
    package changed its server API between 1.x and 2.x, and seven tools do not need it."""
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}

    def ok(result: Any) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def fail(code: int, text: str) -> dict:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": text}}

    if mid is None:  # a notification (initialized, cancelled): no answer
        return None
    if method == "initialize":
        asked = params.get("protocolVersion")
        return ok({"protocolVersion": asked if asked in SUPPORTED else PROTOCOL, "capabilities": {"tools": {"listChanged": False}},
                   "serverInfo": {"name": "total-recall-work", "version": "0.1.0"},
                   "instructions": RULES})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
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
        return ok({"content": [{"type": "text", "text": json.dumps(result, indent=2)}], "isError": False})
    return fail(-32601, f"method not found: {method}")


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
