#!/usr/bin/env python3
"""
memory_explorer.py — Total Recall Visual Memory Explorer
=========================================================
Launches a local web server that renders the Total Recall SQLite database
as an interactive, force-directed solar-system graph.

  • Ramanujan period nodes ("suns")   — glowing magenta spheres
  • Code-chunk memory nodes ("planets") — cyan/teal orbiting nodes
  • Edges connect each planet to its 3 dominant Ramanujan periods
    (its Tri-Resonance signature)

Features
--------
  - Live sync via Server-Sent Events — new nodes appear in real time
  - Click any node to open the Inspector HUD
  - Search bar translates a natural-language query into the RFT period
    signature the AI would activate, lighting up those buckets live

Usage
-----
    python tools/memory_explorer.py --db ~/.total_recall.db --port 7331

    # then open http://127.0.0.1:7331
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sqlite3
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncGenerator, Dict, List, Optional

import uvicorn
from sse_starlette.sse import EventSourceResponse
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

# ── Path setup ───────────────────────────────────────────────────────────────
_HERE = Path(__file__).parent
_SRC  = _HERE.parent / "src"
if _SRC.exists() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

# ── Colour helpers ────────────────────────────────────────────────────────────

_TIER_COLORS: Dict[str, str] = {
    "working":  "#ffd700",   # gold
    "episodic": "#00ccff",   # sky-cyan
    "semantic": "#00ffcc",   # teal-mint
}

def _period_color(q: int) -> str:
    """Assign a magenta-family hue based on q's arithmetic properties."""
    h = 295 + (q * 41 + q * q * 3) % 65   # 295..360 — magenta/violet/hot-pink
    l = 55 + (q % 5) * 4                   # lightness varies slightly
    return f"hsl({h},100%,{l}%)"

def _period_category(q: int) -> str:
    primes = {2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47,
              53, 59, 61, 67, 71, 73, 79, 83, 89, 97}
    if q in primes:
        return "prime"
    smooth = {1, 4, 6, 8, 9, 12, 16, 18, 24, 30, 36, 48, 60, 72, 120}
    if q in smooth:
        return "smooth"
    if q % 12 == 0:
        return "highly-composite"
    if q % 7 == 0:
        return "mod7"
    return "composite"


# ── Database reader ───────────────────────────────────────────────────────────

