#!/usr/bin/env python3
"""The docs on the website, made from the repository so they never drift from it.

    python scripts/build_site_docs.py openapi            write docs/openapi.json from the code (commit it)
    python scripts/build_site_docs.py openapi --check    exit 1 when docs/openapi.json is not what the code says
    python scripts/build_site_docs.py site <out>         write <out>/docs/*.html: the guides, the route reference, openapi.json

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
                    ("SHARING-THE-BOARD.md", "sharing", "Sharing the board"), ("NOTIFY.md", "notify", "Slack, Teams, Discord"),
                    ("TRELLO.md", "trello", "Trello")]),
    ("Build on it", [("API.md", "api", "The API guide"), (None, "reference", "Every route"), ("WORK-MCP.md", "work-mcp", "The work MCP"),
                     ("WEBHOOKS.md", "webhooks", "Webhooks"), ("HARNESS.md", "harness", "The work loop")]),
    ("How it is built", [("ARCHITECTURE.md", "architecture", "Architecture"), ("SECURITY-MODEL.md", "security", "Security model")]),
]
PUBLISHED = {src: name for _, pages in PAGES for src, name, _ in pages if src}
TITLES = {src: title for _, pages in PAGES for src, _, title in pages if src}

# The reference's groups, in reading order: the first rule a path matches wins.
GROUPS = [
    ("Cards", "File, read, change and comment on cards.",
     r"^/api/tasks$|^/api/tasks/\{task_id\}$|/comments$|/attachments$|^/api/attachments/|^/api/tasks/(draft|reorder)$"),
    ("Working a card", "What an agent does: take a card on a lease, read its context, keep it, give it back, hand it in.",
     r"/(next|claim|heartbeat|release|handoff|context)$|^/api/tasks/next$"),
    ("People's choices", "Decisions and a person's choices on a card: what waits on people, and the answers.",
     r"/(act|decide|unshelve)$|^/api/(inbox|groom|shelf)$"),
    ("Agents over MCP", "The work tools for agent hosts, over Streamable HTTP.", r"^/mcp/"),
    ("Boards and people", "Boards, their links, who may open them, and roles.", r"^/api/(boards|projects|links|roles|people)"),
    ("Following changes", "The ledger, the live stream, and views of a whole board.",
     r"^/api/(events|stream|export|insights|pilot|prs|ladder|lint|schema)"),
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
    spec["info"]["description"] = (
        "The board's API: cards, claims, comments, decisions, the event ledger and the inbox, for agents, the board and your own "
        f"tools. Send `Authorization: Bearer <token>`. A person's token keeps to their boards. Guide: {SITE}/docs/api.html")
    spec["info"].pop("version", None)   # the file changes with the API, not with every release
    spec["tags"] = [{"name": g, "description": d} for g, d, _ in GROUPS]
    for path, ops in spec["paths"].items():
        group = next(g for g, _, rx in GROUPS if re.search(rx, path))
        for op in ops.values():
            op["tags"] = [group]
    return spec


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
@media (max-width:1100px){.layout{grid-template-columns:210px minmax(0,1fr)}aside.toc{display:none}}
@media (max-width:760px){.layout{grid-template-columns:minmax(0,1fr);gap:16px;padding-top:12px}aside.side{display:none}
details.nav-m{display:block;border:1px solid var(--line);border-radius:12px;padding:8px 12px;background:var(--ink-2)}
main table:not(:has(>thead))>tbody>tr>td{display:block;width:auto!important;padding:0}
main table:not(:has(>thead)) td img{max-width:260px;display:block;margin:0 auto 12px}
details.nav-m summary{font-weight:650;cursor:pointer}details.nav-m a{display:block;padding:6px 0}nav.top .links a:not(.keep){display:none}main h1{font-size:1.7rem}}
"""


def sidebar(current: str) -> str:
    out = []
    for group, pages in PAGES:
        out.append(f"<h4>{html.escape(group)}</h4>")
        for _, name, title in pages:
            on = ' class="on" aria-current="page"' if name == current else ""
            out.append(f'<a href="{name}.html"{on}>{html.escape(title)}</a>')
    return "\n".join(out)


def page(name: str, title: str, body: str, toc: list[tuple[str, str]], source: str | None) -> str:
    side = sidebar(name)
    toc_html = "".join(f'<a href="#{i}">{html.escape(t)}</a>' for i, t in toc[:30])
    edit = (f'<p class="edit">This page is <a href="{REPO}/blob/main/docs/{source}">docs/{source}</a> in the repository. '
            f'Something wrong or missing? <a href="{REPO}/issues/new">Say so</a>.</p>') if source else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} · Total Recall</title>
<meta name="description" content="{html.escape(title)}: Total Recall documentation.">
<link rel="icon" href="../img/mark.svg" type="image/svg+xml"><style>{CSS}</style></head>
<body>
<nav class="top" aria-label="Main"><div class="in">
  <a class="brand" href="../"><img src="../img/mark.svg" alt="">Total Recall</a>
  <div class="links"><a href="guide.html">Guide</a><a class="keep" href="api.html">API</a><a href="reference.html">Every route</a>
  <a href="work-mcp.html">MCP</a><a class="keep" href="{REPO}">GitHub</a></div>
</div></nav>
<div class="layout">
<aside class="side" aria-label="Documentation">{side}</aside>
<main id="main"><details class="nav-m"><summary>All pages</summary>{side}</details>
{body}
{edit}
</main>
<aside class="toc" aria-label="On this page">{('<b>On this page</b>' + toc_html) if toc_html else ''}</aside>
</div>
</body></html>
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


