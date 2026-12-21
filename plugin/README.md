# Total Recall for Claude Code

Work a [Total Recall](https://github.com/doochman/total-recall) backlog from Claude Code.

- **The work MCP**, with ten tools: `inbox`, `claim` (the next card or a named one, with its context pack), `context`, `find`, `propose` (file a finding or raise a decision), `ask_team` (ask another team for work your card needs), `evidence`, `release`, `done` (hands the card in for review) and `attach`. There is no decide tool: agents never answer a decision.
- **Two skills**:
  - `tr-harness` works the backlog card by card, to each card's Accept line.
  - `tr-groom` keeps it readable and ranked.

## Install

```
/plugin marketplace add doochman/total-recall
/plugin install total-recall@total-recall
```

Then join your squad's board once, from the personal link you were sent:

```bash
uvx total-recall-board join '<your link>' --no-mcp     # --no-mcp: the plugin already brings the MCP
```

`join` finds or clones the repositories your boards work on and keeps your token in `~/.config/total-recall`. The MCP reads it
from there, so no token is in any repository or on any command line. On your own desk, without a squad, it uses the Hive running
on your own machine. See [docs/JOINING.md](https://doochman.github.io/total-recall/docs/joining.html).