def _read_graph(db_path: str, since: float = 0.0) -> Dict[str, Any]:
    """
    Build the graph payload {nodes, links, …} from the memories table.

    Parameters
    ----------
    since : Unix timestamp. When > 0 only memories created after this
            timestamp are returned (for incremental live updates).
    """
    conn = sqlite3.connect(db_path, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        if since > 0:
            rows = conn.execute(
                "SELECT id, tier, text, rep_json, metadata_json, "
                "       created_at, access_count "
                "FROM memories WHERE created_at > ? "
                "ORDER BY created_at DESC LIMIT 500",
                (since,),
            ).fetchall()
        else:
            # Limit initial load to most-recent 2000 to keep the graph snappy.
            # The graph is still useful / representative with a large memory base.
            rows = conn.execute(
                "SELECT id, tier, text, rep_json, metadata_json, "
                "       created_at, access_count "
                "FROM memories ORDER BY created_at DESC LIMIT 2000"
            ).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
    finally:
        conn.close()

    memory_nodes: List[Dict[str, Any]] = []
    links:        List[Dict[str, Any]] = []
    period_counts: Dict[int, int]      = {}

    for row in rows:
        try:
            rep  = json.loads(row["rep_json"] or "{}")
            meta = json.loads(row["metadata_json"] or "{}")
            rft  = {int(k): float(v) for k, v in rep.get("rft", {}).items()}
            if not rft:
                continue

            # Top-3 periods sorted by RFT coefficient magnitude (Tri-Resonance)
            top3 = sorted(rft.items(), key=lambda kv: abs(kv[1]), reverse=True)[:3]
            dominant_q = top3[0][0] if top3 else 0

            src        = meta.get("source_path", "")
            filename   = Path(src).name if src else "unknown"
            chunk_type = meta.get("chunk_type", "")
            function   = meta.get("function_name", "")
            class_name = meta.get("class_name", "")

            # Binary-equivalent stored bytes (K_rft*12 + K_dct*12)
            k_rft        = len(rft)
            k_dct        = len(rep.get("dct", [])) // 3
            stored_bytes = k_rft * 12 + k_dct * 12
            raw_bytes    = rep.get("dim", 384) * 4
            cr           = round(raw_bytes / max(stored_bytes, 1), 1)

            text = row["text"]
            memory_nodes.append({
                "id":            row["id"],
                "type":          "memory",
                "tier":          row["tier"],
                "label":         f"{filename}",
                "text":          text[:250] + ("…" if len(text) > 250 else ""),
                "full_text":     text,
                "source_path":   src,
                "filename":      filename,
                "chunk_type":    chunk_type,
                "function":      function,
                "class_name":    class_name,
                "dominant_q":    dominant_q,
                "periods":       [q for q, _ in top3],
                "tri_sig":       {str(q): round(abs(v), 4) for q, v in top3},
                "snr_db":        round(float(rep.get("snr_db", 0)), 1),
                "stored_bytes":  stored_bytes,
                "raw_bytes":     raw_bytes,
                "compression":   cr,
                "access_count":  row["access_count"],
                "created_at":    row["created_at"],
                "annotation":    meta.get("annotation", ""),
                "auto_context":  meta.get("auto_context", ""),
                "color":         _TIER_COLORS.get(row["tier"], "#888"),
                # Initial position hint for new nodes (set by client)
                "vx": 0, "vy": 0,
            })

            for q, coeff in top3:
                period_counts[q] = period_counts.get(q, 0) + 1
                links.append({
                    "source": row["id"],
                    "target": f"period:{q}",
                    "weight": round(abs(float(coeff)), 5),
                })

        except Exception:
            continue

    # Period "sun" nodes — always included even on delta updates
    period_nodes: List[Dict[str, Any]] = [
        {
            "id":           f"period:{q}",
            "type":         "period",
            "period":       q,
            "label":        f"q*={q}",
            "planet_count": cnt,
            "category":     _period_category(q),
            "color":        _period_color(q),
        }
        for q, cnt in sorted(period_counts.items(), key=lambda x: -x[1])
    ]

    return {
        "nodes":    period_nodes + memory_nodes,
        "links":    links,
        "total":    total,
        "periods":  len(period_nodes),
        "memories": len(memory_nodes),
        "ts":       time.time(),
    }


# ── Query routing ─────────────────────────────────────────────────────────────

def _query_periods(db_path: str, query: str) -> Dict[str, Any]:
    """
    Translate a natural-language query into the set of Ramanujan periods
    (buckets) the retrieval engine would activate.

    Returns the top-20 periods sorted by RFT coefficient magnitude, each
    with a normalised weight [0..1] suitable for visual intensity mapping.
    """
    try:
        import numpy as np

        from total_recall._core import rft
        from total_recall.encoder import get_sieves
        from total_recall.store._impl import (
            _default_embedder,  # the store became a package; the package does not re-export it
        )

        embedder = _default_embedder()
        q_emb    = embedder.embed(query).astype(np.float64)
        sv       = get_sieves(200)
        F        = rft(q_emb, 200, sv)
        F_vals   = np.abs(F[1:])   # index i → period i+1
        F_max    = float(F_vals.max()) or 1.0

        top_idx = np.argsort(F_vals)[-20:][::-1]
        periods = [
            {
                "period_id": f"period:{int(i)+1}",
                "q":         int(i) + 1,
                "magnitude": round(float(F_vals[i]), 6),
                "norm":      round(float(F_vals[i]) / F_max, 4),
            }
            for i in top_idx
        ]
        return {"periods": periods, "query": query, "ok": True}
    except Exception as exc:
        return {"error": str(exc), "periods": [], "ok": False}


# ── Live-update watcher ───────────────────────────────────────────────────────

_db_path_global:   str            = ""
_last_db_count:    int            = -1
_change_event:     asyncio.Event  = asyncio.Event()   # kept for compat
_change_listeners: set            = set()             # per-connection callbacks


async def _poll_db() -> None:
    """Background coroutine: poll DB every 1.5 s; notify listeners on growth."""
    global _last_db_count
    while True:
        await asyncio.sleep(1.5)
        try:
            conn = sqlite3.connect(_db_path_global, timeout=2)
            n    = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            conn.close()
            if _last_db_count >= 0 and n != _last_db_count:
                # Notify all active SSE connections
                for cb in list(_change_listeners):
                    try:
                        cb()
                    except Exception:
                        pass
                _change_event.set()   # legacy compat
            _last_db_count = n
        except Exception:
            pass


# ── Route handlers ────────────────────────────────────────────────────────────

async def route_root(request: Request) -> Response:
    """The board is what a person opens: / goes there for everyone (the memory library's explorer lives at /memory)."""
    return Response("", status_code=303, headers={"Location": "/board"})


async def route_index(request: Request) -> HTMLResponse:
    """The memory library's explorer (graph, search, dream), for the host only: people._RULES does not list /memory."""
    html_path = _HERE / "memory_explorer.html"
    return HTMLResponse(headers={"Cache-Control": "no-store"}, content=html_path.read_text(encoding="utf-8"))


async def route_static(request: Request) -> Response:
    """Serve static assets from tools/static/"""
    filename = request.path_params.get("filename", "")
    # Basic security: no path traversal
    if "/" in filename or ".." in filename:
        return Response("Not found", status_code=404)
    static_path = _HERE / "static" / filename
    if not static_path.exists() or not static_path.is_file():
        return Response("Not found", status_code=404)
    content_types = {".js": "application/javascript", ".css": "text/css", ".woff2": "font/woff2", ".png": "image/png",
                     ".webmanifest": "application/manifest+json"}
    ct = content_types.get(static_path.suffix, "application/octet-stream")
    return Response(static_path.read_bytes(), media_type=ct)


async def route_sw(request: Request) -> Response:
    """GET /sw.js — the service worker, served from the root so it may control the whole board (an installable app)."""
    return Response((_HERE / "static" / "sw.js").read_bytes(), media_type="application/javascript",
                    headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


async def route_graph(request: Request) -> JSONResponse:
    try:
        since = float(request.query_params.get("since", 0))
    except ValueError:
        return JSONResponse({"error": "since is a Unix time in seconds"}, status_code=422)
    data  = _read_graph(_db_path_global, since=since)
    return JSONResponse(data)


async def route_query(request: Request) -> JSONResponse:
    q = request.query_params.get("q", "").strip()
    if not q:
        return JSONResponse({"error": "empty query", "periods": [], "ok": False})
    return JSONResponse(_query_periods(_db_path_global, q))


async def route_recall(request: Request) -> JSONResponse:
    """Semantic search — returns actual memory text ranked by cosine similarity."""
    q = request.query_params.get("q", "").strip()
    try:
        k = max(1, min(int(request.query_params.get("k", 8)), 20))
    except ValueError:
        return JSONResponse({"error": "k is a whole number", "results": [], "ok": False}, status_code=422)
    if not q:
        return JSONResponse({"error": "empty query", "results": [], "ok": False})
    try:
        from total_recall.store import MemoryStore
        with MemoryStore(_db_path_global) as store:
            hits = store.search(q, k=k)
        results = []
        for h in hits:
            meta = h.get("metadata", {}) or {}
            src  = meta.get("source_path", "")
            results.append({
                "id":       h["id"],
                "text":     h["text"],
                "tier":     h["tier"],
                "score":    round(float(h.get("score", 0)), 4),
                "source":   src,
                "filename": Path(src).name if src else "",
                "snr_db":   round(float(h.get("snr_db", 0)), 1),
            })
        return JSONResponse({"results": results, "query": q, "ok": True})
    except Exception as exc:
        return JSONResponse({"error": str(exc), "results": [], "ok": False}, status_code=500)


async def route_events(request: Request) -> EventSourceResponse:
    async def _stream() -> AsyncGenerator[Dict[str, str], None]:
        # Use a local copy of the event so each connection has independent state.
        # A new asyncio.Event per connection avoids the asyncio.shield issue where
        # cancelling one connection could corrupt the shared _change_event state.
        local_event = asyncio.Event()

        def _on_change() -> None:
            local_event.set()

        # Register with the global change notifier
        _change_listeners.add(_on_change)
        try:
            yield {"event": "connected", "data": json.dumps({"ok": True})}
            while True:
                try:
                    # Fast disconnect check before blocking
                    if await request.is_disconnected():
                        break
                    # Wait for a change or timeout (heartbeat)
                    await asyncio.wait_for(local_event.wait(), timeout=25.0)
                    local_event.clear()
                    conn = sqlite3.connect(_db_path_global, timeout=2)
                    n    = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
                    conn.close()
                    yield {"event": "update", "data": json.dumps({"total": n, "ts": time.time()})}
                except asyncio.TimeoutError:
                    # Heartbeat — keeps the connection alive through proxies
                    yield {"event": "heartbeat", "data": json.dumps({"ts": time.time()})}
                except (asyncio.CancelledError, GeneratorExit):
                    break
        finally:
            _change_listeners.discard(_on_change)

    return EventSourceResponse(_stream())


async def route_annotate(request: Request) -> JSONResponse:
    """HITL annotation: save or clear a human annotation on a memory node."""
    try:
        data   = await request.json()
        mem_id = str(data.get("id", "")).strip()
        note   = str(data.get("annotation", "")).strip()
        if not mem_id:
            return JSONResponse({"ok": False, "error": "id required"}, status_code=400)
        conn = sqlite3.connect(_db_path_global, timeout=5)
        row  = conn.execute(
            "SELECT metadata_json FROM memories WHERE id = ?", (mem_id,)
        ).fetchone()
        if row is None:
            conn.close()
            return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
        meta = json.loads(row[0] or "{}")
        if note:
            meta["annotation"] = note
        else:
            meta.pop("annotation", None)
        conn.execute(
            "UPDATE memories SET metadata_json = ? WHERE id = ?",
            (json.dumps(meta), mem_id),
        )
        conn.commit()
        conn.close()
        return JSONResponse({"ok": True})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)



# ── Task backlog routes ───────────────────────────────────────────────────────

def _conn() -> sqlite3.Connection:
    """A connection for one request. The task rules live in total_recall.task_ops, which the Hive's store uses too."""
    return sqlite3.connect(_db_path_global, timeout=5)


async def route_tasks(request: Request) -> JSONResponse:
    """GET /tasks[?project=X] — the backlog, optionally scoped to one project, with how many files and comments each card has."""
    from total_recall import task_files as _tf
    from total_recall import task_notes as _tn
    from total_recall import task_ops
    try:
        conn = _conn()
        try:
            tasks = task_ops.list_(conn, project=request.query_params.get("project") or None, limit=100000)
        finally:
            conn.close()
        person = _person(request)
        from total_recall import teams as _teams
        # Requests this person's boards made of other teams: not theirs to work, so not on their board, but theirs to read
        # (the card that waits on one shows it, and opens it read-only). Only for people with a list of boards.
        shared = [t for t in tasks if not _people.sees(person, (t.get("metadata") or {}).get("project"))
                  and _teams.sees_card(person, t.get("metadata"))]
        tasks = [t for t in tasks if _people.sees(person, (t.get("metadata") or {}).get("project"))]
        files, notes = _tf.counts(_db_path_global), _tn.counts(_db_path_global)
        for t in tasks + shared:
            t["attachments"], t["comments"] = files.get(t["id"], 0), notes.get(t["id"], 0)
        from total_recall import who as _who
        conn = _conn()
        try:
            names = _who.Names(conn)
            _who.attach(conn, tasks + shared, names)
            me = _who.CURRENT.get() or {}
            for t in tasks:
                for f in t["who"].values():
                    if f.get("person") and (names.key(me.get("pid") or "") == f.get("key") if f.get("key") else f["person"] == me.get("person")):
                        f["mine"] = True
        finally:
            conn.close()
        return JSONResponse({"tasks": tasks, "count": len(tasks), "shared": shared})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_task_ask(request: Request) -> JSONResponse:
    """POST /tasks/{id}/ask {board, title, accept, description?, priority?} — ask another team for work this card needs: a request
    on their board, shared with this one (read and comment only), and this card waits on it (teams.ask)."""
    from total_recall import teams as _teams
    try:
        data = await request.json()
    except Exception:
        return JSONResponse({"error": "send JSON"}, status_code=400)
    if not isinstance(data, dict):
        return JSONResponse({"error": "send a JSON object"}, status_code=400)
    desc = str(data.get("description") or "").strip()
    accept = " ".join(str(data.get("accept") or "").split())
    if accept:
        desc = (desc + "\n\n" if desc else "") + "**Accept.** " + accept
    person = _person(request)
    try:
        priority = int(data.get("priority", 10))
        made = _teams.ask(_db_path_global, request.path_params["task_id"], str(data.get("board") or ""), str(data.get("title") or ""),
                          desc, priority, (person or {}).get("name") or "board")
    except KeyError:
        return JSONResponse({"error": "not found"}, status_code=404)
    except (TypeError, ValueError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return JSONResponse(made)


async def route_task_projects(request: Request) -> JSONResponse:
    """GET /tasks/projects — distinct project names with cards, for the project filter."""
    from total_recall import task_ops
    try:
        conn = _conn()
        try:
            person = _person(request)
            return JSONResponse({"projects": [p for p in task_ops.projects(conn) if _people.sees(person, p["name"])]})
        finally:
            conn.close()
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_task_add(request: Request) -> JSONResponse:
    """POST /tasks {title, description, priority, project, metadata} — create a card."""
    from total_recall import task_ops
    try:
        data = await request.json()
        title = str(data.get("title", "")).strip()
        if not title:
            return JSONResponse({"error": "title required"}, status_code=400)
        meta = {**(data.get("metadata") or {}), **({"project": data["project"]} if data.get("project") else {})}
        if not _people.sees(_person(request), meta.get("project")):
            return JSONResponse({"error": _people.REFUSAL}, status_code=403)
        given = str(meta.get("created_by") or "")
        if given.startswith("board-draft:"):
            meta["drafted_by"] = given.removeprefix("board-draft:")     # the model that drafted it; the person who saved it made it
        if given:                                                       # none given: the record beside the card still says who (who.py)
            meta["created_by"] = _editor(request) if given == "board" or given.startswith("board-draft:") else _actor(request, given)
        conn = _conn()
        try:
            task_id = task_ops.add(conn, title, str(data.get("description", "")), int(data.get("priority", 10)), meta)
        finally:
            conn.close()
        return JSONResponse({"task_id": task_id, "title": title, "status": "todo"})
    except ValueError as exc:   # a refused card (a priority below 1, an empty title) is a sentence, not a crash
        return JSONResponse({"error": str(exc)}, status_code=422)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_task_update(request: Request) -> JSONResponse:
    """PATCH /tasks/{id} — change a card: title, status, priority, branch, description (``body`` is accepted for it), metadata.

    ``expected_updated_at`` makes an edit from a stale copy fail with 409 and what the card holds now. A priority that is not a number
    (the P0..P3 labels belong to inbox items) is ignored. A status change is recorded on the card's timeline, with ``reason`` when given."""
    from total_recall import task_notes as _tn
    from total_recall import task_ops
    try:
        task_id = request.path_params["task_id"]
        data = await request.json()
        if "body" in data and "description" not in data:
            data["description"] = data["body"]
        moved_to = (data.get("metadata") or {}).get("project") if isinstance(data.get("metadata"), dict) else None
        if moved_to is not None and not _people.sees(_person(request), moved_to):
            return JSONResponse({"error": _people.REFUSAL}, status_code=403)
        prio = None
        try:
            prio = int(data["priority"]) if data.get("priority") is not None else None
        except (TypeError, ValueError):
            prio = None
        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else None
        if data.get("status") is not None or (meta and "request" in meta):
            from total_recall import teams as _teams
            conn = _conn()
            try:
                was = task_ops.get(conn, task_id)
            finally:
                conn.close()
            problem = was and _teams.update_problem(was.get("metadata"), data.get("status"), meta)
            if problem:
                return JSONResponse({"error": problem}, status_code=409)
            if data.get("status") == "done":
                from total_recall import proof
                from total_recall import who as _who
                problem = proof.problem(_db_path_global, was, _who.CURRENT.get(), meta)
                if problem:
                    return JSONResponse({"error": problem}, status_code=422)
        given = {k: (str(data[k]) if data.get(k) is not None else None) for k in ("title", "status", "branch", "description")}
        if all(v is None for v in given.values()) and prio is None and meta is None:
            return JSONResponse({"error": "nothing to update"}, status_code=400)
        conn = _conn()
        try:
            res = task_ops.update(conn, task_id, **given, priority=prio, metadata=meta, editor=_editor(request),
                                  expected_updated_at=data.get("expected_updated_at"))
        except task_ops.Conflict as c:
            return JSONResponse({"error": "conflict", "current": c.current}, status_code=409)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        finally:
            conn.close()
        if res is None:
            return JSONResponse({"updated": False, "task_id": task_id})
        if res["changed_status"]:
            _tn.event(_db_path_global, task_id, f"Moved to **{res['changed_status']}**." + (f" {data['reason']}" if data.get("reason") else ""),
                      _editor(request))
        return JSONResponse({"updated": True, "task_id": task_id, "updated_at": res["updated_at"]})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_task_reorder(request: Request) -> JSONResponse:
    """POST /tasks/reorder {ids: [...]} — put those cards in that order, with the priorities they already hold."""
    from total_recall import task_ops
    try:
        data = await request.json()
        ids = data.get("ids") if isinstance(data, dict) else None
        if not isinstance(ids, list):
            return JSONResponse({"error": "ids is a list of card ids"}, status_code=422)
        person = _person(request)
        conn = _conn()
        try:
            # a person scoped to some projects reorders only the cards they can see
            ids = [str(i) for i in ids if _people.sees(person, ((task_ops.get(conn, str(i)) or {}).get("metadata") or {}).get("project"))]
            return JSONResponse({"changed": task_ops.reorder(conn, ids)})
        finally:
            conn.close()
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


# ── A person's own model (Settings › AI model): the board sends the choice with each request that asks a model, in three
# headers. The key lives in that person's browser; the server uses it for that one request and never stores or logs it. ──────────
class _PersonModel:
    """The model this request asks with: the person's own (headers), or None for the board's (TOTAL_RECALL_LLM_*)."""

    def __init__(self, request: Request):
        from total_recall import llm
        h = request.headers
        self.provider = (h.get("x-tr-ai-provider") or "").strip()
        self.key = h.get("x-tr-ai-key") or ""
        self.ask, self.name, self.errors = None, "", []
        if self.provider and self.provider != "host":
            ask, self.name = llm.for_person(self.provider, h.get("x-tr-ai-model") or "", self.key)   # ValueError: a 422

            def wrapped(msgs, _ask=ask):
                try:
                    return _ask(msgs)
                except Exception as exc:
                    self.errors.append(self.clean(str(exc)))
                    raise
            self.ask = wrapped

    _SAY = {401: "The provider refused the key (401): check you pasted all of it, and that it is a key for this provider.",
            403: "The provider says this key may not use that model (403).",
            404: "The provider does not know that model name (404): use the name exactly as the provider lists it.",
            429: "The provider says too many requests, or no credit left on this key (429).",
            529: "The provider is overloaded right now (529): try again in a minute."}

    def clean(self, text: str) -> str:
        """An error message a person can act on, without the key in it (providers sometimes echo part of it)."""
        m = re.match(r"model endpoint (\d{3})", text or "")
        if m and int(m.group(1)) in self._SAY:
            return self._SAY[int(m.group(1))]
        if self.key:
            text = text.replace(self.key, "…")
            if len(self.key) > 12:
                text = text.replace(self.key[:12], "…")
        return text[:300]


async def route_settings(request: Request) -> JSONResponse:
    """GET /settings — the board's settings everyone reads (its epics). PUT /settings/epics {epics: {code: name}} — the host changes them."""
    from total_recall import board_settings as _bs
    from total_recall import leaders as _leaders
    from total_recall import proof as _proof
    if request.method == "GET":
        person = _person(request)
        links = {p: v for p, v in _bs.all_board_links(_db_path_global).items() if _people.sees(person, p)}
        from total_recall import served as _served
        # served: the host's local port -> served port, so every viewer's board rewrites the host's localhost links the same way
        return JSONResponse({"epics": _bs.get(_db_path_global, "epics", {}), "links": links, "link_kinds": _bs.LINK_KINDS,
                             "served": _served.ports(), "leaderboard": _leaders.is_on(_db_path_global), "proof": _proof.is_on(_db_path_global)})
    try:
        data = await request.json()
        epics = _bs.clean_epics((data or {}).get("epics"))
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    _bs.put(_db_path_global, "epics", epics, _actor(request, None))
    return JSONResponse({"epics": epics})


# ── The weekly leaderboard (total_recall.leaders) ──
async def route_leaderboard(request: Request) -> JSONResponse:
    """GET /leaderboard[?period=month&at=2026-12&project=&tz=Europe/Dublin&by=finished]: a week, month or year on the boards this person sees."""
    from starlette.concurrency import run_in_threadpool

    from total_recall import leaders as _leaders
    q = request.query_params
    try:
        return JSONResponse(await run_in_threadpool(_leaders.leaderboard, _db_path_global, q.get("week"), q.get("project") or None,
                                                    _person(request), q.get("tz"), q.get("by"), None, q.get("period"), q.get("at")))
    except _leaders.LeadersError as exc:
        return JSONResponse({"error": str(exc)}, status_code=_leaders.status_of(exc))


async def route_leaderboard_setting(request: Request) -> JSONResponse:
    """PUT /settings/leaderboard {on: true|false} — an admin shows or hides the leaderboard for the whole installation."""
    from total_recall import board_settings as _bs
    from total_recall import leaders as _leaders
    try:
        on = (await request.json())["on"]
        if not isinstance(on, bool):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        return JSONResponse({"error": "Send {\"on\": true} or {\"on\": false}."}, status_code=422)
    _bs.put(_db_path_global, _leaders.SETTING, {"on": on}, _actor(request, None))
    return JSONResponse({"leaderboard": on})


async def route_board_links(request: Request) -> JSONResponse:
    """PUT /settings/links/{project} {links: [{kind, label, url, note?}]} — an admin, or the board's creator, sets its links."""
    from total_recall import board_settings as _bs
    from total_recall import boards as _boards
    project = request.path_params["project"]
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", project):
        return JSONResponse({"error": "That is not a board name."}, status_code=422)
    if not _boards.may_set_links(_db_path_global, _person(request), project):
        return JSONResponse({"error": "Only the person who created this board, or an admin, sets its links."}, status_code=403)
    try:
        data = await request.json()
        links = _bs.clean_links((data or {}).get("links"))
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    _bs.put(_db_path_global, _bs.links_key(project), links, _actor(request, None))
    return JSONResponse({"project": project, "links": links})


async def route_boards(request: Request) -> JSONResponse:
    """GET /boards[?archived=1] — the boards this person sees (made here or holding cards), with counts and whether they may create one.
    POST /boards {title, name?, description?, share_with?} — create an empty board (maintainers and admins; share_with: admins only)."""
    from total_recall import boards as _boards
    person = _person(request)
    if request.method == "GET":
        archived = request.query_params.get("archived") in ("1", "true", "yes")
        return JSONResponse({"boards": _boards.list_boards(_db_path_global, person, archived=archived),
                             "can_create": _boards.may_create(person), "can_share": person.get("role") == _people.ADMIN})
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("send {title, name?, description?}")
        board = _boards.create(_db_path_global, person, str(data.get("title") or ""), data.get("name") or None,
                               data.get("description") or "", data.get("share_with"))
    except _boards.Refused as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except _boards.Conflict as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return JSONResponse({"board": board})


async def route_board_change(request: Request) -> JSONResponse:
    """PATCH /boards/{name} {title?, description?, archived?} — its creator or an admin changes a board. There is no delete:
    archiving takes it out of the picker and its cards stay."""
    from total_recall import boards as _boards
    name = request.path_params["name"]
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("send {title?, description?, archived?, requests?}")
        board = _boards.update(_db_path_global, _person(request), name, title=data.get("title"), description=data.get("description"),
                               archived=None if data.get("archived") is None else bool(data.get("archived")),
                               requests=data.get("requests"))
    except KeyError:
        return JSONResponse({"error": "Not found"}, status_code=404)
    except _boards.Refused as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return JSONResponse({"board": board})


async def route_board_access(request: Request) -> JSONResponse:
    """GET /boards/{name}/access — who sees this board and why (everyone who sees it may ask; logins only for its managers).
    PATCH {add?: [login], remove?: [login]} or PUT {people: [login]} — its creator or an admin shares it with people already on
    the People page. Inviting someone new stays on the People page (admins)."""
    from total_recall import boards as _boards
    name, person = request.path_params["name"], _person(request)
    try:
        if request.method == "GET":
            return JSONResponse(_boards.access(_db_path_global, person, name))
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("send {add?: [login], remove?: [login]} or {people: [login]}")
        if request.method == "PUT":
            if "people" not in data:
                raise ValueError("send {people: [login, ...]}: the people this board is shared with")
            return JSONResponse(_boards.set_access(_db_path_global, person, name, exactly=data.get("people") or []))
        return JSONResponse(_boards.set_access(_db_path_global, person, name, add=data.get("add"), remove=data.get("remove")))
    except KeyError:
        return JSONResponse({"error": "Not found"}, status_code=404)
    except _boards.Refused as exc:
        return JSONResponse({"error": str(exc)}, status_code=403)
    except (_boards.Conflict, _people.LastAdmin) as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)


async def route_roles(request: Request) -> JSONResponse:
    """GET /roles — each role's name and one plain line of what it can do, and what "every board" means. The UI uses these words."""
    return JSONResponse({"roles": _people.role_info(), "scopes": _people.SCOPES})


async def route_ai_test(request: Request) -> JSONResponse:
    """POST /ai/test — ask the chosen model for a one-line JSON reply: proves the key, the model name and the network."""
    import time as _t

    from starlette.concurrency import run_in_threadpool

    from total_recall import llm
    try:
        pm = _PersonModel(request)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    if pm.ask is None:
        found = llm.from_env()
        if not found:
            return JSONResponse({"ok": False, "error": "This board has no model of its own (TOTAL_RECALL_LLM_MODEL). Choose your own above."})
        pm.ask, pm.name = found
    t0 = _t.time()
    try:
        reply = await run_in_threadpool(pm.ask, [{"role": "system", "content": 'Reply with JSON {"ok": true} and nothing else.'},
                                                 {"role": "user", "content": "Are you there?"}])
    except Exception as exc:
        return JSONResponse({"ok": False, "model": pm.name, "error": pm.clean(str(exc))})
    ok = bool((llm.extract_json(reply) or {}).get("ok"))
    return JSONResponse({"ok": ok, "model": pm.name, "ms": int((_t.time() - t0) * 1000),
                         **({} if ok else {"error": "The model answered, but not with the JSON asked for: " + pm.clean(reply or "")[:120]})})


async def route_task_draft(request: Request) -> JSONResponse:
    """POST /tasks/draft {sentence, project} — a card drafted from one sentence. Nothing is saved: the board shows it for a person to accept."""
    from starlette.concurrency import run_in_threadpool

    from total_recall import task_draft
    try:
        data = await request.json()
        pm = _PersonModel(request)
        out = await run_in_threadpool(task_draft.draft, str(data.get("sentence", "")), str(data.get("project") or ""), pm.ask, pm.name)
        if pm.errors:
            out["model_error"] = pm.errors[-1]
        return JSONResponse(out)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_task_groom(request: Request) -> JSONResponse:
    """POST /tasks/{id}/groom {action} — duplicates | accept | split: suggestions about one card; nothing is changed."""
    from starlette.concurrency import run_in_threadpool

    from total_recall import task_draft, task_ops
    try:
        task_id, action = request.path_params["task_id"], str((await request.json()).get("action", ""))
        try:
            pm = _PersonModel(request)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        conn = _conn()
        try:
            tasks = task_ops.list_(conn, limit=100000)
        finally:
            conn.close()
        person = _person(request)
        tasks = [t for t in tasks if _people.sees(person, (t.get("metadata") or {}).get("project"))]   # duplicates only among cards they see
        task = next((t for t in tasks if t["id"] == task_id), None)
        if task is None:
            return JSONResponse({"error": "no such card"}, status_code=404)
        if action == "duplicates":
            return JSONResponse({"duplicates": task_draft.duplicates(tasks, task_id)})
        if action == "accept":
            line = await run_in_threadpool(task_draft.accept_line, task, pm.ask)
            return JSONResponse({"accept": line, "model": bool(line), **({"model_error": pm.errors[-1]} if pm.errors else {})})
        if action == "split":
            parts = await run_in_threadpool(task_draft.split, task, pm.ask)
            return JSONResponse({"cards": parts, "model": parts is not None, **({"model_error": pm.errors[-1]} if pm.errors else {})})
        return JSONResponse({"error": "action is duplicates, accept or split"}, status_code=400)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_task_history(request: Request) -> JSONResponse:
    """GET /tasks/{id}/history — earlier titles and descriptions of a card, newest first."""
    from total_recall import task_ops
    try:
        conn = _conn()
        try:
            return JSONResponse({"revisions": task_ops.history(conn, request.path_params["task_id"])})
        finally:
            conn.close()
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_task_delete(request: Request) -> JSONResponse:
    """DELETE /tasks/{id} — the card, its files and its comments."""
    from total_recall import task_files as _tf
    from total_recall import task_notes as _tn
    from total_recall import task_ops
    try:
        task_id = request.path_params["task_id"]
        conn = _conn()
        try:
            gone = task_ops.delete(conn, task_id)
        finally:
            conn.close()
        _tf.remove_for_task(_db_path_global, task_id)
        _tn.remove_for_task(_db_path_global, task_id)
        return JSONResponse({"deleted": gone})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_board(request: Request) -> HTMLResponse:
    """GET /board — the backlog board: light or dark, large type, screenshots and vision links on every card."""
    return HTMLResponse(headers={"Cache-Control": "no-store"}, content=(_HERE / "board.html").read_text(encoding="utf-8"))


async def route_proposal(request: Request) -> HTMLResponse:
    """GET /proposals/{name} — a decision proposal page from tools/proposals/ (owners only, like /vision)."""
    name = request.path_params["name"]
    if not re.fullmatch(r"[a-z0-9-]{1,60}", name):
        return HTMLResponse("Not found", status_code=404)
    f = _HERE / "proposals" / f"{name}.html"
    if not f.is_file():
        return HTMLResponse("Not found", status_code=404)
    return HTMLResponse(headers={"Cache-Control": "no-store"}, content=f.read_text(encoding="utf-8"))


async def route_ladder(request: Request) -> JSONResponse:
    """GET /ladder[?project=] — the trust ladder (total_recall.task_trust), for the board."""
    from total_recall import task_trust as _tt
    return _per_project(request, lambda p: _tt.ladder(_db_path_global, p))


async def route_people(request: Request) -> JSONResponse:
    """GET /people — everyone on the board (admins only). POST /people {name, role, projects, login?} — add someone; the answer
    carries their personal link once (only a hash of it is kept)."""
    cfg = _signin.config()
    if request.method == "GET":
        waiting = _signin.claims(_db_path_global) if cfg["on"] else {}
        rows = [{**p, "claim": waiting.get(p["login"])} for p in _people.list_people(_db_path_global)]
        return JSONResponse({"people": rows, "roles": list(_people.ROLES), "role_info": _people.role_info(),
                             "signin": {"on": cfg["on"], "methods": cfg["methods"], "mail": bool(cfg["smtp"]), "url": cfg["public"] or None},
                             "open_door": _people.open_door()})
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("send {name, role, projects or scope, email? or login?}")
        projects = "*" if data.get("scope") == "all" else data.get("projects")
        if "projects" not in data and data.get("scope") != "all":
            # A missing field used to mean every board: an invite that forgets it must not open every board by accident.
            # (An explicit null still means every board, as the API has always said.)
            raise ValueError("Say which boards this person sees: projects [names], or scope \"all\" for every board.")
        email = None
        if data.get("email") not in (None, ""):
            email = _people.normal_email(data.get("email"))
            if not email:
                raise ValueError("That is not an email address.")
        # Invited by email while sign-in with a verified email is set up: they sign in, so no personal link is made (an agent token can be).
        by_email = bool(email) and cfg["on"]
        person, token = _people.add_person(_db_path_global, data.get("name", ""), data.get("role", _people.VIEWER), projects,
                                           email or data.get("login"), _actor(request, None), link=not by_email)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    if by_email and email:
        emailed = bool(cfg["smtp"])
        if emailed:
            inviter, nm = _person(request).get("name") or "", person.get("name", "")
            _signin.background(lambda: _signin.send_invite(_db_path_global, email, nm, inviter))
        return JSONResponse({"person": person, "signin": {"url": cfg["public"], "emailed": emailed,
                                                          "text": _signin.invite_text(cfg, person.get("name", ""), email)}})
    link = _join_link(request, token or "")
    return JSONResponse({"person": person, "link": link, "invite": invite_message(person.get("name", ""), link)})


async def route_person(request: Request) -> JSONResponse:
    """PATCH /people/{login} {role?, projects?, name?, email?}; DELETE /people/{login}; POST /people/{login}/link: a new link (the old one
    stops); POST /people/{login}/claim {approve}: approve or reject a link-only person's request to move to a verified email."""
    login = request.path_params["login"]
    try:
        if request.method == "DELETE":
            return JSONResponse({"removed": _people.remove_person(_db_path_global, login)})
        if request.url.path.endswith("/claim"):
            # A link-only person asked to move to a verified email no admin had set: approve (the row moves) or reject.
            data = await request.json()
            if not isinstance(data, dict) or not isinstance(data.get("approve"), bool):
                raise ValueError("send {approve: true, email: <the address you approve>} or {approve: false}")
            try:
                moved = _signin.decide_claim(_db_path_global, login, data["approve"], data.get("email") if isinstance(data.get("email"), str) else None)
            except _signin.SignInError as exc:
                return JSONResponse({"error": str(exc)}, status_code=409)
            return JSONResponse({"person": moved, "approved": data["approve"]})
        if request.url.path.endswith("/link"):
            link = _join_link(request, _people.new_link(_db_path_global, login))
            who = _people.by_login(_db_path_global, login) or {}
            # For someone who signs in with their email, this is an agent token: for their agents and scripts, not for a browser.
            agent = not _people.is_link_login(login) and _signin.config()["on"]
            return JSONResponse({"link": link, "invite": invite_message(who.get("name", ""), link), "agent": agent})
        data = await request.json()
        projects = "*" if data.get("scope") == "all" else data.get("projects", "keep")
        email = data.get("email") if isinstance(data.get("email"), str) else None
        return JSONResponse({"person": _people.update_person(_db_path_global, login, data.get("role"), projects, data.get("name"), email)})
    except KeyError:
        return JSONResponse({"error": "No such person"}, status_code=404)
    except _people.LastAdmin as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)


