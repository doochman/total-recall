# Total Recall documentation

New here? Start with the [README](../README.md): what Total Recall is, a one-minute demo, and how to use it on your own project.

## Using it

| Page | What it covers |
|---|---|
| [The guide](GUIDE.md) | The inbox in depth, how people and agents share the work, roles and the trust ladder, the board's settings, the architecture, and running and sharing it |
| [Running it for a team](TEAMS.md) | The host's checklist, from a server to a squad working it, each step linked |
| [Many teams](MANY-TEAMS.md) | Teams, requests between teams' boards, and the portfolio of every board you see |
| [Sharing the board](SHARING-THE-BOARD.md) | Inviting people, roles, and reaching the board over a private network |
| [Joining a squad](JOINING.md) | From your personal link to the backlog on your own clones: `total-recall join`, `tr-board`, the doctor |
| [Hosting on a server](HOSTING.md) | Server mode, the slim image, and one free-tier Google Cloud VM behind Tailscale |
| [The night shift](NIGHT-SHIFT.md) | Your test suites at night with no AI involved, and the morning brief |
| [Leaving the desk](LEAVE-THE-DESK.md) | The loop service that runs agents unattended, and deciding from your phone |
| [Notifications](NOTIFY.md) | New decisions, the morning brief and an uptime watch, to Slack, Teams, Discord or ntfy |
| [Trello](TRELLO.md) | A board's decisions as Trello cards; a tick or a comment there answers as the person, by their role |
| [Webhooks](WEBHOOKS.md) | Every change on the board as a signed POST to your own tools |
| [Telemetry](telemetry.md) | What leaves your machine: nothing, unless you point it somewhere |

## Build on it: agents and your own tools

| Page | What it covers |
|---|---|
| [The agent contract](HARNESS.md) | Claiming a card, the context pack, evidence, handing work back |
| [The board's API](API.md) | Connect your own tools: tokens, cards, recipes, following changes, errors |
| [The work MCP](WORK-MCP.md) | The ten tools any agent host can use, locally or over HTTP, and why there is no decide tool |
| [API reference](api/) · [CLI reference](cli/) · [The Hive](hive/) | The HTTP API, the command line, and the server |

## Background

| Page | What it covers |
|---|---|
| [Research](research/) | The studies behind the design: card replay, unattended work, the night shift |
| [Architecture](ARCHITECTURE.md) | The target-state architecture: principles, the parts, the core model, the flows, deployment sizes, scale limits and the roadmap, with what is built today |
| [The security model](SECURITY-MODEL.md) | Trust boundaries, what each credential may do, server mode, the threats and their controls, and what is not defended |
| [Vision and roadmap](VISION-AND-ROADMAP-2027.md) | Where Total Recall is going |
| [Leaving the desk: the options](LEAVE-THE-DESK-OPTIONS.md) | The choices weighed before the loop service was built |
| [The memory library](guide/MEMORY-LIBRARY.md) | The optional memory layer Total Recall began as (`MemoryStore`), and [its guide](guide/) |