def reference(spec: dict) -> tuple[str, list[tuple[str, str]]]:
    by_group: dict[str, list] = {g: [] for g, _, _ in GROUPS}
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            by_group[(op.get("tags") or ["Memory (older)"])[0]].append((path, method, op))
    parts = ['<h1 id="top">Every route</h1>',
             f'<p>All {sum(len(v) for v in by_group.values())} operations of the Hive\'s API, drawn from '
             f'<a href="openapi.json">openapi.json</a> (the same document a running Hive serves at <code>/openapi.json</code>, with '
             'its own explorer at <code>/docs</code>). Start with <a href="api.html">the API guide</a>: who may call what, and the '
             'rules that travel with every token. Every call sends <code>Authorization: Bearer $TOKEN</code>; send '
             '<code>X-TR-Agent: &lt;name&gt;</code> too, so the record says who did it.</p>',
             '<input class="filter" id="f" type="search" placeholder="Filter: a path, a word, a method (post, patch)" '
             'aria-label="Filter the routes">', '<p class="muted" id="n" aria-live="polite"></p>']
    toc = []
    for group, desc, _ in GROUPS:
        ops = sorted(by_group[group], key=lambda x: (x[0], ["get", "post", "patch", "put", "delete"].index(x[1])))
        if not ops:
            continue
        gid = re.sub(r"[^a-z]+", "-", group.lower()).strip("-")
        toc.append((gid, group))
        parts.append(f'<section class="grp"><h2 id="{gid}">{html.escape(group)}</h2><p class="muted">{html.escape(desc)}</p>')
        for path, method, op in ops:
            oid = f"{method}-{re.sub(r'[^a-z0-9]+', '-', path.lower()).strip('-')}"
            parts.append(f'<div class="op" id="{oid}" data-k="{html.escape((method + " " + path + " " + (op.get("description") or "")).lower())}">'
                         f'<h3><span class="m {method}">{method.upper()}</span>{html.escape(path)}</h3>'
                         f'<p>{inline(op.get("description") or op.get("summary") or "")}</p>')
            params = op.get("parameters") or []
            rows = [(p["name"], p.get("in", ""), (p.get("schema") or {}).get("type") or
                     " or ".join(x.get("type", "?") for x in (p.get("schema") or {}).get("anyOf", []) if x.get("type") != "null"),
                     p.get("required", False), (p.get("schema") or {}).get("default")) for p in params]
            body = ((op.get("requestBody") or {}).get("content") or {}).get("application/json", {}).get("schema")
            fields = schema_fields(spec, body) if body else []
            if rows or fields:
                parts.append("<details><summary>Parameters</summary><table><tr><th>Name</th><th>In</th><th>Type</th><th></th></tr>")
                for n, where, t, req, default in rows:
                    note = "required" if req else (f"default {default}" if default not in (None, "") else "")
                    parts.append(f"<tr><td><code>{html.escape(n)}</code></td><td>{where}</td><td>{html.escape(str(t))}</td><td>{note}</td></tr>")
                for n, t, req, d in fields:
                    parts.append(f"<tr><td><code>{html.escape(n)}</code></td><td>body</td><td>{html.escape(t)}</td>"
                                 f"<td>{'required' if req else ''} {inline(d)}</td></tr>")
                parts.append("</table></details>")
            q = "&".join(f"{n}=…" for n, where, *_r in rows if where == "query" and _r[1])
            curl = f'curl -s -X {method.upper()} "$HIVE{path}{"?" + q if q else ""}" -H "Authorization: Bearer $TOKEN"'
            if method in ("post", "patch", "put") and (fields or body):
                curl += ' \\\n  -H "Content-Type: application/json" -d \'{…}\''
            parts.append(f"<details><summary>Example</summary><pre><code>{html.escape(curl)}</code></pre></details></div>")
        parts.append("</section>")
    parts.append("""<script>
const f=document.getElementById('f'),n=document.getElementById('n'),ops=[...document.querySelectorAll('.op')];
function run(){const w=f.value.toLowerCase().split(/\\s+/).filter(Boolean);let shown=0;
ops.forEach(o=>{const hit=w.every(x=>o.dataset.k.includes(x));o.hidden=!hit;shown+=hit});
document.querySelectorAll('.grp').forEach(g=>g.hidden=!g.querySelector('.op:not([hidden])'));
n.textContent=w.length?shown+' of '+ops.length+' routes':'';}
f.addEventListener('input',run);if(location.hash.length>1&&!document.querySelector(location.hash)){f.value=decodeURIComponent(location.hash.slice(1));run();}
</script>""")
    return "\n".join(parts), toc


def build(out: Path) -> list[str]:
    docs = out / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    made = []
    spec = json.loads(SPEC.read_text())
    for _, pages in PAGES:
        for src, name, title in pages:
            if src is None:
                body, toc = reference(spec)
                text = page(name, title, body, toc, None)
            else:
                body, h1, toc = render((ROOT / "docs" / src).read_text(encoding="utf-8"))
                text = page(name, h1 or title, body, toc, src)
            (docs / f"{name}.html").write_text(text, encoding="utf-8")
            made.append(f"docs/{name}.html")
    (docs / "openapi.json").write_text(SPEC.read_text(), encoding="utf-8")
    (docs / "index.html").write_text('<!DOCTYPE html><meta charset="utf-8"><meta http-equiv="refresh" content="0; url=guide.html">'
                                     '<link rel="canonical" href="guide.html"><a href="guide.html">The guide</a>', encoding="utf-8")
    return made + ["docs/openapi.json", "docs/index.html"]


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
        print(f"wrote {SPEC.relative_to(ROOT)}")
        return 0
    if argv[:1] == ["site"] and len(argv) == 2:
        for f in build(Path(argv[1])):
            print(f)
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
