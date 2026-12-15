#!/usr/bin/env python3
"""Seed the DB with Total Recall vision, architecture, and roadmap memories."""
import json, urllib.request, urllib.error

BASE = "http://localhost:8000"

VISION = """\
Total Recall gives AI agents persistent, searchable, self-managing memory that works while you sleep — everything in a single SQLite file with zero infrastructure.

Core bet: the bottleneck for AI agents is not reasoning power but memory quality. A well-curated, autonomously-maintained memory layer that injects precisely the right context into every prompt is worth more than a larger model.

We win by being the only system that is simultaneously:
1. Zero-infrastructure — one SQLite file, no server required
2. Self-improving — the dream engine autonomously consolidates, compacts, and evolves the memory corpus overnight
3. Math-native — Ramanujan Fourier Coding gives every memory a spectral fingerprint enabling temporal clustering that no embedding model can replicate
4. Agent-first — 26 MCP tools, a backlog system, and an autonomous task executor mean any AI agent can own its own memory lifecycle

Success in 1 year:
- v1.0 ships with codec compression reducing DB size 4×
- 10k+ users running autonomous dream cycles
- recall@5 ≥ 90% on the standard benchmark
- total-recall becomes the default memory layer cited in agent framework tutorials
"""

ARCHITECTURE = """\
graph TD
    subgraph Client["Client Layer"]
        CLI[CLI total-recall]
        MCP[MCP stdio server\\n26 tools]
        HIVE[Hive Mind REST+SSE\\nport 8000]
        UI[Memory Explorer\\nbrowser UI]
    end

    subgraph Core["Core Engine — five interfaces"]
        STORE[MemoryStore\\nSQLite]
        SEG[Segmenter]
        EMB[Embedder\\nMiniLM / Arithmetic]
        CODEC[RFC Codec\\nRamanujan Fourier]
        IDX[Index\\nHNSW + BM25/FTS5]
        SEL[Selector\\nLazyGreedy MMR]
    end

    subgraph Autonomous["Autonomous Layer"]
        DREAM[DreamSandbox\\nREMConfig]
        SCHED[DreamScheduler]
        BACKLOG[Task Backlog\\nMCP: add/list/update]
    end

    subgraph Storage["Storage"]
        DB[(SQLite\\n~/.total_recall.db)]
        HNSW_IDX[(HNSW Index\\nin-memory)]
    end

    CLI --> STORE
    MCP --> STORE
    HIVE --> STORE
    UI --> HIVE

    STORE --> SEG --> EMB --> CODEC --> IDX
    IDX --> SEL
    SEL --> STORE

    DREAM --> STORE
    DREAM --> BACKLOG
    SCHED --> DREAM

    STORE --> DB
    IDX --> HNSW_IDX
"""

ROADMAP = """\
## Current — v0.8.x (May–June 2026)
- [x] 26 MCP tools shipped
- [x] Hive Mind REST+SSE server with Memory Explorer UI
- [x] DreamSandbox: autonomous sleep/dream/REM cycle
- [x] Entity graph (cross-encoder reranking)
- [x] HNSW index for sub-20ms search
- [x] 406 tests passing, recall@5 = 77%
- [x] Vision & Architecture tab in Memory Explorer
- [x] `get_project_context` MCP tool — agents call this at session start
- [x] `/api/tagged/{tag}` endpoint for reliable metadata-filtered lookup

## Next — v0.9.0 (July 2026)
- [ ] RFC Codec: compress stored embeddings 4× with OPQ/PQ
- [ ] recall@5 ≥ 85% gate (currently 77%)
- [ ] Dream cycle codebase scan: auto-evolve backlog from git diff
- [ ] Hive: multi-user auth (HIVE_SECRET), per-agent namespacing
- [ ] `store_memories` bulk MCP tool for batch ingestion
- [ ] VuePress docs complete (CLI reference + MCP setup guide)

## Future — v1.0.0 (Q4 2026)
- [ ] recall@5 ≥ 90% on standard benchmark
- [ ] DB size 4× smaller via codec compression
- [ ] Autonomous PR reviewer (dream cycle reads git diff, opens tasks)
- [ ] Plugin API: custom Segmenter / Embedder / Scorer backends
- [ ] PyPI installs hit 10k/month
"""

def post(payload):
    data = json.dumps(payload).encode()
    req  = urllib.request.Request(
        f"{BASE}/api/store",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        return json.load(resp)

def main():
    entries = [
        ("__vision__",       f"__vision__ {VISION.strip()}",
         {"__tag__": "__vision__", "type": "vision_statement", "version": 1}),
        ("__architecture__", f"__architecture__ ```mermaid\n{ARCHITECTURE.strip()}\n```",
         {"__tag__": "__architecture__", "type": "architecture_diagram", "format": "mermaid", "version": 1}),
        ("__roadmap__",      f"__roadmap__ {ROADMAP.strip()}",
         {"__tag__": "__roadmap__", "type": "project_roadmap", "version": 1}),
    ]
    for tag, text, meta in entries:
        result = post({"text": text, "tier": "semantic", "metadata": meta})
        print(f"  {tag}: {result['id']}")

    print("\nVerifying via get_project_context…")
    mcp_req = {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "get_project_context", "arguments": {}}
    }
    data = json.dumps(mcp_req).encode()
    req  = urllib.request.Request(
        f"{BASE}/mcp/messages?session_id=seed-verify",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            result = json.load(resp)
            ctx = result.get("result", {}).get("content", [{}])[0].get("text", "")
            print(ctx[:600])
    except urllib.error.HTTPError as e:
        print(f"MCP call failed ({e.code}) — DB seeded OK, MCP test skipped")

if __name__ == "__main__":
    main()
