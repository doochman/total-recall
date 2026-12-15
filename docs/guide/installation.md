# Installation

## Requirements

- Python 3.10 or later
- pip or uv

## Install from PyPI

```bash
# Standard install — neural embeddings (all-MiniLM-L6-v2, ~90 MB one-time download)
pip install total-recall

# Lightweight — pure-Python trigram embedder, no PyTorch required
pip install "total-recall[trigram]"

# With LLM support (Anthropic + OpenAI/GitHub Models)
pip install "total-recall[llm]"

# With LangChain VectorStore / retriever integration
pip install "total-recall[langchain]"

# With LlamaIndex Reader integration
pip install "total-recall[llama-index]"
```

## Install from source

```bash
git clone https://github.com/doochman/total-recall
cd total-recall
pip install -e .
```

## Verify the install

```bash
total-recall --version
total-recall status
```

`status` shows the database path, whether the explorer is running, and whether MCP is wired into VS Code / Claude Desktop.

## First run

The database is created automatically on first use at `~/.total_recall.db`. No setup required.

```bash
total-recall boot .          # index this directory + open explorer
```
