# Core Commands

## boot

Start the live-sync indexer and Memory Explorer in one shot. This is the recommended entry point.

```bash
total-recall boot [path] [OPTIONS]
```

Watches `path` for file changes, indexes them into the memory database, and opens the force-graph Memory Explorer simultaneously. Press `Ctrl-C` to stop both.

| Flag | Default | Description |
|---|---|---|
| `path` | `.` | Directory to watch and index |
| `--db PATH` | `~/.total_recall.db` | Database path |
| `--port PORT` | `7681` | Explorer server port |
| `--host HOST` | `localhost` | Explorer server host |
| `--force` | off | Re-index files even if unchanged |
| `--tier` | `episodic` | Default tier for new memories |
| `--exts EXT…` | all | Only index these extensions, e.g. `.py .md` |
| `--strategy` | `functions` | Chunking strategy: `functions`, `fixed`, `sentences` |
| `--no-explore` | off | Start indexer only, skip opening the explorer |
| `--no-map` | off | Skip repo map generation |
| `--pagerank` | off | Sort repo map entries by PageRank |
| `--dream` | off | Also start the REM daemon after indexing |
| `--backlog` | off | Enable backlog agent in dream cycles (requires API key) |
| `--idle MINUTES` | `20` | Idle minutes before dream triggers |

**Examples:**

```bash
total-recall boot .
total-recall boot ./src
total-recall boot ./src --db ~/.myproject.db --force
total-recall boot . --exts .py .md --tier semantic
total-recall boot . --dream                   # index + explore + dream
total-recall boot . --dream --backlog         # full autonomous stack
total-recall boot . --no-explore --dream      # headless index + dream
```

---

## live-sync

Headless file watcher. Watches a directory and indexes changes continuously without opening the explorer.

```bash
total-recall live-sync [path] [OPTIONS]
```

`boot` calls `live-sync` internally. Use `live-sync` directly when you don't want the browser UI.

```bash
total-recall live-sync ./src
total-recall live-sync . --db ~/.myproject.db
```

---

## explore

Open (or re-open) the force-graph Memory Explorer without re-indexing.

```bash
total-recall explore [OPTIONS]
```

```bash
total-recall explore
total-recall explore --port 7682
```

---

## search

Hybrid semantic + keyword search.

```bash
total-recall search QUERY [OPTIONS]
```

**Pipeline**: float16 cosine (all-MiniLM-L6-v2) + FTS5 BM25 union. Fusion modes:
- **default** — FTS5 keyword-hit candidates get a +15% cosine lift
- `--rrf` — Reciprocal Rank Fusion (Cormack et al. 2009, k=60)
- `--expand` — PRF query expansion: blends top-3 hits into the query embedding

| Flag | Default | Description |
|---|---|---|
| `QUERY` | required | Natural-language search query |
| `--k N` | `5` | Number of results to return |
| `--tier` | all | Restrict to one tier |
| `--db PATH` | `~/.total_recall.db` | Database path |
| `--expand` | off | Enable PRF query expansion |
| `--rrf` | off | Use Reciprocal Rank Fusion |
| `--entity-expand` | off | Blend entity embedding centroids into the query vector |
| `--rerank` | off | Cross-encoder reranking of top-20 results |
| `--hyde` | off | HyDE: generate a hypothetical answer and embed it as the query |
| `--tag TAG` | — | Filter to memories with this tag |

**Examples:**

```bash
total-recall search 'JWT token validation'
total-recall search 'auth logic' --k 10 --tier semantic
total-recall search 'timeout bug' --rrf
total-recall search 'auth logic' --entity-expand
total-recall search 'auth logic' --rerank
total-recall search 'auth logic' --db ~/.myproject.db
```

---

## store

Store a single piece of text as a memory.

```bash
total-recall store [TEXT] [OPTIONS]
```

Stdin piping is supported — omit `TEXT` or pass `-` to read from stdin.

| Flag | Default | Description |
|---|---|---|
| `TEXT` | stdin | Text to store. Omit to read from stdin. |
| `--tier` | `episodic` | Memory tier |
| `--tag TAG` | — | Tag the memory |
| `--db PATH` | `~/.total_recall.db` | Database path |

**Examples:**

```bash
total-recall store 'Decided to use Postgres instead of SQLite'
total-recall store 'Auth uses JWT, refresh tokens expire after 7 days' --tier episodic
total-recall store 'Bug: race condition in pool.acquire()' --tier working
total-recall store 'See ARCHITECTURE.md §3 for RPC design' --tag decision
echo 'Note from script' | total-recall store
cat README.md | head -20 | total-recall store --tier semantic
```

---

## ask

Natural-language Q&A against your memory. Alias for `search` with nicer output and a higher default `k`.

```bash
total-recall ask QUESTION [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `QUESTION` | required | Natural-language question |
| `--k N` | `8` | Number of memories to consult |
| `--tier` | all | Restrict to one tier |
| `--tag TAG` | — | Filter by tag |
| `--db PATH` | `~/.total_recall.db` | Database path |

**Examples:**

```bash
total-recall ask 'what did we decide about auth?'
total-recall ask 'how does the pool work?' --k 8
total-recall ask 'open bugs' --tag bug
total-recall ask 'key decisions this week' --tier semantic
```

---

## store-file

Ingest a file or directory tree into memory as overlapping text chunks.

```bash
total-recall store-file PATH [OPTIONS]
```

Each chunk is embedded and indexed for semantic + keyword search.

| Flag | Default | Description |
|---|---|---|
| `PATH` | required | File or directory to ingest |
| `--tier` | `semantic` | Memory tier |
| `--chunk-size N` | `400` | Characters per chunk |
| `--overlap N` | `80` | Overlap between consecutive chunks |
| `--ext EXT…` | all | Only ingest files with these extensions |
| `--max-file-bytes` | — | Skip files larger than this |
| `--db PATH` | `~/.total_recall.db` | Database path |

**Examples:**

```bash
total-recall store-file README.md
total-recall store-file src/auth.py --tier episodic
total-recall store-file ./src --ext .py .md --tier semantic
total-recall store-file ./docs --chunk-size 800 --overlap 120
```

---

## stats

Print a breakdown of stored memories by tier — count, capacity, and fill percentage.

```bash
total-recall stats [--db PATH]
```

---

## status

Show a live environment dashboard: database path, live-sync status, explorer status, MCP server status, VS Code config, Claude Desktop config. Prints exact config snippets to wire up MCP when not yet done.

```bash
total-recall status [--db PATH]
```

---

## serve

Start the MCP stdio server. Reads JSON-RPC from stdin, writes responses to stdout. This is the default when running `python -m total_recall` without a subcommand.

```bash
total-recall serve
```

See [MCP Integration](/guide/mcp.md) for configuration.
