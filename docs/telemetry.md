# Telemetry: nothing leaves the machine

Total Recall sends **no data anywhere**. There is no usage reporting, no install ping and no crash reporting.

- The backlog, the memory store, the ledger and the night shift's results are files on this computer (one SQLite file and a
  state folder). Nothing is uploaded.
- Network calls happen only where you point them: a local model (Ollama), GitHub through your own `gh` (pr_sync, dispatch),
  Claude through your own `claude` (loopd, the early riser), and notifications you configure (ntfy, Discord).
- `src/total_recall/_telemetry.py` is structured logging, with optional OpenTelemetry tracing to an endpoint **you** set
  (for example `http://localhost:4317`). With no endpoint set, nothing is exported.

An earlier version of this page described opt-in anonymous usage pings (`_usage.py`, `config set usage.enabled`). That code was
never called and the command never existed; both are removed (13 December 2026), so the page and the code now match.
