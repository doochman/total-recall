#!/usr/bin/env python3
"""The docs on the website, made from the repository so they never drift from it.

    python scripts/build_site_docs.py openapi            write docs/openapi.json from the code, and docs/api-examples.json from
                                                         running every worked example against a demo Hive (commit both)
    python scripts/build_site_docs.py openapi --check    exit 1 when docs/openapi.json is not what the code says
    python scripts/build_site_docs.py site <out>         write <out>/docs/: the guides, the route reference, search, openapi.json;
                                                         and <out>/404.html, sitemap.xml, robots.txt

The guides are docs/*.md rendered as pages (needs `pip install markdown`). The route reference is drawn from docs/openapi.json,
so building the site needs no server. Links between published guides stay on the site; anything else goes to GitHub.
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "docs" / "openapi.json"
REPO = "https://github.com/doochman/total-recall"
SITE = "https://doochman.github.io/total-recall"

# (group, [(file in docs/, page name, title)]): the order of the sidebar. Internal notes are not published.
PAGES = [
    ("Start", [("GUIDE.md", "guide", "The guide"), ("JOINING.md", "joining", "Joining a squad")]),
    ("For a team", [("TEAMS.md", "teams", "Teams"), ("HOSTING.md", "hosting", "Hosting"),
                    ("SHARING-THE-BOARD.md", "sharing", "Sharing the board"),
                    ("MANY-TEAMS.md", "many-teams", "Many teams"), ("NOTIFY.md", "notify", "Slack, Teams, Discord"),
                    ("TRELLO.md", "trello", "Trello"), ("NIGHT-SHIFT.md", "night-shift", "The night shift")]),
    ("Build on it", [("API.md", "api", "The API guide"), (None, "reference", "Every route"), ("WORK-MCP.md", "work-mcp", "The work MCP"),
                     ("WEBHOOKS.md", "webhooks", "Webhooks"), ("HARNESS.md", "harness", "The work loop")]),
    ("How it is built", [("ARCHITECTURE.md", "architecture", "Architecture"), ("SECURITY-MODEL.md", "security", "Security model"),
                         ("telemetry.md", "telemetry", "Telemetry: none")]),
]
PUBLISHED = {src: name for _, pages in PAGES for src, name, _ in pages if src}
TITLES = {src: title for _, pages in PAGES for src, _, title in pages if src}

# The reference's groups, in reading order: the first rule a path matches wins.
GROUPS = [
    ("Cards", "File, read, change and comment on cards.",
     r"^/api/tasks$|^/api/tasks/\{task_id\}$|/comments$|/attachments$|^/api/attachments/|^/api/tasks/(draft|reorder)$|/join(/undo)?$"),
    ("Working a card", "What an agent does: take a card on a lease, read its context, keep it, give it back, hand it in.",
     r"/(next|claim|heartbeat|release|handoff|context)$|^/api/tasks/next$"),
    ("People's choices", "Decisions and a person's choices on a card: what waits on people, and the answers.",
     r"/(act|decide|unshelve)$|^/api/(inbox|groom|shelf)$"),
    ("Many teams", "Teams, requests between teams' boards, and the portfolio of every board you see.",
     r"^/api/(teams|portfolio|request-boards)|/ask$"),
    ("A board's webhooks", "Webhooks a board's creator, an admin or its team's lead sets up on the board, delivered by the Hive.",
     r"^/api/boards/[^/]+/webhooks"),
    ("Agents over MCP", "The work tools for agent hosts, over Streamable HTTP.", r"^/mcp/"),
    ("Boards and people", "Boards, their links, who may open them, and roles.", r"^/api/(boards|projects|links|roles|people)"),
    ("Following changes", "The ledger, the live stream, and views of a whole board.",
     r"^/api/(news|events|stream|export|insights|leaderboard|pilot|prs|ladder|lint|schema)"),
    ("Runs and timers", "Timed runs and what runners tried.", r"^/api/(clock|timers|attempts)"),
    ("Server", "Health and the server's own state.", r"^/health|^/api/(server|nightshift)"),
    ("Memory (older)", "The memory library Total Recall started as. Not needed for the backlog.", r"."),
]


# ── The OpenAPI document ─────────────────────────────────────────────────────────────────────────────────────────────

def spec_from_code() -> dict:
    sys.path.insert(0, str(ROOT / "src"))
    import warnings

    from fastapi.testclient import TestClient

    from total_recall.hive_server import make_hive_app
    with tempfile.TemporaryDirectory() as d, warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with TestClient(make_hive_app(os.path.join(d, "spec.db"))) as client:   # the lifespan closes the store and its thread
            spec = client.app.openapi()
    spec["info"].pop("version", None)   # the file changes with the API, not with every release
    spec["tags"] = [{"name": g, "description": d} for g, d, _ in GROUPS]
    for path, ops in spec["paths"].items():
        group = next(g for g, _, rx in GROUPS if re.search(rx, path))
        for op in ops.values():
            op["tags"] = [group]
    return spec


# ── Worked examples: each one is run against a demo Hive, and what came back is what the reference shows ──────────────────
#
# (method, path, query, body). {card} is a card filed by the POST /api/tasks example, {decision} a decision on the demo board,
# {board} the board the POST /api/boards example made. Order matters: they run top to bottom, like a session would.
AGENT = "my-agent"
EXAMPLES = [
    ("GET", "/health", None, None),
    ("GET", "/api/boards", None, None),
    ("GET", "/api/tasks", {"status": "open", "project": "web-app", "limit": 2}, None),
    ("GET", "/api/inbox", {"project": "web-app"}, None),
    ("POST", "/api/tasks", None, {
        "title": "Check the import size before the upload starts", "project": "web-app", "priority": 30,
        "description": "**What.** Refuse a file over the limit in the browser, before any byte is sent.\n\n"
                       "**Accept.** A 60 MB file is refused at once, with the limit in the message.",
        "metadata": {"epic": "I", "model_tier": "capable"}}),
    ("GET", "/api/tasks/{card}", None, None),
    ("PATCH", "/api/tasks/{card}", None, {"priority": 25, "metadata": {"badge": "quick-win"}}),
    ("POST", "/api/tasks/{card}/claim", {"agent": AGENT, "lease_seconds": 1800}, None),
    ("POST", "/api/tasks/{card}/heartbeat", {"agent": AGENT, "lease_seconds": 1800}, None),
    ("GET", "/api/tasks/{card}/context", {"budget": 1200}, None),
    ("POST", "/api/tasks/{card}/comments", None, {
        "author": AGENT, "kind": "evidence",
        "body": "Size checked in the browser; test_import_limit.py passes (3 cases). Not proven: Safari on iOS."}),
    ("GET", "/api/tasks/{card}/comments", None, None),
    ("POST", "/api/tasks/{card}/release", {"agent": AGENT, "reason": "Out of time; the browser check is done, the server check is not."}, None),
    ("POST", "/api/tasks/next", {"project": "web-app", "agent": AGENT, "lease_seconds": 1800}, None),
    ("POST", "/api/tasks/{decision}/decide", None, {"choice": "a", "text": "Stream it; keep the size check too.", "by": "Maya Chen"}),
    ("POST", "/api/events", None, {"kind": "ci.build_failed", "card": "{card}", "actor": "ci",
                                   "data": {"job": "web-app/main", "url": "https://ci.example.com/run/812"}}),
    ("GET", "/api/events", {"card": "{card}", "limit": 3}, None),
    ("POST", "/api/boards", None, {"title": "Mobile app", "name": "mobile-app", "description": "The iOS and Android apps."}),
    ("PATCH", "/api/boards/{board}", None, {"description": "The iOS and Android apps, and their release train."}),
    ("GET", "/api/boards/{board}/access", None, None),
    ("GET", "/api/roles", None, None),
    ("GET", "/api/groom", {"project": "web-app", "limit": 2}, None),
]
EXAMPLES_FILE = ROOT / "docs" / "api-examples.json"
_UUID = re.compile(r"\b(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{32})\b")


def _fake(real: str, n: int) -> str:
    return f"{n:08x}-7c1e-4b2a-9d3f-5e6a7b8c9d0e" if "-" in real else f"{n:08x}7c1e4b2a9d3f5e6a7b8c9d0e"


def shape(value):
    """The keys of a response, all the way down: what a test compares, since ids, counts and times move."""
    if isinstance(value, dict):
        return {k: shape(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [shape(v) for v in value if isinstance(v, dict)][:1]
    return type(value).__name__ if value is not None else None


def _tidy(value, ids: dict):
    """A response as the page shows it: ids and times fixed so the file only changes when the API does, long lists cut."""
    if isinstance(value, dict):
        return {k: _tidy(v, ids) for k, v in value.items()}
    if isinstance(value, list):
        if len(value) > 3 and all(isinstance(v, dict) for v in value):
            return [_tidy(v, ids) for v in value[:2]] + [f"… {len(value) - 2} more"]
        return [_tidy(v, ids) for v in value]
    if isinstance(value, float) and 1.5e9 < value < 2.5e9:
        return 1797840000.0
    if isinstance(value, str):
        value = _UUID.sub(lambda m: ids.setdefault(m.group(0), _fake(m.group(0), len(ids) + 1)), value)
        value = re.sub(r"20\d\d-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)?", "2026-12-21T09:00:00Z", value)
        value = re.sub(r"\b\d+(\.\d+)? (seconds?|minutes?|min|hours?|days?) ago\b", "just now", value)
        return value if len(value) <= 220 else value[:220] + " …"
    return value


def examples_from_code() -> dict:
    """Seed the demo board, run every example in order, and keep what each one sent and got back."""
    sys.path.insert(0, str(ROOT / "src"))
    import warnings

    from fastapi.testclient import TestClient

    from total_recall import demo
    from total_recall.hive_server import make_hive_app
    out, ids, refs = {}, {}, {}
    with tempfile.TemporaryDirectory() as d, warnings.catch_warnings():
        warnings.simplefilter("ignore")
        db = os.path.join(d, "examples.db")
        demo.seed(db)
        with TestClient(make_hive_app(db)) as h:
            tasks = h.get("/api/tasks", params={"status": "all", "limit": 200}).json()
            tasks = tasks["results"]
            refs["decision"] = next(t["id"] for t in tasks if (t.get("metadata") or {}).get("kind") == "decide"
                                    and "imports" in t["title"].lower())
            def fill(v):
                text = json.dumps(v).replace("{card}", refs.get("card", "")).replace("{board}", refs.get("board", ""))
                return json.loads(text.replace("{decision}", refs["decision"]))
            for method, path, query, body in EXAMPLES:
                r = h.request(method, fill(path), params=fill(query) if query else None, json=fill(body) if body is not None else None)
                if r.status_code >= 400:
                    raise RuntimeError(f"example {method} {path} answered {r.status_code}: {r.text[:300]}")
                got = r.json()
                if (method, path) == ("POST", "/api/tasks"):
                    refs["card"] = got.get("task_id") or got.get("id")
                if (method, path) == ("POST", "/api/boards"):
                    refs["board"] = (got.get("board") or got).get("name", "mobile-app")
                route = path.replace("{card}", "{task_id}").replace("{decision}", "{task_id}").replace("{board}", "{name}")
                out[f"{method} {route}"] = {"path": path, "query": query, "body": body, "status": r.status_code, "response": _tidy(got, ids)}
    return out


def dump(spec: dict) -> str:
    return json.dumps(spec, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


# ── Pages ────────────────────────────────────────────────────────────────────────────────────────────────────────────

CSS = """
:root{--ink:#faf9ff;--ink-2:#fff;--ink-3:#f1effb;--line:#e2dff2;--text:#1b1a22;--muted:#5f5c74;--soft:#3b3950;--violet:#5a5aff;
--lilac:#6d4fe0;--mint:#15803d;--amber:#b45309;--rose:#be123c;--code:#15131f;color-scheme:light}
@media (prefers-color-scheme:dark){:root{--ink:#15131f;--ink-2:#1d1a2b;--ink-3:#272339;--line:#34304a;--text:#ecebf5;--muted:#a9a6bf;
--soft:#cfcde0;--lilac:#a78bfa;--mint:#4ade80;--amber:#fbbf24;--rose:#fb7185;--code:#0d0b14;color-scheme:dark}}
*{box-sizing:border-box}html{scroll-behavior:smooth;scroll-padding-top:76px}
body{margin:0;background:var(--ink);color:var(--text);font:16.5px/1.65 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;-webkit-font-smoothing:antialiased}
a{color:var(--lilac);text-decoration:none}a:hover{text-decoration:underline}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.86em}
nav.top{position:sticky;top:0;z-index:5;backdrop-filter:saturate(1.4) blur(12px);background:color-mix(in srgb,var(--ink) 82%,transparent);border-bottom:1px solid var(--line)}
nav.top .in{max-width:1280px;margin:0 auto;padding:0 24px;display:flex;align-items:center;gap:20px;height:62px}
nav.top .brand{display:flex;align-items:center;gap:10px;font-weight:700;color:var(--text)}nav.top .brand img{width:28px;height:28px;border-radius:8px}
nav.top .links{display:flex;gap:18px;margin-left:auto;font-size:.95rem}nav.top .links a{color:var(--soft)}
.layout{max-width:1280px;margin:0 auto;padding:28px 24px 80px;display:grid;grid-template-columns:230px minmax(0,1fr) 200px;gap:40px}
aside.side{position:sticky;top:86px;align-self:start;max-height:calc(100vh - 100px);overflow:auto;font-size:.93rem}
aside.side h4{margin:18px 0 6px;font-size:.72rem;letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
aside.side a{display:block;padding:4px 10px;border-radius:8px;color:var(--soft)}aside.side a.on{background:var(--ink-3);color:var(--text);font-weight:650}
aside.toc{position:sticky;top:86px;align-self:start;font-size:.85rem;max-height:calc(100vh - 100px);overflow:auto}
aside.toc b{display:block;color:var(--muted);font-size:.72rem;letter-spacing:.12em;text-transform:uppercase;margin-bottom:6px}
aside.toc a{display:block;color:var(--muted);padding:3px 0}
main{min-width:0}main h1{font-size:2.1rem;line-height:1.2;letter-spacing:-.02em;margin:.2em 0 .5em}
main h2{font-size:1.4rem;margin:2em 0 .5em;letter-spacing:-.01em}main h3{font-size:1.1rem;margin:1.6em 0 .4em}
main .headerlink{opacity:0;margin-left:.3em;color:var(--muted)}main :is(h2,h3):hover .headerlink{opacity:1}
main pre{background:var(--code);color:#ecebf5;padding:14px 16px;border-radius:12px;overflow:auto;line-height:1.5}
main :not(pre)>code{background:var(--ink-3);padding:.1em .35em;border-radius:6px}
main table{border-collapse:collapse;width:100%;margin:1em 0;font-size:.93rem;display:block;overflow-x:auto}
main th,main td{border-bottom:1px solid var(--line);padding:8px 10px;text-align:left;vertical-align:top}main th{color:var(--muted);font-weight:650}
main blockquote{margin:1em 0;padding:.2em 1em;border-left:3px solid var(--lilac);color:var(--soft)}
main img{max-width:100%;height:auto;border-radius:10px}
main table:not(:has(>thead)){display:table}main table:not(:has(>thead))>tbody>tr>td{border:0;padding:0 14px 0 0}
main table:not(:has(>thead)) td>p:first-child{margin-top:0}
.edit{margin-top:3em;font-size:.88rem;color:var(--muted)}
.op{border:1px solid var(--line);border-radius:14px;background:var(--ink-2);padding:16px 18px;margin:12px 0}
.op h3{margin:0;font-size:1rem;display:flex;gap:10px;align-items:center;flex-wrap:wrap;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.m{font-size:.72rem;font-weight:800;letter-spacing:.06em;padding:3px 8px;border-radius:6px;color:#fff;font-family:ui-sans-serif,system-ui,sans-serif}
.m.get{background:#2563eb}.m.post{background:#15803d}.m.patch{background:#b45309}.m.put{background:#7c3aed}.m.delete{background:#be123c}
.op p{margin:.5em 0}.op details{margin-top:.4em}.op summary{cursor:pointer;color:var(--muted);font-size:.9rem}
.filter{width:100%;padding:10px 14px;border-radius:999px;border:1px solid var(--line);background:var(--ink-2);color:var(--text);font:inherit;margin:8px 0 6px}
.muted{color:var(--muted)}
details.nav-m{display:none}
.skip{position:absolute;left:-999px}.skip:focus{left:12px;top:12px;z-index:9;background:var(--ink-2);padding:8px 12px;border-radius:8px}
.lede{font-size:1.08rem;color:var(--soft)}
nav.top .search{position:relative;flex:1;max-width:380px;margin-left:12px}
nav.top .search input{width:100%;padding:8px 34px 8px 14px;border-radius:999px;border:1px solid var(--line);background:var(--ink-2);color:var(--text);font:inherit;font-size:.92rem}
nav.top .search kbd{position:absolute;right:10px;top:50%;transform:translateY(-50%);font-size:.75rem;color:var(--muted);border:1px solid var(--line);border-radius:5px;padding:0 6px}
.qr{position:absolute;top:calc(100% + 6px);left:0;right:0;min-width:320px;max-height:70vh;overflow:auto;background:var(--ink-2);border:1px solid var(--line);border-radius:14px;box-shadow:0 18px 50px rgba(0,0,0,.28);padding:6px;z-index:9}
.qr a{display:grid;grid-template-columns:1fr auto;gap:2px 10px;padding:9px 12px;border-radius:10px;color:var(--text)}
.qr a:hover,.qr a[aria-selected=true]{background:var(--ink-3);text-decoration:none}
.qr a b{font-weight:650;font-size:.93rem}.qr a small{color:var(--muted);font-size:.78rem;align-self:center}
.qr a span{grid-column:1/-1;color:var(--muted);font-size:.83rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.qr .none{margin:8px 12px;color:var(--muted)}
.copy{font:600 .75rem ui-sans-serif,system-ui,sans-serif;padding:4px 12px;border-radius:999px;border:1px solid var(--line);background:var(--ink-2);color:var(--soft);cursor:pointer}
.copy:hover{border-color:var(--lilac);color:var(--text)}
.prebar{display:flex;justify-content:flex-end;background:var(--code);border-radius:12px 12px 0 0;padding:6px 8px 0;margin-top:1em}
.prebar .copy{background:transparent;border-color:#3a3550;color:#cfcde0}.prebar+pre{margin-top:0;border-top-left-radius:0;border-top-right-radius:0;padding-top:4px}
.tabbar .copy{margin-left:auto;align-self:center;margin-bottom:4px}
.tabs{margin:.8em 0}.tabbar{display:flex;gap:4px;margin-bottom:-1px}
.tabbar button{font:600 .8rem ui-sans-serif,system-ui,sans-serif;padding:6px 12px;border:1px solid var(--line);border-bottom:0;border-radius:10px 10px 0 0;background:var(--ink-3);color:var(--muted);cursor:pointer}
.tabbar button[aria-selected=true]{background:var(--code);color:#ecebf5;border-color:var(--code)}
.tabs pre{margin-top:0;border-top-left-radius:0}
.hivebar{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;border:1px dashed var(--line);border-radius:14px;padding:12px 16px;margin:1em 0 .5em}
.hivebar label{flex:1 1 260px;font-size:.92rem}.hivebar input{flex:1 1 260px;padding:8px 12px;border-radius:10px;border:1px solid var(--line);background:var(--ink-2);color:var(--text);font:.9rem ui-monospace,SFMono-Regular,Menlo,monospace}
ol.flow{padding-left:1.3em}ol.flow li{margin:.25em 0}ol.flow code{color:var(--muted);font-size:.8em;margin-left:.4em}
.op h3 a.perma{display:flex;gap:10px;align-items:center;color:var(--text);min-width:0}.op h3 a.perma:hover .path{text-decoration:underline}
.op .path{overflow-wrap:anywhere}.op.has-ex{border-color:color-mix(in srgb,var(--lilac) 40%,var(--line))}
.exb{font:600 .7rem ui-sans-serif,system-ui,sans-serif;letter-spacing:.04em;color:var(--lilac);border:1px solid color-mix(in srgb,var(--lilac) 45%,transparent);border-radius:999px;padding:1px 8px}
.resp pre{max-height:360px}.st{font:700 .72rem ui-sans-serif,system-ui,sans-serif;color:var(--mint);margin-left:4px}
.op:target{outline:2px solid var(--lilac);outline-offset:2px}
.prevnext{display:flex;justify-content:space-between;gap:16px;margin-top:3em}
.pn{flex:1;max-width:48%;border:1px solid var(--line);border-radius:14px;padding:12px 16px;color:var(--text)}.pn:hover{border-color:var(--lilac);text-decoration:none}
.pn small{display:block;color:var(--muted);font-size:.78rem}.pn.nx{text-align:right;margin-left:auto}
@media (max-width:1100px){.layout{grid-template-columns:210px minmax(0,1fr)}aside.toc{display:none}}
@media (max-width:760px){.layout{grid-template-columns:minmax(0,1fr);gap:16px;padding-top:12px}aside.side{display:none}
details.nav-m{display:block;border:1px solid var(--line);border-radius:12px;padding:8px 12px;background:var(--ink-2)}
main table:not(:has(>thead))>tbody>tr>td{display:block;width:auto!important;padding:0}
main table:not(:has(>thead)) td img{max-width:260px;display:block;margin:0 auto 12px}
details.nav-m summary{font-weight:650;cursor:pointer}details.nav-m a{display:block;padding:6px 0}nav.top .links a:not(.keep){display:none}main h1{font-size:1.7rem}
nav.top .search kbd{display:none}nav.top .in{gap:10px}nav.top .brand span{display:none}.qr{position:fixed;left:12px;right:12px;top:66px;min-width:0}}
"""


def rewrite_links(text: str) -> str:
    """Links between published guides stay on the site; other repository files go to GitHub; pictures come from ../img."""
    def fix(m: re.Match) -> str:
        label, target = m.group(1), m.group(2).strip()
        if re.match(r"^[a-z]+:|^#|^mailto:", target):
            return m.group(0)
        path, _, frag = target.partition("#")
        frag = "#" + frag if frag else ""
        base = os.path.basename(path)
        if path.startswith(("img/", "../docs/img/", "docs/img/")):
            return f"[{label}](../img/{base})"
        if base in PUBLISHED and not path.startswith(("..", "/")) or path in (f"docs/{base}",) and base in PUBLISHED:
            if label.strip() == base:
                label = TITLES[base]
            return f"[{label}]({PUBLISHED[base]}.html{frag})"
        clean = os.path.normpath(os.path.join("docs", path)) if not path.startswith("/") else path.lstrip("/")
        kind = "tree" if clean.endswith("/") or "." not in os.path.basename(clean) else "blob"
        return f"[{label}]({REPO}/{kind}/main/{clean}{frag})"
    return re.sub(r"(?<!!)\[([^\]]*)\]\(([^)\s]+)\)", fix, text)


def render(md_text: str) -> tuple[str, str, list[tuple[str, str]]]:
    import markdown
    md = markdown.Markdown(extensions=["fenced_code", "tables", "toc", "sane_lists", "attr_list", "md_in_html"],
                           extension_configs={"toc": {"permalink": "#", "toc_depth": "2-3"}})
    # GitHub renders Markdown inside a side-by-side <table> layout; here each cell has to ask for it.
    text = re.sub(r"<(table|tr|td)(?![^>]*markdown=)", r'<\1 markdown="block"', rewrite_links(md_text))
    text = re.sub(r"!\[([^\]]*)\]\((?:\.\./)?(?:docs/)?img/([^)]+)\)", r"![\1](../img/\2)", text)
    body = re.sub(r'src="(?:\.\./)?(?:docs/)?img/', 'src="../img/', md.convert(text))
    title = next((t["name"] for t in md.toc_tokens), "Total Recall")
    toc = [(c["id"], html.unescape(c["name"])) for t in md.toc_tokens for c in t.get("children", [])]
    return body, html.unescape(title), toc


def inline(text: str) -> str:
    """A route's docstring, escaped, with its **bold** and `code` kept."""
    out = html.escape(text)
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    out = re.sub(r"``([^`]+)``", r"<code>\1</code>", out)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", out)


def schema_fields(spec: dict, schema: dict) -> list[tuple[str, str, bool, str]]:
    if "$ref" in schema:
        schema = spec["components"]["schemas"][schema["$ref"].split("/")[-1]]
    req = set(schema.get("required") or [])
    out = []
    for name, f in (schema.get("properties") or {}).items():
        t = f.get("type") or " or ".join(x.get("type", "?") for x in f.get("anyOf", []) if x.get("type") != "null") or "object"
        out.append((name, t, name in req, f.get("description") or ""))
    return out


def op_id(method: str, path: str) -> str:
    return f"{method}-{re.sub(r'[^a-z0-9]+', '-', path.lower()).strip('-')}"


# ── Code in three languages, from one example ───────────────────────────────────────────────────────────────────────

VARS = {"{card}": ("$CARD", "{card}", "${card}"), "{decision}": ("$DECISION", "{decision}", "${decision}"),
        "{board}": ("mobile-app", "mobile-app", "mobile-app"), "{task_id}": ("$CARD", "{card}", "${card}")}


def _url(path: str, query: dict | None, lang: int) -> str:
    for k, v in VARS.items():
        path = path.replace(k, v[lang])
    if lang == 0 and query:
        from urllib.parse import urlencode
        q = urlencode({k: (VARS[v][0] if v in VARS else v) for k, v in query.items()}, safe="$")
        return f"{path}?{q}"
    if lang == 2 and query:
        from urllib.parse import urlencode
        return f"{path}?{urlencode({k: (VARS[v][2] if v in VARS else v) for k, v in query.items()}, safe='${}')}"
    return path


def _body(body, lang: int) -> str:
    text = json.dumps(body, indent=2, ensure_ascii=False)
    if lang == 0:
        text = text.replace("'", "'\\''")                 # inside the shell's single quotes
    for k, v in VARS.items():
        if lang == 0:
            text = text.replace(f'"{k}"', f'"\'"{v[0]}"\'"' if v[0].startswith("$") else f'"{v[0]}"')   # leave the quotes so $CARD expands
        else:
            text = text.replace(f'"{k}"', v[1].strip("{}") if v[1].startswith("{") else f'"{v[1]}"')
    return text


def code_for(method: str, path: str, query, body) -> list[tuple[str, str]]:
    """curl, Python (requests) and JavaScript (fetch) for one call; HIVE, TOKEN and the ids are set once, in Before you start."""
    m = method.upper()
    curl = f'curl -s -X {m} "$HIVE{_url(path, query, 0)}" \\\n  -H "Authorization: Bearer $TOKEN" \\\n  -H "X-TR-Agent: {AGENT}"'
    if body is not None:
        curl += f" \\\n  -H \"Content-Type: application/json\" \\\n  -d '{_body(body, 0)}'"
    args = [f'f"{{HIVE}}{_url(path, None, 1)}"']
    if query:
        args.append("params=" + json.dumps({k: (v if v not in VARS else "__" + v.strip("{}")) for k, v in query.items()},
                                           ensure_ascii=False).replace('"__card"', "card").replace('"__decision"', "decision"))
    if body is not None:
        args.append("json=" + _body(body, 1).replace("true", "True").replace("false", "False").replace("null", "None"))
    call = f"r = hive.{method.lower()}({', '.join(args)})"
    if len(call) > 88 or "\n" in call:
        call = f"r = hive.{method.lower()}(\n" + "".join("    " + a.replace("\n", "\n    ") + ",\n" for a in args) + ")"
    py = f"{call}\nr.raise_for_status()\nprint(r.json())"
    opts = [f'method: "{m}"', "headers"]
    if body is not None:
        opts.append("body: JSON.stringify(" + _body(body, 2) + ")")
    js = f"const r = await fetch(`${{HIVE}}{_url(path, query, 2)}`, {{ {', '.join(opts)} }});"
    if len(js) > 88 or "\n" in js:
        js = f"const r = await fetch(`${{HIVE}}{_url(path, query, 2)}`, {{\n" + "".join("  " + o.replace("\n", "\n  ") + ",\n" for o in opts) + "});"
    js += "\nconsole.log(await r.json());"
    return [("curl", curl), ("Python", py), ("JavaScript", js)]


def tabs(snippets: list[tuple[str, str]]) -> str:
    btns = "".join(f'<button type="button" role="tab" data-lang="{n}">{n}</button>' for n, _ in snippets)
    panes = "".join(f'<pre data-lang="{n}"><code>{html.escape(c)}</code></pre>' for n, c in snippets)
    return f'<div class="tabs"><div class="tabbar" role="tablist">{btns}</div>{panes}</div>'


SETUP = [
    ("curl", '# Your Hive, and a token (the board: Settings › You › Connect your agent)\n'
             'export HIVE="http://127.0.0.1:8000"\nexport TOKEN="…"\n'
             '# A card\'s id (8 characters are enough), and a decision\'s for /decide\n'
             'export CARD="…" DECISION="…"'),
    ("Python", 'import requests   # pip install requests\n\nHIVE = "http://127.0.0.1:8000"\nTOKEN = "…"\n'
               'hive = requests.Session()\nhive.headers.update({"Authorization": f"Bearer {TOKEN}", "X-TR-Agent": "' + AGENT + '"})\n\n'
               'card, decision = "…", "…"   # a card\'s id (8 characters are enough), a decision\'s'),
    ("JavaScript", 'const HIVE = "http://127.0.0.1:8000";\nconst TOKEN = "…";\nconst headers = {\n'
                   '  Authorization: `Bearer ${TOKEN}`,\n  "X-TR-Agent": "' + AGENT + '",\n  "Content-Type": "application/json",\n};\n\n'
                   'const card = "…", decision = "…";   // a card\'s id (8 characters are enough), a decision\'s'),
]


def reference(spec: dict, examples: dict) -> tuple[str, list[tuple[str, str]]]:
    by_group: dict[str, list] = {g: [] for g, _, _ in GROUPS}
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            by_group[(op.get("tags") or ["Memory (older)"])[0]].append((path, method, op))
    total = sum(len(v) for v in by_group.values())
    flow = [("POST", "/api/tasks", "File a card"), ("POST", "/api/tasks/{task_id}/claim", "claim it on a lease"),
            ("GET", "/api/tasks/{task_id}/context", "read what to know first"), ("POST", "/api/tasks/{task_id}/comments", "post evidence"),
            ("POST", "/api/tasks/{task_id}/release", "give it back, or hand it in"), ("GET", "/api/inbox", "see what waits on people")]
    steps = "".join(f'<li><a href="#{op_id(m.lower(), p)}">{t}</a> <code>{m} {html.escape(p)}</code></li>' for m, p, t in flow)
    parts = ['<h1 id="top">Every route</h1>',
             f'<p class="lede">All {total} operations of the Hive\'s API. The {len(examples)} you will use most come with a worked '
             'example in curl, Python and JavaScript, and the answer a real Hive gave to it (the demo board, run on every build).</p>',
             '<div class="hivebar"><label for="hive-url"><b>Your Hive</b> <span class="muted">puts its address in every example on '
             'these pages; it stays in this browser</span></label><input id="hive-url" type="url" inputmode="url" spellcheck="false" '
             'placeholder="http://127.0.0.1:8000" autocomplete="off"></div>',
             '<h2 id="before-you-start">Before you start</h2>',
             '<p>Every call sends a token: <code>Authorization: Bearer $TOKEN</code>. A person\'s token keeps to that person\'s boards '
             'and role; the operator\'s (<code>HIVE_SECRET</code>) sees everything. Send <code>X-TR-Agent: &lt;name&gt;</code> too, so the '
             'record says who did it. <a href="api.html#tokens">Tokens and roles</a> · <a href="api.html">the API guide</a> · '
             '<a href="openapi.json">openapi.json</a> (also live on your Hive at <code>/openapi.json</code>, explorer at '
             '<code>/docs</code>).</p>', tabs(SETUP),
             f'<h3 id="a-session">A session, in six calls</h3><ol class="flow">{steps}</ol>',
             '<input class="filter" id="f" type="search" placeholder="Filter the routes: a path, a word, a method (post, patch)" '
             'aria-label="Filter the routes">', '<p class="muted" id="n" aria-live="polite"></p>']
    toc = [("before-you-start", "Before you start")]
    for group, desc, _ in GROUPS:
        ops = sorted(by_group[group], key=lambda x: (f"{x[1].upper()} {x[0]}" not in examples, x[0],
                                                     ["get", "post", "patch", "put", "delete"].index(x[1])))
        if not ops:
            continue
        gid = re.sub(r"[^a-z]+", "-", group.lower()).strip("-")
        toc.append((gid, group))
        parts.append(f'<section class="grp"><h2 id="{gid}">{html.escape(group)}</h2><p class="muted">{html.escape(desc)}</p>')
        for path, method, op in ops:
            oid = op_id(method, path)
            ex = examples.get(f"{method.upper()} {path}")
            desc_text = op.get("description") or op.get("summary") or ""
            parts.append(f'<div class="op{" has-ex" if ex else ""}" id="{oid}" data-k="{html.escape((method + " " + path + " " + desc_text).lower())}">'
                         f'<h3><a class="perma" href="#{oid}" aria-label="Link to {method.upper()} {html.escape(path)}">'
                         f'<span class="m {method}">{method.upper()}</span><span class="path">{html.escape(path)}</span></a>'
                         f'{"<span class=exb>example</span>" if ex else ""}</h3><p>{inline(desc_text)}</p>')
            params = op.get("parameters") or []
            rows = [(p["name"], p.get("in", ""), (p.get("schema") or {}).get("type") or
                     " or ".join(x.get("type", "?") for x in (p.get("schema") or {}).get("anyOf", []) if x.get("type") != "null"),
                     p.get("required", False), (p.get("schema") or {}).get("default")) for p in params]
            body = ((op.get("requestBody") or {}).get("content") or {}).get("application/json", {}).get("schema")
            fields = schema_fields(spec, body) if body else []
            if rows or fields:
                parts.append("<details><summary>Parameters</summary><table><thead><tr><th>Name</th><th>In</th><th>Type</th><th></th></tr></thead><tbody>")
                for n, where, t, req, default in rows:
                    note = "required" if req else (f"default {default}" if default not in (None, "") else "")
                    parts.append(f"<tr><td><code>{html.escape(n)}</code></td><td>{where}</td><td>{html.escape(str(t))}</td><td>{note}</td></tr>")
                for n, t, req, d in fields:
                    parts.append(f"<tr><td><code>{html.escape(n)}</code></td><td>body</td><td>{html.escape(t)}</td>"
                                 f"<td>{'required' if req else ''} {inline(d)}</td></tr>")
                parts.append("</tbody></table></details>")
            if ex:
                parts.append(tabs(code_for(method, ex["path"], ex["query"], ex["body"])))
                parts.append(f'<details class="resp"><summary>What came back <span class="st">{ex["status"]}</span></summary>'
                             f'<pre><code>{html.escape(json.dumps(ex["response"], indent=2, ensure_ascii=False))}</code></pre></details>')
            else:
                q = "&".join(f"{n}=…" for n, where, *_r in rows if where == "query" and _r[1])
                curl = f'curl -s -X {method.upper()} "$HIVE{path}{"?" + q if q else ""}" -H "Authorization: Bearer $TOKEN"'
                if method in ("post", "patch", "put") and (fields or body):
                    curl += ' \\\n  -H "Content-Type: application/json" -d \'{…}\''
                parts.append(f"<details><summary>Example</summary><pre><code>{html.escape(curl)}</code></pre></details>")
            parts.append("</div>")
        parts.append("</section>")
    parts.append("""<script>
const f=document.getElementById('f'),n=document.getElementById('n'),ops=[...document.querySelectorAll('.op')];
function run(){const w=f.value.toLowerCase().split(/\\s+/).filter(Boolean);let shown=0;
ops.forEach(o=>{const hit=w.every(x=>o.dataset.k.includes(x));o.hidden=!hit;shown+=hit});
document.querySelectorAll('.grp').forEach(g=>g.hidden=!g.querySelector('.op:not([hidden])'));
n.textContent=w.length?shown+' of '+ops.length+' routes':'';}
f.addEventListener('input',run);if(location.hash.length>1&&!document.getElementById(location.hash.slice(1))){f.value=decodeURIComponent(location.hash.slice(1));run();}
</script>""")
    return "\n".join(parts), toc


# ── Pages ───────────────────────────────────────────────────────────────────────────────────────────────────────────

ORDER = [(name, title) for _, pages in PAGES for _, name, title in pages]


def sidebar(current: str) -> str:
    out = []
    for group, pages in PAGES:
        out.append(f"<h4>{html.escape(group)}</h4>")
        for _, name, title in pages:
            on = ' class="on" aria-current="page"' if name == current else ""
            out.append(f'<a href="{name}.html"{on}>{html.escape(title)}</a>')
    return "\n".join(out)


def page(name: str, title: str, body: str, toc: list[tuple[str, str]], source: str | None, blurb: str = "") -> str:
    side = sidebar(name)
    toc_html = "".join(f'<a href="#{i}">{html.escape(t)}</a>' for i, t in toc[:30])
    edit = (f'<p class="edit">This page is <a href="{REPO}/blob/main/docs/{source}">docs/{source}</a> in the repository. '
            f'Something wrong or missing? <a href="{REPO}/issues/new">Say so</a>.</p>') if source else ""
    i = [n for n, _ in ORDER].index(name)
    prev = f'<a class="pn" href="{ORDER[i - 1][0]}.html"><small>Previous</small>{html.escape(ORDER[i - 1][1])}</a>' if i else "<span></span>"
    nxt = f'<a class="pn nx" href="{ORDER[i + 1][0]}.html"><small>Next</small>{html.escape(ORDER[i + 1][1])}</a>' if i + 1 < len(ORDER) else ""
    desc = html.escape(blurb or f"{title}: Total Recall documentation.")
    url = f"{SITE}/docs/{name}.html"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} · Total Recall</title>
<meta name="description" content="{desc}"><link rel="canonical" href="{url}">
<meta property="og:type" content="article"><meta property="og:site_name" content="Total Recall">
<meta property="og:title" content="{html.escape(title)}"><meta property="og:description" content="{desc}">
<meta property="og:url" content="{url}"><meta property="og:image" content="{SITE}/img/inbox.png">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="../img/mark.svg" type="image/svg+xml"><style>{CSS}</style></head>
<body>
<a class="skip" href="#main">Skip to the page</a>
<nav class="top" aria-label="Main"><div class="in">
  <a class="brand" href="../" aria-label="Total Recall home"><img src="../img/mark.svg" alt=""><span>Total Recall</span></a>
  <div class="search"><input id="q" type="search" placeholder="Search the docs" aria-label="Search the docs" autocomplete="off">
    <kbd aria-hidden="true">/</kbd><div id="qr" class="qr" role="listbox" hidden></div></div>
  <div class="links"><a href="guide.html">Guide</a><a class="keep" href="api.html">API</a><a href="reference.html">Every route</a>
  <a href="work-mcp.html">MCP</a><a class="keep" href="{REPO}">GitHub</a></div>
</div></nav>
<div class="layout">
<aside class="side" aria-label="Documentation">{side}</aside>
<main id="main"><details class="nav-m"><summary>All pages</summary>{side}</details>
{body}
<nav class="prevnext" aria-label="Previous and next page">{prev}{nxt}</nav>
{edit}
</main>
<aside class="toc" aria-label="On this page">{('<b>On this page</b>' + toc_html) if toc_html else ''}</aside>
</div>
<script src="site.js" defer></script>
</body></html>
"""


SITE_JS = r"""// The docs' small helpers: copy buttons, language tabs, your Hive's address in the examples, and search.
(() => {
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  // Your Hive: its address replaces $HIVE / {HIVE} / ${HIVE} in every example, in this browser only.
  const KEY = 'tr-docs-hive';
  const codes = $$('pre code');
  codes.forEach((c) => { c.dataset.raw = c.textContent; });
  const fill = (url) => codes.forEach((c) => {
    if (!/\$HIVE|\{HIVE\}|127\.0\.0\.1:8000/.test(c.dataset.raw)) return;
    c.textContent = url ? c.dataset.raw.replace(/\$\{HIVE\}|\{HIVE\}/g, url).replace(/\$HIVE/g, url).replace(/http:\/\/127\.0\.0\.1:8000/g, url) : c.dataset.raw;
  });
  const box = document.getElementById('hive-url');
  const saved = localStorage.getItem(KEY) || '';
  if (box) { box.value = saved; box.addEventListener('input', () => { const v = box.value.trim().replace(/\/+$/, ''); localStorage.setItem(KEY, v); fill(v); }); }
  if (saved) fill(saved);
  // Copy, on every block of code.
  // Copy: in the tab bar for examples, in a strip above any other block, never on top of the code.
  const copyBtn = (text) => {
    const b = document.createElement('button'); b.type = 'button'; b.className = 'copy'; b.textContent = 'Copy';
    b.addEventListener('click', async () => {
      try { await navigator.clipboard.writeText(text()); b.textContent = 'Copied'; } catch { b.textContent = 'Select and copy'; }
      setTimeout(() => { b.textContent = 'Copy'; }, 1500);
    });
    return b;
  };
  $$('.tabs').forEach((t) => t.querySelector('.tabbar').appendChild(copyBtn(() => t.querySelector('pre:not([hidden]) code').textContent)));
  $$('main pre').forEach((pre) => {
    if (pre.closest('.tabs')) return;
    const bar = document.createElement('div'); bar.className = 'prebar';
    bar.appendChild(copyBtn(() => (pre.querySelector('code') || pre).textContent));
    pre.before(bar);
  });
  // One language for every tab group, remembered.
  const LANG = 'tr-docs-lang';
  const show = (lang) => $$('.tabs').forEach((t) => {
    const has = t.querySelector(`pre[data-lang="${lang}"]`); const l = has ? lang : t.querySelector('pre').dataset.lang;
    $$('pre', t).forEach((p) => { p.hidden = p.dataset.lang !== l; });
    $$('[role=tab]', t).forEach((b) => { b.setAttribute('aria-selected', String(b.dataset.lang === l)); });
  });
  document.addEventListener('click', (e) => { const b = e.target.closest('.tabbar [data-lang]'); if (!b) return; localStorage.setItem(LANG, b.dataset.lang); show(b.dataset.lang); });
  show(localStorage.getItem(LANG) || 'curl');
  // Search: every heading of every page and every route, from search.json, fetched the first time it is wanted.
  const q = document.getElementById('q'), qr = document.getElementById('qr');
  let idx = null, sel = 0, hits = [];
  const load = async () => { if (!idx) { try { idx = await (await fetch('search.json')).json(); } catch { idx = []; } } };
  const esc = (s) => s.replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const draw = () => {
    if (!hits.length) { qr.innerHTML = q.value.trim() ? '<p class="none">Nothing found. Try fewer words.</p>' : ''; qr.hidden = !q.value.trim(); return; }
    qr.innerHTML = hits.map((h, i) => `<a role="option" href="${h.u}" aria-selected="${i === sel}"><b>${esc(h.h)}</b><small>${esc(h.t)}</small><span>${esc(h.x)}</span></a>`).join('');
    qr.hidden = false;
  };
  const find = async () => {
    await load(); const w = q.value.toLowerCase().split(/\s+/).filter(Boolean); sel = 0;
    hits = !w.length ? [] : idx.map((e) => {
      const hay = (e.h + ' ' + e.x + ' ' + e.t).toLowerCase(); if (!w.every((x) => hay.includes(x))) return null;
      return [w.reduce((s, x) => s + (e.h.toLowerCase().includes(x) ? 3 : 0) + (e.t.toLowerCase().includes(x) ? 1 : 0), 0), e];
    }).filter(Boolean).sort((a, b) => b[0] - a[0]).slice(0, 8).map((x) => x[1]);
    draw();
  };
  if (q) {
    q.addEventListener('focus', load); q.addEventListener('input', find);
    q.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); sel = (sel + (e.key === 'ArrowDown' ? 1 : hits.length - 1)) % Math.max(hits.length, 1); draw(); }
      else if (e.key === 'Enter' && hits[sel]) { location.href = hits[sel].u; }
      else if (e.key === 'Escape') { q.value = ''; hits = []; draw(); q.blur(); }
    });
    document.addEventListener('keydown', (e) => {
      if ((e.key === '/' || (e.key === 'k' && (e.metaKey || e.ctrlKey))) && !e.target.closest('input, textarea')) { e.preventDefault(); q.focus(); q.select(); }
    });
    document.addEventListener('click', (e) => { if (!e.target.closest('.search')) qr.hidden = true; });
  }
})();
"""


def _plain(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def search_entries(name: str, title: str, body: str) -> list[dict]:
    """One entry per section: its heading, the page, and the first words under it."""
    out = []
    pieces = re.split(r'(<h[23][^>]*id="[^"]+"[^>]*>.*?</h[23]>)', body, flags=re.S)
    intro = _plain(pieces[0])
    out.append({"t": title, "h": title, "u": f"{name}.html", "x": intro[:180]})
    for i in range(1, len(pieces) - 1, 2):
        hid = re.search(r'id="([^"]+)"', pieces[i]).group(1)
        head = _plain(re.sub(r'<a class="headerlink".*?</a>', "", pieces[i])).rstrip("#").strip()
        if pieces[i].startswith("<h3") and 'class="perma"' in pieces[i]:
            continue
        out.append({"t": title, "h": head, "u": f"{name}.html#{hid}", "x": _plain(pieces[i + 1])[:180]})
    return out


NOT_FOUND = """<section style="max-width:640px;margin:8vh auto;text-align:center">
<p class="muted" style="letter-spacing:.12em;text-transform:uppercase;font-size:.8rem">404</p>
<h1>That page is not here</h1>
<p>It may have moved when the docs came onto the site. Search for it above, or start from one of these:</p>
<p><a href="{p}docs/guide.html">The guide</a> · <a href="{p}docs/api.html">The API guide</a> · <a href="{p}docs/reference.html">Every route</a>
 · <a href="{p}">The home page</a></p></section>"""


def build(out: Path) -> list[str]:
    docs = out / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    made, index, urls = [], [], [f"{SITE}/"]
    spec = json.loads(SPEC.read_text())
    examples = json.loads(EXAMPLES_FILE.read_text()) if EXAMPLES_FILE.exists() else {}
    for _, pages in PAGES:
        for src, name, title in pages:
            if src is None:
                body, toc = reference(spec, examples)
                text = page(name, title, body, toc, None, "Every route of the Total Recall Hive's API, with worked examples in "
                                                          "curl, Python and JavaScript and the answers a real Hive gave.")
                index.append({"t": title, "h": title, "u": f"{name}.html", "x": "All the operations of the Hive's API."})
                for path, ops in spec["paths"].items():
                    for method, op in ops.items():
                        index.append({"t": "Every route", "h": f"{method.upper()} {path}", "u": f"{name}.html#{op_id(method, path)}",
                                      "x": (op.get("description") or "")[:180]})
            else:
                body, h1, toc = render((ROOT / "docs" / src).read_text(encoding="utf-8"))
                first = _plain(re.search(r"<p>(.*?)</p>", body, re.S).group(1))[:200] if "<p>" in body else ""
                text = page(name, h1 or title, body, toc, src, first)
                index += search_entries(name, title, body)
            (docs / f"{name}.html").write_text(text, encoding="utf-8")
            made.append(f"docs/{name}.html")
            urls.append(f"{SITE}/docs/{name}.html")
    (docs / "site.js").write_text(SITE_JS, encoding="utf-8")
    (docs / "search.json").write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (docs / "openapi.json").write_text(SPEC.read_text(), encoding="utf-8")
    (docs / "index.html").write_text('<!DOCTYPE html><meta charset="utf-8"><meta http-equiv="refresh" content="0; url=guide.html">'
                                     '<link rel="canonical" href="guide.html"><a href="guide.html">The guide</a>', encoding="utf-8")
    # The 404 page lives at the site's root, so its links are absolute to the project's path.
    nf = page("guide", "Not found", NOT_FOUND.format(p=SITE + "/"), [], None)
    nf = (nf.replace('href="../', f'href="{SITE}/').replace('src="../', f'src="{SITE}/').replace('src="site.js"', f'src="{SITE}/docs/site.js"')
            .replace('class="on" aria-current="page"', ""))
    nf = re.sub(r'href="(?!https?:|#)([a-z-]+\.html)', rf'href="{SITE}/docs/\1', nf)
    nf = re.sub(r'<nav class="prevnext".*?</nav>', "", nf, flags=re.S)
    nf = nf.replace("fetch('search.json')", f"fetch('{SITE}/docs/search.json')")
    (out / "404.html").write_text(nf, encoding="utf-8")
    (out / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                                     + "".join(f"  <url><loc>{u}</loc></url>\n" for u in urls) + "</urlset>\n", encoding="utf-8")
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITE}/sitemap.xml\n", encoding="utf-8")
    return made + ["docs/site.js", "docs/search.json", "docs/openapi.json", "docs/index.html", "404.html", "sitemap.xml", "robots.txt"]


def main(argv: list[str]) -> int:
    if argv[:1] == ["openapi"]:
        want = dump(spec_from_code())
        if "--check" in argv:
            if not SPEC.exists() or SPEC.read_text() != want:
                print("docs/openapi.json is not what the code says: run python scripts/build_site_docs.py openapi", file=sys.stderr)
                return 1
            print("docs/openapi.json is current")
            return 0
        SPEC.write_text(want)
        EXAMPLES_FILE.write_text(json.dumps(examples_from_code(), indent=1, ensure_ascii=False) + "\n")
        print(f"wrote {SPEC.relative_to(ROOT)} and {EXAMPLES_FILE.relative_to(ROOT)}")
        return 0
    if argv[:1] == ["site"] and len(argv) == 2:
        for f in build(Path(argv[1])):
            print(f)
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