def _join_link(request: Request, token: str) -> str:
    """The personal link to send. TR_BOARD_PUBLIC_URL (the address other people open, e.g. the Tailscale one) wins: a link
    made at the desk would otherwise name 127.0.0.1, which works on no one else's machine."""
    public = os.environ.get("TR_BOARD_PUBLIC_URL", "").strip().rstrip("/")
    if public:
        return f"{public}/join?t={token}"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost:7331"
    scheme = request.headers.get("x-forwarded-proto") or request.url.scheme
    return f"{scheme}://{host}/join?t={token}"


# ── The loop service on the host (tools/loopd.py), for admins: its state, its buttons, and backups. The board's server reaches it at
# TR_LOOPD_URL with the loop service's token TR_LOOPD_TOKEN (both from the host's setup; see docs/LEAVE-THE-DESK.md). ───────────────
_LOOP_ACTIONS = {"start": "/api/start", "stop": "/api/stop", "pause": "/api/pause", "resume": "/api/resume", "away": "/api/away"}


def _loopd(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    import urllib.error
    import urllib.request
    base, token = os.environ.get("TR_LOOPD_URL", "").rstrip("/"), os.environ.get("TR_LOOPD_TOKEN", "").strip()
    if not base or not token:
        return 503, {"error": "The loop service is not connected to this board (TR_LOOPD_URL and TR_LOOPD_TOKEN).", "configured": False}
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body or {}).encode() if method != "GET" else None,
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {"error": f"the loop service answered {e.code}"}
    except (OSError, ValueError) as exc:
        return 502, {"error": f"The loop service does not answer ({exc.__class__.__name__}). Is it running? systemctl --user status total-recall-loopd",
                     "configured": True}


async def route_loop(request: Request) -> JSONResponse:
    """GET /loop — the loop service's state (admins). POST /loop/{start|stop|pause|resume|away} — press its buttons."""
    import asyncio
    action = request.path_params.get("action")
    if request.method == "GET":
        code, st = await asyncio.to_thread(_loopd, "GET", "/api/status")
        if code == 200:
            st = {k: st.get(k) for k in ("running", "paused", "waiting", "autonomy", "autonomy_text", "minutes_today", "daily_limit", "away",
                                         "projects", "runs", "run", "prompts", "now")}
            st["configured"] = True
        return JSONResponse(st, status_code=code)
    if action not in _LOOP_ACTIONS:
        return JSONResponse({"error": "No such action"}, status_code=404)
    try:
        body = await request.json()
    except Exception:
        body = {}
    code, out = await asyncio.to_thread(_loopd, "POST", _LOOP_ACTIONS[action], body if isinstance(body, dict) else {})
    return JSONResponse(out, status_code=code)


async def route_backups(request: Request) -> JSONResponse:
    """GET /backups — the backups kept and the timer (admins). POST /backups — take one now."""
    import asyncio
    if request.method == "GET":
        code, out = await asyncio.to_thread(_loopd, "GET", "/api/backups")
    else:
        code, out = await asyncio.to_thread(_loopd, "POST", "/api/backup", {})
    return JSONResponse(out, status_code=code)


async def route_prompt(request: Request) -> JSONResponse:
    """POST /prompts {text, project, tier} — send a prompt to the Claude on this computer, from the board, in one step.

    The prompt becomes a card (kind prompt, prompt_state requested) signed with the key the loop service holds; the loop service
    runs only signed prompt cards, so nobody who merely reaches the Hive can make this computer run anything. Only a person
    allowed to prompt (the host and admins) gets here: BoardAccess refuses the rest."""
    from total_recall import prompt_sign, task_ops
    if not _people.can(_person(request), "prompt"):
        return JSONResponse({"error": "Only the host or an admin can send prompts to this computer."}, status_code=403)
    k = prompt_sign.key()
    if not k:
        return JSONResponse({"error": "Prompts from the board need the loop service on this computer (scripts/leave-desk install, in a clone of total-recall), "
                                      "and the board needs its key (TR_PROMPT_KEY_FILE). Nothing was sent."}, status_code=503)
    try:
        data = await request.json()
    except Exception:
        data = {}
    text, project, tier = str(data.get("text") or "").strip(), str(data.get("project") or "").strip(), str(data.get("tier") or "capable")
    if not text or len(text) > 4000:
        return JSONResponse({"error": "Write what you want done (at most 4000 characters)."}, status_code=422)
    if not project or tier not in ("capable", "frontier"):
        return JSONResponse({"error": "Say which repository, and capable or frontier."}, status_code=422)
    who = _actor(request, None)
    first = " ".join(text.split())
    conn = _conn()
    try:
        cid = task_ops.add(conn, "PROMPT: " + first[:90] + ("…" if len(first) > 90 else ""),
                           f"**Prompt** sent from the board by {who}, for the {tier} model in `{project}`.\n\n{text}\n\n"
                           "**Accept.** The answer is on this card's timeline.", 900,
                           {"project": project, "kind": "prompt", "sprint": "later", "prompt_state": "requested", "prompt_text": text,
                            "prompt_tier": tier, "prompt_by": who, "created_by": who})
        task_ops.update(conn, cid, metadata={"prompt_sig": prompt_sign.sign(k, cid, project, tier, text)}, editor=who)
    finally:
        conn.close()
    return JSONResponse({"card": cid, "state": "requested"})


class _Hidden(Exception):
    pass


def _scopes(request: Request) -> list[str | None]:
    """The projects a list call covers for this caller: the one asked for, every project ([None]) for someone who sees
    them all, or each project a scoped person may see. Asking for a project you may not see raises _Hidden (a 404)."""
    person, asked = _person(request), request.query_params.get("project") or None
    if asked is not None:
        if not _people.sees(person, asked):
            raise _Hidden(asked)
        return [asked]
    return [None] if person.get("projects") is None else list(person["projects"])


