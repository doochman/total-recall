# hive-server

Start the REST + SSE + MCP server for shared memory.

```bash
total-recall hive-server [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--port PORT` | `8000` | Server port |
| `--host HOST` | `0.0.0.0` | Bind address |
| `--secret TOKEN` | `HIVE_SECRET` env | Master bearer token (auth disabled if unset) |
| `--db PATH` | `~/.total_recall.db` | Database to serve |

**Examples:**

```bash
total-recall hive-server                        # start on :8000, no auth
total-recall hive-server --port 9000 --secret mytoken
total-recall hive-server --db /shared/team.db
```

## Endpoints (summary)

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Health check + stats |
| `POST` | `/memories` | Store a memory |
| `GET` | `/memories/search?q=…` | Semantic search |
| `GET` | `/memories/recent` | Recent memories |
| `GET` | `/stream` | SSE stream of new memories |
| `POST` | `/mcp` | MCP JSON-RPC endpoint |

## thin-client live-sync

Run `live-sync` on a machine without a local database — push indexed memories to a remote hive server:

```bash
HIVE_URL=http://hive.internal:8000 HIVE_SECRET=mytoken \
  total-recall live-sync ./src
```
