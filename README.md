# Adenosine

Adenosine gives AI agents a shared local memory. Each agent can pick up the current context, search past conversations and documents, and trace a result back to the original passage.

Three operations — `read`, `write`, and `search` — are available through Python, the CLI, and a Model Context Protocol (MCP) server. SQLite stores the archive and supports keyword search. Optional local embeddings add semantic search.

## Project structure

| Path | Purpose |
| --- | --- |
| [lighthouse.py](lighthouse.py) | CLI and MCP server |
| [memory.py](memory.py) | Current context, topic history, search, and learned associations |
| [records.py](records.py) and [stores.py](stores.py) | Source records, passages, and SQLite storage |
| [semantics.py](semantics.py) | Optional local embeddings |
| `test_*.py` and [evaluate.py](evaluate.py) | Tests and synthetic retrieval benchmarks |
| [docs/](docs/) | [Setup](docs/setup.md), [tool reference](docs/tools.md), and [architecture](docs/architecture.md) |