def _merged(parts: list[dict]) -> dict:
    """Join per-project answers of one shape: lists are joined, numbers added, anything else taken from the first."""
    if len(parts) == 1:
        return parts[0]
    out: dict = {}
    for part in parts:
        for k, v in part.items():
            if k not in out:
                out[k] = (list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v)
            elif isinstance(v, list):
                out[k].extend(v)
            elif isinstance(v, (int, float)) and not isinstance(v, bool) and k != "at":
                out[k] += v
            elif isinstance(v, dict) and all(isinstance(x, (int, float)) for x in v.values()):
                for kk, vv in v.items():
                    out[k][kk] = out[k].get(kk, 0) + vv
    return out


def _per_project(request: Request, fn) -> JSONResponse:
    try:
        return JSONResponse(_merged([fn(p) for p in _scopes(request)] or [fn("\x00none")]))
    except _Hidden:
        return JSONResponse({"error": "Not found"}, status_code=404)


async def route_export(request: Request):
    """GET /export?project=&fmt=json|markdown — a board's whole record to download (total_recall.board_export). A person whose
    access is limited to some boards must name one of them."""
    from starlette.responses import PlainTextResponse

    from total_recall import board_export as _bx
    project = request.query_params.get("project") or None
    person = _person(request)
    if person.get("projects") is not None:
        if not project:
            return JSONResponse({"error": "Choose a board"}, status_code=422)
        if not _people.sees(person, project):
            return JSONResponse({"error": "Not found"}, status_code=404)
    data = _bx.export(_db_path_global, project)
    stem = "total-recall-" + (re.sub(r"[^A-Za-z0-9._-]+", "-", project) if project else "all") + _t_stamp()
    if request.query_params.get("fmt") == "markdown":
        return PlainTextResponse(_bx.markdown(data), media_type="text/markdown; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{stem}.md"'})
    return JSONResponse(data, headers={"Content-Disposition": f'attachment; filename="{stem}.json"'})


def _t_stamp() -> str:
    import time as _t
    return _t.strftime("-%Y%m%d")


async def route_pilot(request: Request) -> JSONResponse:
    """GET /pilot[?project=&days=14] — the pilot report's six numbers (total_recall.pilot)."""
    import time as _t

    from total_recall import pilot as _pilot
    try:
        days = max(1, min(365, int(request.query_params.get("days") or 14)))
    except ValueError:
        days = 14
    if _person(request).get("projects") is not None and not request.query_params.get("project"):
        return JSONResponse({"error": "Choose a project"}, status_code=422)
    return _per_project(request, lambda p: _pilot.report(_db_path_global, p, _t.time() - days * 86400))


async def route_presence(request: Request) -> JSONResponse:
    """POST /presence — one more minute in the inbox for this person (at most one a minute); the pilot report reads it."""
    from total_recall import pilot as _pilot
    person = _person(request)
    return JSONResponse({"minutes": _pilot.note_presence(_db_path_global, person.get("login") or person.get("name") or "host")})


async def route_inbox(request: Request) -> JSONResponse:
    """GET /inbox[?project=&for=me] — what waits on a person, most freeing first (total_recall.task_inbox). Each item says whether it
    is addressed to the caller (``for_me``: metadata.for, or @their name in the title or the question); ``for=me`` keeps only those."""
    from total_recall import task_inbox as _ti
    person, only = _person(request), request.query_params.get("for") == "me"
    return _per_project(request, lambda p: _ti.for_person(_ti.inbox(_db_path_global, p), person, only))


async def route_groom(request: Request) -> JSONResponse:
    """GET /groom[?project=] — the grooming agent's queue: cards to refine, re-rank, give a second opinion or let go."""
    from total_recall import task_inbox as _ti
    return _per_project(request, lambda p: {"queue": _ti.groom_queue(_db_path_global, p), "lenses": _ti.LENSES})


async def route_nightshift(request: Request) -> JSONResponse:
    """GET /nightshift[?nights=14] — the night shift's latest summary.json and the last nights' statuses (total_recall.nightshift_state).
    The folder is TR_NIGHTSHIFT_DIR; inside Docker it must be mounted (docs/NIGHT-SHIFT.md). Owners only."""
    from total_recall import nightshift_state as _ns
    if _person(request).get("projects") is not None:
        return JSONResponse({"error": "Not found"}, status_code=404)
    try:
        n = max(1, min(int(request.query_params.get("nights", "14")), 60))
    except ValueError:
        return JSONResponse({"error": "nights must be a whole number"}, status_code=422)
    return JSONResponse(_ns.read_state(None, n))


async def route_insights(request: Request) -> JSONResponse:
    """GET /insights[?project=&days=14] — decision wait, lead and cycle time, per agent (total_recall.task_insights)."""
    import time as _t

    from total_recall import task_insights as _ins
    try:
        days = max(1, min(365, int(request.query_params.get("days") or 14)))
    except ValueError:
        days = 14
    if _person(request).get("projects") is not None and not request.query_params.get("project"):
        return JSONResponse({"error": "Choose a project"}, status_code=422)   # the numbers are per project; they do not add up
    return _per_project(request, lambda p: _ins.insights(_db_path_global, p, _t.time() - days * 86400))


async def route_prs(request: Request) -> JSONResponse:
    """GET /prs[?project=] — the merge queue (total_recall.merge_queue): whoever sees every board also gets the pull requests no card names."""
    from total_recall import merge_queue, task_ops
    try:
        scopes = _scopes(request)
    except _Hidden:
        return JSONResponse({"error": "Not found"}, status_code=404)
    conn = _conn()
    try:
        cards = [c for p in scopes for c in task_ops.list_(conn, None, 10_000, p)]
    finally:
        conn.close()
    return JSONResponse(merge_queue.read(_db_path_global, [c for c in cards if c.get("status") != "rejected"], scopes == [None]))


async def route_task_similar(request: Request) -> JSONResponse:
    """POST /tasks/similar {title, description?} — the cards this person sees that read like the one they are writing (total_recall.similar)."""
    from starlette.concurrency import run_in_threadpool

    from total_recall import similar as _similar
    try:
        data = await request.json()
        title = str(data.get("title") or "").strip()
    except (ValueError, AttributeError):
        title = ""
    if not title:
        return JSONResponse({"error": "title required"}, status_code=422)
    return JSONResponse({"similar": await run_in_threadpool(_similar.similar, _db_path_global, title, str(data.get("description") or ""), _person(request))})


async def route_loose_ends(request: Request) -> JSONResponse:
    """GET /loose-ends[?project=] — cards whose status is probably not true any more (total_recall.proof).
    POST {key, ids?, project?} puts a group right as one bulk change; POST /loose-ends/undo {batch} takes it back. Admins only."""
    from starlette.concurrency import run_in_threadpool

    from total_recall import bulk, proof
    person = _person(request)
    if request.method == "GET":
        project = request.query_params.get("project") or None
        if project and not _people.sees(person, project):
            return JSONResponse({"error": "Not found"}, status_code=404)
        return JSONResponse(await run_in_threadpool(proof.loose_ends, _db_path_global, project, person))
    if person.get("role") != _people.ADMIN or person.get("projects") is not None:
        return JSONResponse({"error": "Changing many cards at once is for the board's admins."}, status_code=403)
    try:
        data = await request.json()
        if request.url.path.endswith("/undo"):
            return JSONResponse(await run_in_threadpool(bulk.undo, _db_path_global, str(data["batch"]), _editor(request)))
        return JSONResponse(await run_in_threadpool(proof.tidy, _db_path_global, data.get("key"), _editor(request), data.get("ids"),
                                                    data.get("project") or None, person, True))
    except (proof.ProofError, bulk.BulkError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    except (KeyError, ValueError, AttributeError, TypeError):
        return JSONResponse({"error": "send {key, ids?, project?}, or {batch} to undo"}, status_code=422)


async def route_proof_setting(request: Request) -> JSONResponse:
    """PUT /settings/proof {on: true|false} — an admin says whether an AI needs proof on a card before it can close it."""
    from total_recall import board_settings as _bs
    from total_recall import proof
    try:
        on = (await request.json())["on"]
        if not isinstance(on, bool):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        return JSONResponse({"error": "Send {\"on\": true} or {\"on\": false}."}, status_code=422)
    _bs.put(_db_path_global, proof.SETTING, {"on": on}, _actor(request, None))
    return JSONResponse({"proof": on})


async def route_shelf(request: Request) -> JSONResponse:
    """POST /shelf {days, project, apply} — list (or, with apply, move) open cards nobody touched for that many days to the later shelf."""
    from total_recall import task_inbox as _ti
    try:
        data = await request.json()
        if not _people.sees(_person(request), data.get("project") or None):   # a scoped person shelves only their own projects
            return JSONResponse({"error": _people.REFUSAL}, status_code=403)
        # days 0 is refused by shelve() (a 422), not read as the default 30 (card 737e4237)
        moved = _ti.shelve(_db_path_global, int(_ti.SHELF_DAYS if data.get("days") is None else data["days"]), data.get("project") or None, bool(data.get("apply")),
                           None, _actor(request, None))
        return JSONResponse({"applied": bool(data.get("apply")), "count": len(moved), "cards": moved})
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)


async def route_unshelve(request: Request) -> JSONResponse:
    """POST /tasks/{id}/unshelve — bring a card back from the later shelf."""
    from total_recall import task_inbox as _ti
    ok = _ti.unshelve(_db_path_global, request.path_params["task_id"], _actor(request, None))
    return JSONResponse({"ok": ok}, status_code=200 if ok else 404)


async def route_portfolio(request: Request):
    """GET /portfolio — the teams and boards this person sees, side by side (tools/portfolio.html); /portfolio.json is its data
    (total_recall.teams.portfolio): open work, decisions waiting, requests between teams and the dependencies between boards."""
    from total_recall import teams as _teams
    if request.url.path.endswith(".json"):
        return JSONResponse(_teams.portfolio(_db_path_global, _person(request)))
    return HTMLResponse(headers={"Cache-Control": "no-store"}, content=(_HERE / "portfolio.html").read_text(encoding="utf-8"))


async def route_teams(request: Request) -> JSONResponse:
    """GET /teams — the teams this person sees, with their boards and members (total_recall.teams).
    POST {title, name?, description?, boards?, members?, leads?} — an admin makes a team (Settings › Teams)."""
    from total_recall import teams as _teams
    if request.method == "POST":
        try:
            data = await request.json()
            if not isinstance(data, dict):
                raise ValueError("send {title, name?, description?, boards?, members?, leads?}")
            team = _teams.create_team(_db_path_global, _person(request), str(data.get("title") or ""), data.get("name") or None,
                                      data.get("description") or "", data.get("boards"), data.get("members"), data.get("leads"))
        except Exception as exc:
            return _team_error(exc)
        return JSONResponse({"team": team})
    return JSONResponse({"teams": _teams.list_teams(_db_path_global, _person(request))})


def _team_error(exc: Exception) -> JSONResponse:
    from total_recall import teams as _teams
    if isinstance(exc, _teams.Refused):
        return JSONResponse({"error": str(exc)}, status_code=403)
    if isinstance(exc, _teams.Conflict):
        return JSONResponse({"error": str(exc)}, status_code=409)
    if isinstance(exc, KeyError):
        return JSONResponse({"error": "Not found"}, status_code=404)
    if isinstance(exc, (ValueError, TypeError)):
        return JSONResponse({"error": str(exc)}, status_code=422)
    raise exc


async def route_team(request: Request) -> JSONResponse:
    """PATCH /teams/{name} {title?, description?, add_boards?, remove_boards?, add_members?, remove_members?, add_leads?,
    remove_leads?} — boards, title and leads are an admin's; members also a lead's. DELETE — an admin removes the team."""
    from total_recall import teams as _teams
    name, who = request.path_params["name"], _person(request)
    try:
        if request.method == "DELETE":
            if not _teams.delete_team(_db_path_global, who, name):
                raise KeyError(name)
            return JSONResponse({"ok": True})
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("send the changes as an object")
        team = _teams.change_team(_db_path_global, who, name, data.get("title"), data.get("description"), data.get("add_boards"),
                                  data.get("remove_boards"), data.get("add_members"), data.get("remove_members"),
                                  data.get("add_leads"), data.get("remove_leads"))
    except Exception as exc:
        return _team_error(exc)
    return JSONResponse({"team": team})


def _hook_error(exc: Exception) -> JSONResponse:
    from total_recall import board_hooks as _bh
    if isinstance(exc, _bh.Refused):
        return JSONResponse({"error": str(exc)}, status_code=403)
    if isinstance(exc, KeyError):
        return JSONResponse({"error": "Not found"}, status_code=404)
    if isinstance(exc, (ValueError, TypeError)):
        return JSONResponse({"error": str(exc)}, status_code=422)
    raise exc


async def route_board_hooks(request: Request) -> JSONResponse:
    """GET /boards/{name}/webhooks — this board's webhooks and their last deliveries. POST {url, kinds?} — add one; the answer
    holds its secret, once (total_recall.board_hooks). Its creator, an admin or a lead of its team."""
    from total_recall import board_hooks as _bh
    name, who = request.path_params["name"], _person(request)
    try:
        if request.method == "POST":
            data = await request.json()
            if not isinstance(data, dict):
                raise ValueError("send {url, kinds?}")
            return JSONResponse({"webhook": await asyncio.to_thread(_bh.add, _db_path_global, who, name, data.get("url"), data.get("kinds"))})
        return JSONResponse({"webhooks": _bh.list_hooks(_db_path_global, who, name)})
    except Exception as exc:
        return _hook_error(exc)


async def route_board_hook(request: Request) -> JSONResponse:
    """PATCH /boards/{name}/webhooks/{id} {paused?, kinds?, url?} · DELETE · POST /boards/{name}/webhooks/{id}/test."""
    from total_recall import board_hooks as _bh
    name, hook_id, who = request.path_params["name"], request.path_params["hook_id"], _person(request)
    try:
        if request.url.path.endswith("/test"):
            return JSONResponse(await asyncio.to_thread(_bh.send_test, _db_path_global, who, name, hook_id))
        if request.method == "DELETE":
            return JSONResponse({"ok": _bh.remove(_db_path_global, who, name, hook_id)})
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("send {paused?, kinds?, url?}")
        return JSONResponse({"webhook": await asyncio.to_thread(_bh.change, _db_path_global, who, name, hook_id, data.get("paused"),
                                                                 data.get("kinds"), data.get("url"))})
    except Exception as exc:
        return _hook_error(exc)


async def route_request_boards(request: Request) -> JSONResponse:
    """GET /request-boards[?exclude=board] — where this person may ask for work: the open boards of every team (teams.request_targets)."""
    from total_recall import teams as _teams
    return JSONResponse({"boards": _teams.request_targets(_db_path_global, _person(request), request.query_params.get("exclude") or "")})


async def route_vision(request: Request) -> HTMLResponse:
    """GET /vision — Total Recall's own vision and architecture page (tools/vision.html). Owners only: a guest is refused like any path off its list."""
    return HTMLResponse(headers={"Cache-Control": "no-store"}, content=(_HERE / "vision.html").read_text(encoding="utf-8"))


async def route_task_attach(request: Request) -> JSONResponse:
    """POST /tasks/{id}/attachments?name=shot.png[&caption=..] — the body is the file. GET lists them."""
    from total_recall import task_files as _tf
    task_id = request.path_params["task_id"]
    if request.method == "GET":
        return JSONResponse({"results": _tf.list_for(_db_path_global, task_id)})
    try:
        att = _tf.add(_db_path_global, task_id, request.query_params.get("name", ""), await request.body(),
                      request.query_params.get("caption", ""), _editor(request))
        return JSONResponse(att)
    except _tf.AttachmentError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)


