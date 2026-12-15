# Hive Mind

The Hive Mind is an optional REST + SSE + MCP server for sharing memory across multiple agents, machines, or team members.

## Overview

By default, Total Recall stores memory locally in a single user's `~/.total_recall.db`. The Hive Mind server exposes that database (or a dedicated one) over HTTP so that multiple agents can read and write shared memory simultaneously.

```
Agent A (machine 1) ──┐
Agent B (machine 2) ──┤──→ hive-server (:8000) ──→ shared.db
Agent C (VS Code)   ──┘
```

Use cases:
- Team shared memory (architecture decisions, onboarding docs)
- Multi-agent pipelines (one agent indexes, another searches)
- `live-sync` thin-client mode — lightweight nodes push indexed memories to a central hive

## Authentication

Auth is disabled when `HIVE_SECRET` is not set (dev/local use only).

| Variable | Description |
|---|---|
| `HIVE_SECRET` | Master bearer token. Set this on the server. |
| `HIVE_READ_TOKEN` | Read-only token for consumer agents |
| `HIVE_ADMIN_TOKEN` | Admin token with full access + tier management |
| `HIVE_URL` | Default hive URL for `live-sync` thin-client mode |
