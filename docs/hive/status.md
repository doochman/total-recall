# hive-status

Ping a running hive server and display health + stats.

```bash
total-recall hive-status [OPTIONS]
```

| Flag | Default | Description |
|---|---|---|
| `--url URL` | `HIVE_URL` env or `http://localhost:8000` | Hive server URL |
| `--secret TOKEN` | `HIVE_SECRET` env | Bearer token |

**Example:**

```bash
total-recall hive-status
total-recall hive-status --url http://hive.internal:9000 --secret mytoken
```

Output shows server uptime, memory count by tier, and connected agents.