async def route_task_comments(request: Request) -> JSONResponse:
    """GET /tasks/{id}/comments lists the timeline; POST {body, kind, author} adds to it."""
    from total_recall import task_notes as _tn
    task_id = request.path_params["task_id"]
    if request.method == "GET":
        return JSONResponse({"results": _tn.list_for(_db_path_global, task_id)})
    try:
        data = await request.json()
        return JSONResponse(_tn.add(_db_path_global, task_id, data.get("body", ""), _actor(request, data.get("author")), data.get("kind", "note")))
    except _tn.CommentError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)


async def route_task_act(request: Request) -> JSONResponse:
    """POST /tasks/{id}/act {action, text}: a person's choice on a card that waits on them (total_recall.task_actions): back to the
    agents, the later shelf, done, trash, restore, or something else in words."""
    from total_recall import task_actions as _ta
    try:
        data = await request.json()
        return JSONResponse(_ta.act(_db_path_global, request.path_params["task_id"], data.get("action", ""), data.get("text", ""),
                                    _actor(request, None)))
    except _ta.ActionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404 if str(exc) == "no such task" else 422)


async def route_task_let_go(request: Request) -> JSONResponse:
    """POST /tasks/{id}/let-go {reason?}: the holder's person or an admin ends the hold; the card is free to take again."""
    from total_recall import task_actions as _ta
    from total_recall import who as _who
    task_id = request.path_params["task_id"]
    try:
        data = await request.json()
    except ValueError:
        data = {}
    reason = " ".join(str((data if isinstance(data, dict) else {}).get("reason") or "").split())[:500]
    try:
        problem = _ta.may_let_go(_db_path_global, task_id, _who.CURRENT.get(), _person(request)["role"] == _people.ADMIN)
        if problem:
            return JSONResponse({"error": problem}, status_code=403)
        return JSONResponse(_ta.let_go(_db_path_global, task_id, _editor(request), reason))
    except _ta.ActionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404 if str(exc) == "no such task" else 409)


# ── Working on hundreds of cards: joining two that are the same work (task_join.py) ──────────────────────────────────────
async def route_task_join(request: Request) -> JSONResponse:
    """POST /tasks/{id}/join {into, reason?, dry_run?}: join this card into another of the same board; /join/undo takes it back."""
    from total_recall import task_join as _tj
    from total_recall import who as _who
    said = {"by": _editor(request), "me": _who.CURRENT.get(), "viewer": _person(request)}
    task_id = request.path_params["task_id"]
    try:
        if request.url.path.endswith("/undo"):
            return JSONResponse(_tj.undo(_db_path_global, task_id, **said))
        try:
            data = await request.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return JSONResponse({"error": "send JSON: {into: the card that stays}"}, status_code=422)
        return JSONResponse(_tj.join(_db_path_global, task_id, str(data.get("into") or ""), reason=str(data.get("reason") or ""),
                                     dry_run=data.get("dry_run") is True, **said))
    except _tj.JoinError as exc:
        return JSONResponse({"error": str(exc)}, status_code=exc.code)


async def route_task_decide(request: Request) -> JSONResponse:
    """POST /tasks/{id}/decide {choice, text} — answer a decision card: one of its options, or 'other' with what instead."""
    from total_recall import task_decisions as _td
    try:
        data = await request.json()
        task_id, person = request.path_params["task_id"], _person(request)
        if not _people.can(person, "decide"):
            # A guest's answer is a suggestion on the card's timeline: someone who may decide still decides.
            from total_recall import task_notes as _tn
            from total_recall import task_ops
            conn = _conn()
            try:
                card = task_ops.get(conn, task_id) or {}
            finally:
                conn.close()
            choice = str(data.get("choice", "")).strip()
            label = next((o.get("label", "") for o in ((card.get("metadata") or {}).get("options") or []) if o.get("key") == choice), "")
            words = str(data.get("text", "")).strip()
            body = _td.suggestion_body(choice, label, words)
            return JSONResponse({"suggested": True, "comment": _tn.add(_db_path_global, task_id, body, _actor(request, None), "note")})
        return JSONResponse({"decision": _td.decide(_db_path_global, task_id, data.get("choice", ""), data.get("text", ""), _actor(request, data.get("by")))})
    except _td.DecisionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    except Exception as exc:  # a suggestion with no words, or a card that is gone
        return JSONResponse({"error": str(exc)}, status_code=422)


def _prompts_ready() -> bool:
    """Can this board send prompts? Only when the loop service's signing key is readable here."""
    from total_recall import prompt_sign
    try:
        return bool(prompt_sign.key())
    except OSError:
        return False


def invite_message(name: str, link: str) -> str:
    """What the host sends: the link to open, and the one line that sets up their own machine and Claude Code."""
    return (f"Hi {name or 'there'}, you are invited to our Total Recall board, the backlog our coding agents and we work from.\n\n"
            f"1. Open your personal link (it is yours alone, so keep it to yourself): {link}\n"
            f"2. On the computer where you code, run this once. It finds or clones our repositories and connects your Claude Code:\n"
            f"   {join_line(link)}\n\n"
            "Then ask Claude Code to work the backlog, or run `tr-board inbox`. `total-recall doctor` checks your setup.")


def join_line(link: str) -> str:
    """The one line a teammate runs: uvx runs Total Recall without installing it first, and joins from their own link.
    TR_INSTALL_SPEC is where it comes from: the PyPI package by default, or a git URL (git+https://...) before a release."""
    spec = os.environ.get("TR_INSTALL_SPEC", "").strip() or "total-recall-board"
    if spec == "total-recall-board":
        return f"uvx total-recall-board join '{link}'"
    return f"uvx --from '{spec}' total-recall join '{link}'"


HIVE_IS_HERE = False   # the Hive mounts this board inside its own app (hive_server.make_hive_app): then the Hive is this address


def hive_address(request: Request) -> str:
    """The Hive's address as a teammate reaches it: TR_HIVE_PUBLIC_URL (or `explore --hive`), else this very address when the board
    is served by the Hive itself, else "" (a board run apart from its Hive cannot guess how others reach the Hive) (card 0a6d8dfb)."""
    hive = os.environ.get("TR_HIVE_PUBLIC_URL", "").strip().rstrip("/")
    if hive:
        return hive
    return f"{request.url.scheme}://{request.url.netloc}" if HIVE_IS_HERE else ""


async def route_whoami_agent(request: Request) -> JSONResponse:
    """GET /whoami/agent — how this person connects their own agent (Claude Code, tr) to the Hive: the Hive's address and their own
    token. A personal link's token is the person's own, so it is shown only to them, from their own cookie or Bearer header."""
    person = _person(request)
    hive = hive_address(request)
    token = BoardAccess._token({k.lower(): v for k, v in request.headers.items()}, "")
    own = token if token and _people.by_token(_db_path_global, token) else None
    out = {"hive": hive or None, "has_token": bool(own), "can_claim": _people.can(person, "edit")}
    if own:
        # The one line a teammate runs: install, then join from their own link (their settings, clones, Claude Code, the doctor).
        board = os.environ.get("TR_BOARD_PUBLIC_URL", "").strip().rstrip("/") or f"{request.url.scheme}://{request.url.netloc}"
        out["join"] = join_line(f"{board}/join?t={own}")
    if own and hive:
        out["token"] = own
        # -s user: the agent has it in every folder, the worktrees tr start makes included. Never -s project: that writes the token into the repo.
        out["mcp"] = f"claude mcp add -s user total-recall-work -e HIVE={hive} -e HIVE_TOKEN={own} -e TR_AGENT=claude -- total-recall mcp --work"
        out["shell"] = f"export HIVE={hive} HIVE_TOKEN={own}"
    return JSONResponse(out)


async def route_whoami(request: Request) -> JSONResponse:
    """GET /whoami — who the board thinks you are, your role, and the projects you may see (null means all)."""
    person = _person(request)
    try:
        links = json.loads(os.environ.get("TR_BOARD_LINKS") or "[]")
    except ValueError:
        links = []
    from total_recall import llm as _llm
    host = os.environ.get("TOTAL_RECALL_LLM_MODEL") and f"{os.environ.get('TOTAL_RECALL_LLM_PROVIDER', 'ollama')}:{os.environ.get('TOTAL_RECALL_LLM_MODEL')}"
    ai = {"host": host or None, "providers": {k: {f: v[f] for f in ("label", "default", "models", "keys")} for k, v in _llm.PROVIDERS.items()}}
    cfg, session = _signin.config(), request.scope.get("tr_session")
    via = (person.get("via") or "").removeprefix("session:")
    me = {"on": cfg["on"], "methods": cfg["methods"], "session": bool(session), "require_verified": cfg["require_verified"],
          "email": person.get("email") or (person["login"] if "@" in (person.get("login") or "") else None),
          "verified_via": via if via in _signin.METHOD_LABEL else None, "verified_label": _signin.METHOD_LABEL.get(via)}
    if session:
        me["sessions"] = _signin.sessions_of(_db_path_global, session["login"])
    return JSONResponse({**person, "can": sorted(_people.CAPS.get(person["role"], ())), "prompts": _prompts_ready(), "ai": ai,
                         "links": links if isinstance(links, list) and _people.can(person, "edit") else [], "signin": me})


async def route_whoami_name(request: Request) -> JSONResponse:
    """PUT /whoami/name {name} — your own name, everywhere the board shows you (card 3595e1de): on the People page if you are
    on it, the host's name if you run the board. Someone known only by their network login has no row to name: an admin adds them."""
    from total_recall import board_settings as _bs
    person = _person(request)
    try:
        data = await request.json()
        name = _people._clean(str((data or {}).get("name") or ""))
    except (ValueError, TypeError, AttributeError):
        name = ""
    if not name:
        return JSONResponse({"error": "Say the name to use: letters, digits, spaces, up to 40."}, status_code=422)
    if any(p["name"].casefold() == name.casefold() and p["login"] != person.get("login") for p in _people.list_people(_db_path_global)):
        return JSONResponse({"error": f"{name} is somebody else's name here. Add a last name or an initial, so cards say who is who."}, status_code=409)
    if person.get("login") and _people.by_login(_db_path_global, person["login"]):
        _people.update_person(_db_path_global, _people.by_login(_db_path_global, person["login"])["login"], name=name)
    elif person.get("host"):
        _bs.put(_db_path_global, "desk_name", name, name)
    else:
        return JSONResponse({"error": "You are known by your network sign-in and are not on the People page yet: an admin adds you "
                                      "there, and then you can name yourself."}, status_code=409)
    return JSONResponse({"name": name})


async def route_clock(request: Request) -> JSONResponse:
    """GET /clock — the shared clock and the timers that are running."""
    from total_recall import task_clock as _tc
    return JSONResponse({**_tc.now(), "timers": _tc.running(_db_path_global)})


async def route_timer_report(request: Request) -> JSONResponse:
    """GET /timers/{name}/report — what the loop under this timer did (the same report as the Hive's, as markdown and data)."""
    from total_recall import task_report as _tr
    project = request.query_params.get("project") or None
    person = _person(request)
    if person.get("projects") is not None and not project:
        return JSONResponse({"error": "Choose a project"}, status_code=422)   # the report names cards: a scoped person sees only theirs
    if not _people.sees(person, project):
        return JSONResponse({"error": "Not found"}, status_code=404)
    conn = _conn()
    try:
        rep = _tr.for_timer(conn, _db_path_global, request.path_params["name"], project)
    finally:
        conn.close()
    if rep is None:
        return JSONResponse({"error": "no such timer"}, status_code=404)
    return JSONResponse({**rep, "markdown": _tr.markdown(rep, f"Loop report: {request.path_params['name']}")})


