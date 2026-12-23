# Adenosine

Adenosine gives AI agents a shared local memory. Each agent can pick up the current context, search past conversations and documents, and trace a result back to the original passage.

Three operations — `read`, `write`, and `search` — are available through Python, the CLI, and a Model Context Protocol (MCP) server. SQLite stores the archive and supports keyword search. Optional local embeddings add semantic search.

## Try it

With Python 3.10+ and SQLite FTS5, run the standalone demo from the checkout or install the package into a host application's environment.

```sh
python -m adenosine --lexical demo
python -m pip install .
adenosine --lexical demo
```

```python
from adenosine import InMemoryStore, Memory

with InMemoryStore() as store:
    agent = Memory(store, author="lighthouse")
    agent.write("L1", "Prepare the agenda")
    print(agent.read().record.content)
```

See [embedding in Lighthouse](docs/library.md) for persistent storage and importing a paginated transcript. The [setup guide](docs/setup.md) covers standalone commands, local models and MCP.

## Test and measure retrieval

```sh
python -m unittest -v
python evaluate.py --mode keyword
```

The [benchmark guide](docs/evaluation.md) explains the 500 generated conversations, three checked-in examples, local datasets, optional hybrid comparison and Markdown reports.

## Project structure

| Path | Purpose |
| --- | --- |
| [adenosine/](adenosine/) | Installable Python package and [Lighthouse adapter](adenosine/lighthouse.py) |
| [cli.py](adenosine/cli.py) | CLI and MCP server, also available through the original [launcher](lighthouse.py) |
| [memory.py](adenosine/memory.py) | Current context, topic history, search, and learned associations |
| [records.py](adenosine/records.py) and [stores.py](adenosine/stores.py) | Source records, passages, and SQLite storage |
| [semantics.py](adenosine/semantics.py) | Optional local embeddings |
| `test_*.py`, [evaluate.py](evaluate.py) and [benchmarks/](benchmarks/) | Tests, local transcript generator and reporting |
| [docs/](docs/) | [Setup](docs/setup.md), [tool reference](docs/tools.md), and [architecture](docs/architecture.md) |
