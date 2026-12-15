# MCP Integration

Total Recall includes a full **Model Context Protocol (MCP)** server. Wire it into Claude Desktop or VS Code Copilot and your AI assistant will automatically search your memory during every conversation.

## What is MCP?

MCP (Model Context Protocol) is a standard that lets AI tools call external services as "tools" inside a conversation. When Total Recall is wired in, Claude and GitHub Copilot can call `search_memories`, `store_memory`, `get_context`, and 28 other tools directly.

## Claude Desktop

Add to `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) or `%APPDATA%\Claude\claude_desktop_config.json` (Windows):

```json
{
  "mcpServers": {
    "total-recall": {
      "command": "python",
      "args": ["-m", "total_recall"],
      "env": {
        "TOTAL_RECALL_DB": "~/.total_recall.db"
      }
    }
  }
}
```

Restart Claude Desktop. You will see "total-recall" in the tools panel.

## VS Code Copilot

Add to `.vscode/settings.json` or your user `settings.json`:

```json
{
  "github.copilot.chat.mcp.servers": {
    "total-recall": {
      "command": "python",
      "args": ["-m", "total_recall"],
      "env": {
        "TOTAL_RECALL_DB": "${env:HOME}/.total_recall.db"
      }
    }
  }
}
```

## Custom database per project

To give each project its own memory:

```json
{
  "mcpServers": {
    "total-recall": {
      "command": "python",
      "args": ["-m", "total_recall"],
      "env": {
        "TOTAL_RECALL_DB": "/path/to/my-project/.total_recall.db"
      }
    }
  }
}
```

## Start the server manually

```bash
total-recall serve
```

The server reads JSON-RPC from stdin and writes responses to stdout. This is also the default when running `python -m total_recall` without a subcommand.

## Check MCP status

```bash
total-recall status
```

`status` prints the exact config snippets for Claude Desktop and VS Code if MCP is not yet wired in.