async def route_attachment(request: Request) -> Response:
    """GET /attachments/{id} serves the file; DELETE takes it off its card."""
    from total_recall import task_files as _tf
    att_id = request.path_params["att_id"]
    if request.method == "DELETE":
        return JSONResponse({"deleted": _tf.remove(_db_path_global, att_id)})
    hit = _tf.read(_db_path_global, att_id)
    if hit is None:
        return Response("Not found", status_code=404)
    meta, data = hit
    return Response(data, media_type=meta["content_type"],
                    headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox", "Cache-Control": "private, max-age=86400"})


def _dream_event_text(e: dict) -> str:
    """Reconstruct a human-readable summary string from a dream_events row dict."""
    etype = e.get("event_type", "event")
    ts    = e.get("ts_iso", "")
    if etype == "sleep_cycle":
        return (f"[dream-log {ts}] sleep cycle complete \u2014 "
                f"promoted={e['promoted']} compacted={e['compacted']} clusters={e['analyzed']}")
    if etype == "rem_report":
        return (f"[dream-log {ts}] rem-report \u2014 "
                f"tasks={e['tasks_done']}/{e['tasks_done']+e['tasks_failed']} "
                f"branch={e.get('branch') or 'none'}")
    if etype == "rem_progress":
        detail = e.get("detail", {})
        return (f"[dream-log {ts}] rem-progress \u2014 "
                f"task='{detail.get('task_title','?')}' status={detail.get('status','?')}")
    if etype == "backlog_run":
        return f"[dream-log {ts}] backlog_run \u2014 items={e['analyzed']}"
    detail = e.get("detail", {})
    return f"[dream-log {ts}] {etype} \u2014 {detail}"


async def route_dream_log(request: Request) -> JSONResponse:
    """GET /dream-log \u2014 recent dream events from dream_events table (legacy fallback to memories)."""
    try:
        since_hours = float(request.query_params.get("hours", 24))
    except ValueError:
        return JSONResponse({"error": "hours is a number"}, status_code=422)
    try:
        cutoff = time.time() - since_hours * 3600
        conn = sqlite3.connect(_db_path_global, timeout=5)
        entries = []
        # Structured path: dream_events table
        try:
            rows = conn.execute(
                "SELECT id, event_type, session_id, ts, ts_iso,"
                " promoted, compacted, analyzed, enriched,"
                " tasks_done, tasks_failed, branch, detail_json"
                " FROM dream_events WHERE ts >= ?"
                " ORDER BY ts DESC LIMIT 200",
                (cutoff,),
            ).fetchall()
            for r in rows:
                detail = json.loads(r[12]) if r[12] else {}
                e = {
                    "id":           r[0],
                    "event_type":   r[1],
                    "session_id":   r[2],
                    "ts":           r[3],
                    "ts_iso":       r[4],
                    "promoted":     r[5],
                    "compacted":    r[6],
                    "analyzed":     r[7],
                    "enriched":     r[8],
                    "tasks_done":   r[9],
                    "tasks_failed": r[10],
                    "branch":       r[11],
                    "detail":       detail,
                }
                e["text"]       = _dream_event_text(e)
                e["created_at"] = r[3]
                e["metadata"]   = {"__tag__": "__dream__"}
                entries.append(e)
        except Exception:
            pass
        if not entries:
            # Legacy fallback: memories table
            rows = conn.execute(
                "SELECT id, text, created_at, metadata_json FROM memories "
                "WHERE tier='semantic' AND created_at >= ? "
                "AND (metadata_json LIKE '%__dream__%' "
                "     OR metadata_json LIKE '%__rem_%') "
                "ORDER BY created_at DESC LIMIT 100",
                (cutoff,),
            ).fetchall()
            for r in rows:
                meta = json.loads(r[3] or "{}")
                entries.append({
                    "id": r[0], "text": r[1], "created_at": r[2], "metadata": meta,
                })
        conn.close()
        return JSONResponse({"entries": entries, "count": len(entries)})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_dream_status(request: Request) -> JSONResponse:
    db_path = _db_path_global
    status_path = (db_path.replace(".db", "_dream_status.json")
                   if db_path.endswith(".db") else db_path + "_dream_status.json")
    import time as _t
    try:
        with open(status_path) as f:
            data = json.loads(f.read())
        # Mark stale if file hasn't been touched in > 90s
        if _t.time() - data.get("ts", 0) > 90:
            data["running"] = False
            data["state"]   = "offline"
        return JSONResponse(data)
    except FileNotFoundError:
        return JSONResponse({"running": False, "state": "offline", "ts": _t.time()})
    except Exception as exc:
        return JSONResponse({"running": False, "state": "error",
                             "error": str(exc), "ts": _t.time()})


async def route_log_prompt(request: Request) -> JSONResponse:
    """POST /log-prompt — opt-in: store a user prompt in episodic memory for dream curation."""
    try:
        body       = await request.json()
        text       = (body.get("text") or "").strip()
        if not text:
            return JSONResponse({"error": "text is required"}, status_code=400)
        source     = body.get("source", "dashboard")
        session_id = body.get("session_id", "")

        import time as _t

        from total_recall.store import MemoryStore
        with MemoryStore(_db_path_global) as store:
            mem_id = store.store(
                text,
                metadata={
                    "__tag__":    "__user_prompt__",
                    "source":     source,
                    "session_id": session_id,
                    "logged_at":  _t.time(),
                },
                tier="episodic",
            )
        return JSONResponse({"id": mem_id, "status": "logged"})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_dream_analyses(request: Request) -> JSONResponse:
    """GET /dream-analyses — recent task analysis memories keyed by task_id."""
    try:
        conn = sqlite3.connect(_db_path_global, timeout=5)
        rows = conn.execute(
            "SELECT id, text, created_at, metadata_json FROM memories "
            "WHERE metadata_json LIKE '%__dream_analysis__%' "
            "ORDER BY created_at DESC LIMIT 60"
        ).fetchall()
        conn.close()

        by_task: dict = {}
        for r in rows:
            meta = json.loads(r[3] or "{}")
            tid  = meta.get("__task_id__", "")
            if tid and tid not in by_task:
                by_task[tid] = {
                    "task_id":     tid,
                    "task_title":  meta.get("__task_title__", ""),
                    "score":       meta.get("__score__", 0),
                    "ctx_count":   meta.get("__ctx_count__", 0),
                    "analyzed_at": meta.get("__analyzed_at__", r[2]),
                    "snippet":     r[1][:300],
                }
        return JSONResponse({"analyses": list(by_task.values())})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_logged_prompts(request: Request) -> JSONResponse:
    """GET /logged-prompts — recent opt-in user prompts."""
    try:
        limit = int(request.query_params.get("limit", 20))
    except ValueError:
        return JSONResponse({"error": "limit is a whole number"}, status_code=422)
    try:
        conn  = sqlite3.connect(_db_path_global, timeout=5)
        rows  = conn.execute(
            "SELECT id, text, created_at, metadata_json FROM memories "
            "WHERE metadata_json LIKE '%__user_prompt__%' "
            "ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        synth = conn.execute(
            "SELECT COUNT(*) FROM memories "
            "WHERE metadata_json LIKE '%__prompt_synthesis__%'"
        ).fetchone()[0]
        conn.close()
        prompts = [{
            "id":         r[0],
            "text":       r[1],
            "created_at": r[2],
            "source":     json.loads(r[3] or "{}").get("source", ""),
        } for r in rows]
        return JSONResponse({"prompts": prompts, "total": len(prompts),
                             "syntheses": synth})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_info(request: Request) -> JSONResponse:
    """GET /info — server meta for the explorer header."""
    try:
        conn = sqlite3.connect(_db_path_global, timeout=2)
        total = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        tiers = dict(conn.execute(
            "SELECT tier, COUNT(*) FROM memories GROUP BY tier"
        ).fetchall())
        conn.close()
        port = request.url.port or 7331
        return JSONResponse({
            "db_path": _db_path_global,
            "db_rel":  _db_path_global.replace(os.path.expanduser("~"), "~"),
            "total":   total,
            "tiers":   tiers,
            "version": "0.3.5",
            "host":    request.url.hostname or "localhost",
            "port":    port,
        })
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_health(request: Request) -> JSONResponse:
    """GET /health — liveness probe (hive-server-compatible)."""
    return JSONResponse({"status": "ok", "ts": time.time(), "explorer": True})


# The board's mark (the same as the icon inlined in board.html), for anything that asks the server rather than the page: a page
# without its own <link rel="icon">, a bookmark, a tab restored before the page loads (card 512c1bff).
FAVICON_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#5B45E0"/>'
               '<circle cx="32" cy="32" r="16" fill="none" stroke="white" stroke-width="6"/><circle cx="32" cy="32" r="5" fill="white"/></svg>')


async def route_favicon(request: Request) -> Response:
    """GET /favicon.ico and /favicon.svg — the board's mark as SVG (browsers accept SVG at either address)."""
    return Response(FAVICON_SVG, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


async def route_api_stats(request: Request) -> JSONResponse:
    """GET /api/stats — memory summary (hive-server-compatible)."""
    try:
        conn = sqlite3.connect(_db_path_global, timeout=2)
        total = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        tiers = dict(conn.execute(
            "SELECT tier, COUNT(*) FROM memories GROUP BY tier"
        ).fetchall())
        # Compute unique dominant Ramanujan periods from rep_json
        try:
            rep_rows = conn.execute(
                "SELECT rep_json FROM memories WHERE rep_json IS NOT NULL"
            ).fetchall()
            dominant_qs: set = set()
            covered = 0
            for (rj,) in rep_rows:
                try:
                    rft = json.loads(rj).get("rft", {})
                    if rft and isinstance(rft, dict):
                        dominant_qs.add(max(rft, key=lambda k: rft[k]))
                        covered += 1
                except Exception:
                    pass
            periods = len(dominant_qs)
            coverage = round(covered / total * 100) if total else 0
        except Exception:
            periods = None
            coverage = None
        conn.close()
        return JSONResponse({
            "total":              total,
            "total_memories":     total,
            "tiers":              tiers,
            "tier_counts":        tiers,
            "unique_periods":     periods,
            "rft_coverage_pct":   coverage,
            "avg_compression_ratio": None,
        })
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_store(request: Request) -> JSONResponse:
    """POST /api/store — write a memory directly (explorer convenience endpoint)."""
    try:
        body     = await request.json()
        text     = (body.get("text") or "").strip()
        if not text:
            return JSONResponse({"error": "text required"}, status_code=400)
        tier     = body.get("tier", "semantic")
        metadata = body.get("metadata", {})
        # Use MemoryStore so the memory gets a proper embedding (emb_f16) and
        # RFT representation (rep_json) — a raw INSERT would fail NOT NULL
        # constraints and produce memories that can't be searched.
        from total_recall.store import MemoryStore
        with MemoryStore(_db_path_global) as store:
            mem_id = store.store(text, tier=tier, metadata=metadata)
        return JSONResponse({"ok": True, "id": mem_id})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_update_memory(request: Request) -> JSONResponse:
    """PATCH /api/memories/{mem_id} — update a memory's text."""
    mem_id = request.path_params.get("mem_id", "").strip()
    if not mem_id:
        return JSONResponse({"error": "mem_id required"}, status_code=400)
    try:
        body = await request.json()
        text = (body.get("text") or "").strip()
        if not text:
            return JSONResponse({"error": "text required"}, status_code=400)
        conn = sqlite3.connect(_db_path_global, timeout=5)
        cur = conn.execute("UPDATE memories SET text = ? WHERE id = ?", (text, mem_id))
        try:
            conn.execute(
                "UPDATE memories_fts SET text = ? WHERE id = ?", (text, mem_id)
            )
        except Exception:
            pass
        conn.commit()
        conn.close()
        return JSONResponse({"ok": cur.rowcount > 0, "id": mem_id})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_forget(request: Request) -> JSONResponse:
    """DELETE /api/forget/{mem_id} — permanently remove a memory by id."""
    mem_id = request.path_params.get("mem_id", "").strip()
    if not mem_id:
        return JSONResponse({"error": "mem_id required"}, status_code=400)
    try:
        conn = sqlite3.connect(_db_path_global, timeout=5)
        cur = conn.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
        try:
            conn.execute("DELETE FROM memories_fts WHERE id = ?", (mem_id,))
        except Exception:
            pass
        conn.commit()
        conn.close()
        return JSONResponse({"ok": cur.rowcount > 0, "id": mem_id})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_backlog(request: Request) -> JSONResponse:
    """GET /backlog — memories with tag='backlog' + decisions timeline."""
    try:
        conn = sqlite3.connect(_db_path_global, timeout=5)
        conn.row_factory = sqlite3.Row

        # Backlog items stored via store(tag='backlog')
        bl_rows = conn.execute(
            "SELECT id, text, metadata_json, created_at, access_count "
            "FROM memories "
            "WHERE json_extract(metadata_json, '$.tag') = 'backlog' "
            "ORDER BY "
            "  CASE json_extract(metadata_json, '$.priority') "
            "    WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 "
            "    WHEN 'P2' THEN 2 WHEN 'P3' THEN 3 ELSE 9 END, "
            "  created_at ASC"
        ).fetchall()

        # Decision timeline — most recent first
        dec_rows = conn.execute(
            "SELECT id, text, created_at FROM memories "
            "WHERE text LIKE 'DECISION%' "
            "ORDER BY created_at DESC LIMIT 60"
        ).fetchall()

        conn.close()

        backlog = []
        for r in bl_rows:
            meta = json.loads(r["metadata_json"] or "{}")
            backlog.append({
                "id":           r["id"],
                "text":         r["text"],
                "priority":     meta.get("priority", "P3"),
                "title":        meta.get("title", meta.get("slug", "")),
                "slug":         meta.get("slug", ""),
                "created_at":   r["created_at"],
                "access_count": r["access_count"],
            })

        decisions = [
            {
                "id":         r["id"],
                "text":       r["text"],
                "created_at": r["created_at"],
            }
            for r in dec_rows
        ]

        return JSONResponse({"backlog": backlog, "decisions": decisions})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


async def route_backlog_done(request: Request) -> JSONResponse:
    """POST /backlog/{id}/done — mark a backlog memory as done (sets tag=backlog_done)."""
    try:
        mem_id = request.path_params["mem_id"]
        conn = sqlite3.connect(_db_path_global, timeout=5)
        row = conn.execute(
            "SELECT metadata_json FROM memories WHERE id = ?", (mem_id,)
        ).fetchone()
        if not row:
            conn.close()
            return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
        meta = json.loads(row[0] or "{}")
        meta["tag"] = "backlog_done"
        meta["done_at"] = time.time()
        conn.execute(
            "UPDATE memories SET metadata_json = ? WHERE id = ?",
            (json.dumps(meta), mem_id),
        )
        conn.commit()
        conn.close()
        return JSONResponse({"ok": True})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


async def route_dream_stats(request: Request) -> JSONResponse:
    """GET /dream-stats \u2014 task status counts + dream aggregates from dream_events."""
    try:
        conn = sqlite3.connect(_db_path_global, timeout=5)
        # Status counts
        from total_recall import task_ops as _to
        counts: Dict[str, int] = _to.counts_by_status(conn)
        total_tasks = sum(counts.values())

        # Last dream report
        last_dream_row = conn.execute(
            "SELECT created_at, text FROM memories "
            "WHERE metadata_json LIKE '%__dream_report__%' "
            "   OR metadata_json LIKE '%__rem_report__%' "
            "ORDER BY created_at DESC LIMIT 1"
        ).fetchone()

        # Last REM progress
        last_rem_row = conn.execute(
            "SELECT created_at, text FROM memories "
            "WHERE metadata_json LIKE '%__rem_progress__%' "
            "ORDER BY created_at DESC LIMIT 1"
        ).fetchone()

        week_ago = time.time() - 7 * 86400

        # 7-day aggregates from dream_events (new)
        promoted_7d = compacted_7d = analyzed_7d = tasks_done_7d = tasks_failed_7d = 0
        session_count = 0
        try:
            agg = conn.execute(
                "SELECT SUM(promoted), SUM(compacted), SUM(analyzed),"
                " SUM(tasks_done), SUM(tasks_failed), COUNT(*)"
                " FROM dream_events WHERE ts >= ?",
                (week_ago,),
            ).fetchone()
            if agg and agg[0] is not None:
                promoted_7d, compacted_7d, analyzed_7d, tasks_done_7d, tasks_failed_7d, session_count = agg
        except Exception:
            # Legacy: count from memories table
            session_count = conn.execute(
                "SELECT COUNT(*) FROM memories "
                "WHERE created_at >= ? "
                "AND (metadata_json LIKE '%__dream_report__%' "
                "     OR metadata_json LIKE '%__rem_report__%')",
                (week_ago,),
            ).fetchone()[0]

        total_memories = conn.execute(
            "SELECT COUNT(*) FROM memories"
        ).fetchone()[0]

        tier_counts = dict(conn.execute(
            "SELECT tier, COUNT(*) FROM memories GROUP BY tier"
        ).fetchall())

        pending_prompts = conn.execute(
            "SELECT COUNT(*) FROM memories "
            "WHERE tier='episodic' AND metadata_json LIKE '%__user_prompt__%'"
        ).fetchone()[0]

        total_analyses = conn.execute(
            "SELECT COUNT(DISTINCT json_extract(metadata_json, '$.__task_id__')) "
            "FROM memories WHERE metadata_json LIKE '%__dream_analysis__%'"
        ).fetchone()[0]

        conn.close()

        return JSONResponse({
            "counts":           counts,
            "total_tasks":      total_tasks,
            "last_dream_at":    last_dream_row[0] if last_dream_row else None,
            "last_dream_text":  last_dream_row[1][:200] if last_dream_row else None,
            "last_rem_at":      last_rem_row[0] if last_rem_row else None,
            "last_rem_text":    last_rem_row[1][:200] if last_rem_row else None,
            "sessions_7d":      session_count,
            "total_memories":   total_memories,
            "tier_counts":      tier_counts,
            "pending_prompts":  pending_prompts,
            "total_analyses":   total_analyses,
            "promoted_7d":      promoted_7d,
            "compacted_7d":     compacted_7d,
            "analyzed_7d":      analyzed_7d,
            "tasks_done_7d":    tasks_done_7d,
            "tasks_failed_7d":  tasks_failed_7d,
        })
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


# ── App factory ───────────────────────────────────────────────────────────────

def _ensure_migrated(db_path: str) -> None:
    """Run any pending schema migrations (e.g. add tasks table) at startup."""
    try:
        from total_recall.migrate import migrate as _run_migrate
        conn = sqlite3.connect(db_path, timeout=10)
        ran  = _run_migrate(conn)
        conn.close()
        if ran:
            import logging
            logging.getLogger(__name__).info(
                "Memory Explorer: applied %d migration(s): %s", len(ran), ran
            )
    except Exception as exc:
        # Non-fatal — explorer still works for memories even without tasks table
        import logging
        logging.getLogger(__name__).warning(
            "Migration skipped (%s) — tasks features may be unavailable", exc
        )


# ── Access: an optional token for everything but /health ─────────────────────────────────────────────────────────────
# The Explorer reads and writes the whole backlog and the memories, and until now answered anyone who could reach its port. Set
# TOTAL_RECALL_EXPLORER_TOKEN (or pass --token) and every route but /health needs it: as `Authorization: Bearer <token>` for scripts, or
# through /login for a browser, which sets a SameSite=Strict, HttpOnly cookie. With no token the Explorer behaves as before, and the
# compose file publishes its port on 127.0.0.1 only, so "no token" means "this machine".
import hashlib as _hashlib  # noqa: E402  (after the app helpers they need)
import hmac as _hmac  # noqa: E402  (after the app helpers they need)
from urllib.parse import parse_qs as _parse_qs  # noqa: E402  (after the app helpers they need)

_LOGIN_PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Total Recall</title>
<style>body{font:18px/1.5 system-ui,sans-serif;background:#F5F2EC;color:#1B1A22;display:grid;place-items:center;min-height:100vh;margin:0}
form{background:#fff;border:1px solid #DDD8CE;border-radius:16px;padding:2rem;width:min(26rem,92vw)}h1{margin:0 0 .3rem;font-size:1.4rem}
p{color:#55525F;margin:.2rem 0 1rem}input{width:100%;padding:.6rem .8rem;font:inherit;border:1px solid #DDD8CE;border-radius:10px;box-sizing:border-box}
button{margin-top:1rem;padding:.6rem 1.2rem;font:inherit;font-weight:700;border:0;border-radius:999px;background:#5B45E0;color:#fff;cursor:pointer}
.bad{color:#B3261E;font-weight:650}</style>
<form method=post action=/login><h1>Total Recall</h1><p>This Explorer needs its access token.</p>{error}
<input type=password name=token autofocus autocomplete=current-password aria-label="Access token" placeholder="Access token"><button>Open</button></form>"""


def _session_value(token: str) -> str:
    """What the cookie holds: a digest of the token, so the cookie is not the token and cannot be read back into it."""
    return _hashlib.sha256(("tr-explorer-session:" + token).encode()).hexdigest()


from total_recall import people as _people  # noqa: E402
from total_recall import signin as _signin  # noqa: E402
from total_recall import signin_web as _signin_web  # noqa: E402


def _person(request: Request) -> dict:
    """The person behind this request (set by BoardAccess; an owner when the app is used without it)."""
    return request.scope.get("tr_person") or _people.who({})


def _actor(request: Request, given: str | None) -> str:
    """The name written on a comment or a decision. A guest is always named as a guest; an owner the proxy named gets
    that name; the desk keeps what the caller sent (the board and the agents name themselves), then the old default."""
    person = _person(request)
    if person["role"] == _people.GUEST:
        return f"{person['name'] or 'Guest'} (guest)"
    if person["role"] != _people.ADMIN:
        return person["name"] or person["role"].title()      # nobody but the host names someone else
    if person["login"]:
        return given or person["name"]
    return given or os.environ.get("TR_BOARD_DESK_NAME") or "the host"


def _editor(request: Request) -> str:
    """Who a change made on the board is credited to: the person, never "(board)" (card b3187e62). A tool that names itself
    in X-Editor keeps that name when it calls as the host."""
    given = request.headers.get("X-Editor")
    return _actor(request, None if given in (None, "", "board") else given)


_KNOWN_PATHS: list = []   # the routes make_app serves, so the gate can tell a wrong URL from a forbidden one


class BoardAccess:
    """ASGI middleware: work out who is calling (total_recall.people) and refuse what a guest may not do. With sharing
    off (no TR_BOARD_OWNERS) every caller is an owner and this only attaches the person to the request."""

    _TASK = re.compile(r"^/tasks/(?!projects$|reorder$|draft$)([^/]+)(?:/|$)")
    _FILE = re.compile(r"^/attachments/([^/]+)$")

    def __init__(self, app):
        self.app = app

    def _card_of(self, path: str) -> tuple[bool, dict]:
        """(is this path about one card, that card's metadata). A card that does not exist has none."""
        from total_recall import task_files as _tf
        from total_recall import task_ops
        m, f = self._TASK.match(path), self._FILE.match(path)
        if not m and not f:
            return False, {}
        task_id = m.group(1) if m else ((_tf.get(_db_path_global, f.group(1)) or {}).get("task_id") or "")
        conn = _conn()
        try:
            card = task_ops.get(conn, task_id) if task_id else None
        finally:
            conn.close()
        return True, ((card or {}).get("metadata") or {})

    @staticmethod
    def _shared_ok(person: dict, meta: dict, method: str, path: str) -> bool:
        """A request another team's board holds for one of this person's boards: they read it and comment, nothing else (teams.py)."""
        from total_recall import teams as _teams
        if not _teams.sees_card(person, meta):
            return False
        return method in ("GET", "HEAD") or (method == "POST" and path.endswith("/comments"))

    def _project_of(self, path: str) -> tuple[bool, str | None]:
        """(is this path about one card, that card's project). A card that does not exist has no project."""
        from total_recall import task_files as _tf
        from total_recall import task_ops
        m, f = self._TASK.match(path), self._FILE.match(path)
        if not m and not f:
            return False, None
        task_id = m.group(1) if m else ((_tf.get(_db_path_global, f.group(1)) or {}).get("task_id") or "")
        conn = _conn()
        try:
            card = task_ops.get(conn, task_id) if task_id else None
        finally:
            conn.close()
        return True, ((card or {}).get("metadata") or {}).get("project")

    @staticmethod
    def _same_origin(headers: dict, cookie_auth: bool = False) -> bool:
        """An Origin naming this board, or, with no Origin, Sec-Fetch-Site or a Referer saying the same. A caller with none of those
        (a script, curl, an agent) passes only when it brings no cookie: a write that rides on a browser's cookie (a session, a personal
        link) must prove it came from this board's own page, so an old browser that sends no Origin cannot be used against its owner."""
        from urllib.parse import urlsplit
        hosts = {h.strip().lower() for h in (headers.get("host", ""), headers.get("x-forwarded-host", "")) if h}
        public = _signin.config()["public"]
        if public:
            hosts.add(urlsplit(public).netloc.lower())
        origin = headers.get("origin")
        if origin:
            return urlsplit(origin).netloc.lower() in hosts      # "null" (a sandboxed frame, a file) names no host: refused
        site = headers.get("sec-fetch-site")
        if site:
            return site in ("same-origin", "none")
        referer = headers.get("referer")
        if referer:
            return urlsplit(referer).netloc.lower() in hosts
        return not cookie_auth

    @staticmethod
    def _token(headers: dict, query: str) -> str | None:
        auth = headers.get("authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:].strip()
        return BoardAccess._cookie(headers, "tr_person")

    @staticmethod
    def _cookie(headers: dict, name: str) -> str | None:
        for part in headers.get("cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name and v:
                return v
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        path, method = scope["path"], scope["method"]
        if path == "/join":            # a personal link: check it, keep it in a cookie, go to the board
            from urllib.parse import parse_qs
            token = (parse_qs(scope.get("query_string", b"").decode("latin-1")).get("t") or [""])[0]
            person = _people.by_token(_db_path_global, token)
            if not person:
                cfg = _signin.config()
                if cfg["on"]:   # an old link of someone who has since confirmed their email, or a dead one: sign in instead
                    return await _signin_web.signin_page(cfg, "/board", "<p class=bad>This link does not work any more. Sign in with your "
                                                         "email instead.</p>", 403)(scope, receive, send)
                return await HTMLResponse(_LINK_PAGE.format(msg="This link does not work any more. Ask the person who runs this board for a new one."),
                                          status_code=403)(scope, receive, send)
            secure = "; Secure" if headers.get("x-forwarded-proto") == "https" or scope.get("scheme") == "https" else ""
            # The cookie lives as long as the link, and at most 30 days when the link never expires: opening the link again renews it.
            import time as _t
            ends = person.get("link_expires")
            age = int(max(0, ends - _t.time())) if ends else 30 * 86400
            cookie = f"tr_person={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={age}{secure}"
            cfg = _signin.config()
            if cfg["on"] and _people.is_link_login(person["login"]):
                # Sign-in with a verified email is set up: ask a link-only person to confirm theirs. The cookie is still set, as the proof
                # that this browser holds the link (and, unless TR_AUTH_REQUIRE_VERIFIED, so the link keeps working until they do).
                resp = _signin_web.confirm_page(cfg, person, token, cfg["require_verified"])
                resp.headers.append("set-cookie", cookie)
                return await resp(scope, receive, send)
            if cfg["require_verified"]:
                # Someone who signs in with their email opened their agent token as a link: the token is for agents, not browsers.
                return await _signin_web.signin_page(cfg, "/board", "<p class=bad>That link is an agent token. People sign in with their email.</p>",
                                                     403)(scope, receive, send)
            return await Response("", status_code=303, headers={"Location": "/board", "Set-Cookie": cookie})(scope, receive, send)
        if path == "/leave":
            return await Response("", status_code=303, headers={"Location": "/board", "Set-Cookie": "tr_person=; Path=/; Max-Age=0"})(scope, receive, send)
        # The credential that will name the caller decides the CSRF rule: a valid Bearer token (an agent, a script) needs no origin
        # proof; anything that falls through to a cookie does, even when an invalid Bearer header came with it.
        auth = headers.get("authorization", "")
        bearer = auth[7:].strip() if auth.startswith("Bearer ") else ""
        bearer_ok = bool(bearer) and _people.by_token(_db_path_global, bearer) is not None
        sid, link_cookie = _signin_web.session_cookie_value(headers), self._cookie(headers, "tr_person")
        if method not in ("GET", "HEAD", "OPTIONS") and not self._same_origin(headers, cookie_auth=bool((sid or link_cookie) and not bearer_ok)):
            # A page on another site may post a form here (the desk is the admin without a password): a write must come from this board.
            return await JSONResponse({"error": "A change must come from this board's own page."}, status_code=403)(scope, receive, send)
        if path == "/health" and method in ("GET", "HEAD"):
            return await self.app(scope, receive, send)   # liveness only: a container's health check carries no identity
        if path == "/signin" or path.startswith("/auth/"):
            return await _signin_web.handle(scope, receive, send, _db_path_global, headers, link_cookie)
        cfg = _signin.config()
        # Sessions exist only while sign-in is set up; off, a stray cookie is ignored and nothing is read or made.
        session = scope["tr_session"] = _signin.session(_db_path_global, sid) if sid and cfg["on"] else None
        # Who is calling: an agent's Bearer token first, then a verified-email session, then a personal link's cookie (unless the host
        # requires verified email for people: TR_AUTH_REQUIRE_VERIFIED), then the private network or the desk.
        token = bearer if bearer_ok else (None if session or cfg["require_verified"] else link_cookie)
        person = scope["tr_person"] = _people.who(headers, db_path=_db_path_global, token=token,
                                                  client=(scope.get("client") or ("",))[0], session=session)
        from total_recall import who as _who
        _who.CURRENT.set(_who.at_board(_db_path_global, headers, person, bool(bearer)))   # who writes, for every write this request makes
        if person["role"] == _people.ADMIN:
            if person.get("projects") is not None:
                # An admin given some boards gets the same card check as everyone (lists already hide the rest; the Hive agrees).
                about_a_card, meta = self._card_of(path)
                if about_a_card and not _people.sees(person, meta.get("project")) and not self._shared_ok(person, meta, method, path):
                    return await JSONResponse({"error": "Not found"}, status_code=404)(scope, receive, send)
            return await self.app(scope, receive, send)
        if path in ("/", "/memory") and method == "GET":   # the memory explorer is the host's: everyone else goes to the board
            return await Response("", status_code=303, headers={"Location": "/board"})(scope, receive, send)
        if not _people.may(person, method, path):
            if method == "GET" and "text/html" in headers.get("accept", "") and path == "/board" and cfg["on"]:
                if session:      # a verified email the board does not know: say so, and whom to ask; never a guest, never a join
                    return await _signin_web.no_access_page(session["email"])(scope, receive, send)
                return await Response("", status_code=303, headers={"Location": "/signin?next=/board"})(scope, receive, send)
            if method == "GET" and "text/html" in headers.get("accept", "") and path == "/board":
                return await HTMLResponse(_LINK_PAGE.format(msg="You are not on this board yet. Ask the person who runs it for your link."),
                                          status_code=403)(scope, receive, send)
            if not any(rx.match(path) for rx in _KNOWN_PATHS):
                # No such route: say where the backlog is, not "your role does not allow that", which sent agents to the
                # People page over a wrong URL.
                return await JSONResponse({"error": f"Not found: {path}. Cards are under /api/tasks on the Hive (its /docs "
                                                    "lists every route), or /tasks on the board."}, status_code=404)(scope, receive, send)
            return await JSONResponse({"error": _people.REFUSAL}, status_code=403)(scope, receive, send)
        about_a_card, meta = self._card_of(path)
        if about_a_card and not _people.sees(person, meta.get("project")) and not self._shared_ok(person, meta, method, path):
            return await JSONResponse({"error": "Not found"}, status_code=404)(scope, receive, send)
        return await self.app(scope, receive, send)


_LINK_PAGE = ("<!DOCTYPE html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'><title>Total Recall</title>"
              "<body style='font:17px/1.5 system-ui,sans-serif;max-width:34rem;margin:15vh auto;padding:0 1.2rem;color:#1b1a22'>"
              "<h1 style='font-size:1.4rem'>Total Recall</h1><p>{msg}</p></body></html>")


class TokenAuth:
    """ASGI middleware: everything but /health and /login needs the token. HTML navigations go to /login; everything else gets 401."""

    OPEN = ("/health", "/login")

    def __init__(self, app, token: str):
        self.app, self.token, self.session = app, token, _session_value(token)

    def _ok_header(self, headers: dict) -> bool:
        auth = headers.get(b"authorization", b"").decode("latin-1")
        return auth.startswith("Bearer ") and _hmac.compare_digest(auth[7:].strip(), self.token)

    def _ok_cookie(self, headers: dict) -> bool:
        for part in headers.get(b"cookie", b"").decode("latin-1").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "tr_session" and _hmac.compare_digest(v, self.session):
                return True
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, method, headers = scope["path"], scope["method"], dict(scope["headers"])
        if path == "/login":
            return await self._login(scope, receive, send, method)
        if path in self.OPEN or self._ok_header(headers) or self._ok_cookie(headers):
            return await self.app(scope, receive, send)
        wants_html = method == "GET" and b"text/html" in headers.get(b"accept", b"")
        if wants_html:
            resp = Response("", status_code=303, headers={"Location": "/login"})
        else:
            resp = JSONResponse({"error": "unauthorised: send Authorization: Bearer <token>, or sign in at /login"}, status_code=401,
                                headers={"WWW-Authenticate": "Bearer"})
        await resp(scope, receive, send)

    async def _login(self, scope, receive, send, method):
        if method == "POST":
            body = b""
            more = True
            while more:
                msg = await receive()
                body += msg.get("body", b"")
                more = msg.get("more_body", False)
                if len(body) > 4096:
                    break
            given = _parse_qs(body.decode("utf8", "replace")).get("token", [""])[0]
            if _hmac.compare_digest(given, self.token):
                resp = Response("", status_code=303, headers={
                    "Location": "/board",
                    "Set-Cookie": f"tr_session={self.session}; Path=/; HttpOnly; SameSite=Strict; Max-Age=2592000"})
            else:
                resp = HTMLResponse(_LOGIN_PAGE.replace("{error}", '<p class=bad>That is not the token.</p>'), status_code=401)
        else:
            resp = HTMLResponse(_LOGIN_PAGE.replace("{error}", ""))
        await resp(scope, receive, send)


class _HideSecretsInPaths(logging.Filter):
    """An access log line never carries a sign-in code, state, emailed link or personal link: their query strings are cut off."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(a.split("?", 1)[0] + "?…" if isinstance(a, str) and "?" in a and a.startswith(("/auth/", "/join", "/signin"))
                                else a for a in record.args)
        return True


def make_app(db_path: str, token: str | None = None) -> Starlette:
    global _db_path_global
    _db_path_global = db_path
    _ensure_migrated(db_path)
    token = token if token is not None else os.environ.get("TOTAL_RECALL_EXPLORER_TOKEN", "")

    @asynccontextmanager
    async def _lifespan(app: Starlette):
        asyncio.create_task(_poll_db())
        yield

    app = Starlette(
        routes=[
            Route("/",                route_root),
            Route("/memory",          route_index),
            Route("/static/{filename:str}", route_static),
            Route("/sw.js",           route_sw),
            Route("/info",            route_info),
            Route("/health",          route_health),
            Route("/favicon.ico",     route_favicon),
            Route("/favicon.svg",     route_favicon),
            Route("/api/stats",       route_api_stats),
            Route("/api/store",       route_store,       methods=["POST"]),
            Route("/api/forget/{mem_id}",   route_forget,          methods=["DELETE"]),
            Route("/api/memories/{mem_id}",  route_update_memory,   methods=["PATCH"]),
            Route("/api/graph",       route_graph),
            Route("/api/query",       route_query),
            Route("/api/recall",      route_recall),
            Route("/api/events",      route_events),
            Route("/api/annotate",    route_annotate,    methods=["POST"]),
            Route("/tasks",           route_tasks,       methods=["GET"]),
            Route("/tasks/projects",  route_task_projects, methods=["GET"]),
            Route("/tasks",           route_task_add,    methods=["POST"]),
            Route("/tasks/reorder",   route_task_reorder, methods=["POST"]),
            Route("/tasks/draft",     route_task_draft,   methods=["POST"]),
            Route("/tasks/similar",   route_task_similar, methods=["POST"]),
            Route("/tasks/{task_id}/groom", route_task_groom, methods=["POST"]),
            Route("/tasks/{task_id}/ask", route_task_ask, methods=["POST"]),
            Route("/tasks/{task_id}", route_task_update, methods=["PATCH"]),
            Route("/tasks/{task_id}/history", route_task_history, methods=["GET"]),
            Route("/board",           route_board),
            Route("/vision",          route_vision),
            Route("/portfolio",       route_portfolio),
            Route("/portfolio.json",  route_portfolio),
            Route("/teams",           route_teams, methods=["GET", "POST"]),
            Route("/teams/{name}",    route_team, methods=["PATCH", "DELETE"]),
            Route("/request-boards",  route_request_boards),
            Route("/inbox",           route_inbox),
            Route("/prompts",         route_prompt, methods=["POST"]),
            Route("/ai/test",         route_ai_test, methods=["POST"]),
            Route("/settings",        route_settings),
            Route("/settings/epics",  route_settings, methods=["PUT"]),
            Route("/settings/leaderboard", route_leaderboard_setting, methods=["PUT"]),
            Route("/settings/proof",  route_proof_setting, methods=["PUT"]),
            Route("/leaderboard",     route_leaderboard),
            Route("/settings/links/{project}", route_board_links, methods=["PUT"]),
            Route("/boards",          route_boards, methods=["GET", "POST"]),
            Route("/boards/{name}",   route_board_change, methods=["PATCH"]),
            Route("/boards/{name}/access", route_board_access, methods=["GET", "PATCH", "PUT"]),
            Route("/boards/{name}/webhooks", route_board_hooks, methods=["GET", "POST"]),
            Route("/boards/{name}/webhooks/{hook_id}", route_board_hook, methods=["PATCH", "DELETE"]),
            Route("/boards/{name}/webhooks/{hook_id}/test", route_board_hook, methods=["POST"]),
            Route("/roles",           route_roles),
            Route("/loop",            route_loop),
            Route("/loop/{action}",   route_loop, methods=["POST"]),
            Route("/backups",         route_backups, methods=["GET", "POST"]),
            Route("/people",          route_people, methods=["GET", "POST"]),
            Route("/whoami/name",     route_whoami_name, methods=["PUT"]),
            Route("/people/{login}",  route_person, methods=["PATCH", "DELETE"]),
            Route("/people/{login}/link", route_person, methods=["POST"]),
            Route("/people/{login}/claim", route_person, methods=["POST"]),
            Route("/ladder",          route_ladder),
            Route("/proposals/{name}", route_proposal),
            Route("/groom",           route_groom),
            Route("/prs",             route_prs),
            Route("/loose-ends",      route_loose_ends,   methods=["GET", "POST"]),
            Route("/loose-ends/undo", route_loose_ends,   methods=["POST"]),
            Route("/insights",        route_insights),
            Route("/pilot",           route_pilot),
            Route("/export",          route_export),
            Route("/presence",        route_presence, methods=["POST"]),
            Route("/nightshift",      route_nightshift),
            Route("/shelf",           route_shelf, methods=["POST"]),
            Route("/tasks/{task_id}/unshelve", route_unshelve, methods=["POST"]),
            Route("/tasks/{task_id}/attachments", route_task_attach, methods=["GET", "POST"]),
            Route("/attachments/{att_id}", route_attachment, methods=["GET", "DELETE"]),
            Route("/tasks/{task_id}/let-go", route_task_let_go, methods=["POST"]),
            Route("/tasks/{task_id}/join", route_task_join, methods=["POST"]),
            Route("/tasks/{task_id}/join/undo", route_task_join, methods=["POST"]),
            Route("/tasks/{task_id}/comments", route_task_comments, methods=["GET", "POST"]),
            Route("/tasks/{task_id}/decide", route_task_decide, methods=["POST"]),
            Route("/tasks/{task_id}/act", route_task_act, methods=["POST"]),
            Route("/whoami",          route_whoami),
            Route("/whoami/agent",    route_whoami_agent),
            Route("/clock",           route_clock),
            Route("/timers/{name}/report", route_timer_report),
            Route("/tasks/{task_id}", route_task_delete, methods=["DELETE"]),
            Route("/backlog",              route_backlog,      methods=["GET"]),
            Route("/backlog/{mem_id}/done", route_backlog_done, methods=["POST"]),
            Route("/dream-log",       route_dream_log,       methods=["GET"]),
            Route("/dream-stats",     route_dream_stats,     methods=["GET"]),
            Route("/dream-status",    route_dream_status,    methods=["GET"]),
            Route("/dream-analyses",  route_dream_analyses,  methods=["GET"]),
            Route("/log-prompt",      route_log_prompt,      methods=["POST"]),
            Route("/logged-prompts",  route_logged_prompts,  methods=["GET"]),
        ],
        lifespan=_lifespan,
    )
    _KNOWN_PATHS[:] = [r.path_regex for r in app.routes if hasattr(r, "path_regex")]   # a wrong URL is a 404 (BoardAccess)
    from total_recall.task_ops import ShortIdPaths
    app = ShortIdPaths(app, db_path, "/tasks/")  # type: ignore[assignment]
    app = BoardAccess(app)  # type: ignore[assignment]
    return TokenAuth(app, token) if token else app  # type: ignore[return-value]


# ── CLI helpers ───────────────────────────────────────────────────────────────

def _count_memories(db: str) -> int:
    try:
        conn = sqlite3.connect(db, timeout=2)
        n = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        conn.close()
        return n
    except Exception:
        return 0


def _pid_on_port(port: int) -> int | None:
    """Return the PID of the process holding *port*, or None."""
    import re
    import subprocess
    for cmd in [
        ["fuser", f"{port}/tcp"],
        ["ss", "-tlnp", f"sport = :{port}"],
    ]:
        try:
            out = subprocess.check_output(
                cmd, text=True, stderr=subprocess.DEVNULL
            ).strip()
            m = re.search(r"\b(\d{3,7})\b", out)
            if m and int(m.group(1)) > 1:
                return int(m.group(1))
        except Exception:
            continue
    return None


# ── CLI entry point ───────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(
        prog="memory_explorer",
        description="Total Recall — Visual Memory Explorer",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    ap.add_argument(
        "--db",
        default=os.path.expanduser("~/.total_recall.db"),
        help="Path to the Total Recall SQLite database",
    )
    ap.add_argument("--port",  type=int, default=7331,  help="HTTP server port")
    ap.add_argument("--host",  default="127.0.0.1",     help="Bind address")
    ap.add_argument("--force", action="store_true",
                    help="Kill any process already using the port and restart")
    ap.add_argument("--no-browser", action="store_true",
                    help="Do not auto-open the dashboard in the default browser")
    ap.add_argument("--hive", default=None,
                    help="The Hive's address as teammates reach it, for their join line (default: $TR_HIVE_PUBLIC_URL)")
    ap.add_argument("--token", default=None,
                    help="Require this access token on every route but /health (default: $TOTAL_RECALL_EXPLORER_TOKEN; none = open)")
    args = ap.parse_args()

    # ── ANSI colours (only when writing to a real TTY) ───────────────────────
    tty = sys.stdout.isatty()
    R = "\033[0m"  if tty else ""   # reset
    B = "\033[1m"  if tty else ""   # bold
    C = "\033[36m" if tty else ""   # cyan
    M = "\033[95m" if tty else ""   # bright magenta
    G = "\033[32m" if tty else ""   # green
    Y = "\033[33m" if tty else ""   # yellow
    D = "\033[90m" if tty else ""   # dim grey

    db = os.path.expanduser(args.db)
    if not os.path.exists(db):
        print(f"\n  {M}✗  Database not found:{R} {B}{db}{R}")
        print(f"  {D}→  Set TOTAL_RECALL_DB env or pass --db <path>{R}\n")
        sys.exit(1)

    # ── Port conflict resolution ──────────────────────────────────────────────
    import socket as _sock
    with _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM) as _s:
        _s.settimeout(0.5)
        port_occupied = _s.connect_ex((args.host, args.port)) == 0

    if port_occupied:
        pid = _pid_on_port(args.port)
        if args.force:
            import signal as _sig
            import time as _t
            if pid:
                print(f"\n  {Y}⚡  Stopping PID {pid} on port {args.port}...{R}")
                try:
                    os.kill(pid, _sig.SIGTERM)
                    _t.sleep(0.9)
                except ProcessLookupError:
                    pass
            else:
                print(f"\n  {Y}⚡  Port {args.port} in use — waiting 1 s...{R}")
                _t.sleep(1.0)
        else:
            pid_str = f"PID {pid}" if pid else "unknown process"
            print(f"\n  {M}✗  Port {args.port} is already in use  ({pid_str}){R}")
            print(f"  {D}→  Restart automatically:{R}  {B}--force{R}")
            print(f"  {D}→  Kill manually:         {R}  {B}kill {pid if pid else '<PID>'}{R}\n")
            sys.exit(1)

    # ── Banner ────────────────────────────────────────────────────────────────
    db_rel = db.replace(os.path.expanduser("~"), "~")
    shown = "localhost" if args.host in ("127.0.0.1", "0.0.0.0") else args.host
    url  = f"http://{shown}:{args.port}/board"
    # OSC 8 hyperlink — clickable in VS Code terminal, iTerm2, modern xterm
    link = f"\033]8;;{url}\033\\{url}\033]8;;\033\\" if tty else url

    print()
    print(f"  {C}{B}╔══════════════════════════════════════════════════════════╗{R}")
    print(f"  {C}{B}║{R}   {M}{B}★  TOTAL RECALL  ·  THE BOARD AND THE INBOX{R}             {C}{B}║{R}")
    print(f"  {C}{B}╚══════════════════════════════════════════════════════════╝{R}")
    print()
    print(f"  {D}◈{R}  {B}Database {R}  {G}{db_rel}{R}")
    print(f"  {D}◈{R}  {B}Board    {R}  {C}{B}{link}{R}  {D}← open this{R}")
    print(f"  {D}◈{R}  {B}Memory   {R}  {D}http://{shown}:{args.port}/memory  (the optional memory library, for the host){R}")
    print()
    print(f"  {D}Stop  →  Ctrl-C{R}")
    print(flush=True)

    # Auto-open in default browser (skip if --no-browser or not a TTY)
    if tty and not args.no_browser:
        import threading as _thr
        import webbrowser as _wb
        _thr.Timer(1.2, lambda: _wb.open_new_tab(url)).start()

    os.environ["TR_BOARD_BIND"] = args.host   # people.open_door: is everyone who reaches this address the host?
    if args.hive:
        os.environ["TR_HIVE_PUBLIC_URL"] = args.hive.rstrip("/")
    app = make_app(db, args.token)

    # Suppress the "ASGI callable returned without completing response" noise that
    # uvicorn emits when SSE clients disconnect abruptly (browser tab close/refresh).
    # This is expected behaviour — not a real error.
    import logging as _logging

    class _SuppressAsgiDisconnect(_logging.Filter):
        def filter(self, record: _logging.LogRecord) -> bool:
            return "ASGI callable returned without completing response" not in record.getMessage()

    _logging.getLogger("uvicorn.error").addFilter(_SuppressAsgiDisconnect())
    _logging.getLogger("uvicorn.access").addFilter(_HideSecretsInPaths())

    uvicorn.run(app, host=args.host, port=args.port, log_level="error")


if __name__ == "__main__":
    main()
