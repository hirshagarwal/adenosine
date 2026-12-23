# Adenosine

Adenosine gives AI agents a shared local memory. Each agent can pick up the current context, search past conversations and documents, and trace a result back to the original passage.

Three operations — `read`, `write`, and `search` — are available through Python, the CLI, and a Model Context Protocol (MCP) server. SQLite stores the archive and supports keyword search. Optional local embeddings (`all-MiniLM-L6-v2` via ONNX) add semantic search.

## Repository structure

```text
adenosine/
├── src/adenosine/         # Core Python package (memory, records, stores, semantics, cli, lighthouse)
├── tests/                 # Unit & integration tests (memory, layers, library, stdio MCP, benchmarks)
├── benchmarks/            # Evaluation CLI (`python -m benchmarks`), corpus generator, metrics & reports
│   └── fixtures/          # Committed public benchmark fixture (examples.jsonl)
├── scripts/               # Optional local setup scripts (setup_model.sh, setup_model.ps1)
├── docs/                  # Architecture, setup, library embedding, evaluation, and MCP tool docs
├── visualization/         # Offline browser recall explorer demo
├── logo/                  # Brand mark assets
├── local/                 # ALL non-committed local files (git-ignored except local/README.md)
│   ├── archives/          # Persistent SQLite archives (default: local/archives/memory.db)
│   ├── models/            # Downloaded MiniLM weights (model.onnx, tokenizer.json)
│   ├── exports/           # Raw personal exports (never committed)
│   ├── corpora/           # Local & generated JSONL benchmark corpora
│   ├── reports/           # Benchmark Markdown + JSON reports
│   └── claude_test/       # Optional local ingestion & testing harnesses
├── pyproject.toml         # Package metadata, optional extras (`mcp`, `semantic`), CLI entry point
├── uv.lock                # Locked dependency graph for `uv`
└── requirements.txt       # Pinned pip requirements (equivalent to `--all-extras`)
```

> **Committed vs. uncommitted:** Everything under `src/`, `tests/`, `benchmarks/`, `scripts/`, `docs/`, `visualization/`, and `logo/` is version-controlled. Everything you drop or generate inside `local/` (except [`local/README.md`](local/README.md)) is git-ignored.

## Quickstart

With Python 3.10+ and [`uv`](https://docs.astral.sh/uv/):

```sh
# Install adenosine + optional MCP and semantic search dependencies into .venv/
uv sync --all-extras

# Run the standalone in-memory demo (no files written)
uv run adenosine --lexical demo
```

Or with standard `pip` (core library uses only the Python standard library + SQLite FTS5):

```sh
python -m pip install -e .
python -m adenosine --lexical demo
```

```python
from adenosine import InMemoryStore, Memory

with InMemoryStore() as store:
    agent = Memory(store, author="lighthouse")
    agent.write("L1", "Prepare the agenda")
    print(agent.read().record.content)
```

## Optional local embeddings (MiniLM)

Download the pinned quantized MiniLM weights into `local/models/` (git-ignored):

```sh
./scripts/setup_model.sh        # macOS / Linux
./scripts/setup_model.ps1       # Windows PowerShell
```

Without `local/models/`, Adenosine automatically uses lexical (SQLite FTS5) search.

## Test and benchmark

```sh
# Run the full unit & integration test suite
uv run python -m unittest -v

# Run retrieval benchmarks (writes reports to local/reports/)
uv run python -m benchmarks --mode keyword
uv run python -m benchmarks --mode both          # keyword vs. hybrid (requires local/models/)
```

## Documentation

| Guide | Contents |
| --- | --- |
| [docs/setup.md](docs/setup.md) | Environment setup (`uv` / `pip`), CLI usage, MiniLM weights, and MCP client config |
| [docs/architecture.md](docs/architecture.md) | L1–L4 memory model, SQLite storage, chunking, ranking, and integrity controls |
| [docs/tools.md](docs/tools.md) | MCP & Python `read` / `write` / `search` reference and privacy boundaries |
| [docs/library.md](docs/library.md) | Embedding Adenosine in Lighthouse and importing paginated transcripts |
| [docs/evaluation.md](docs/evaluation.md) | Benchmark metrics, synthetic & local JSONL corpora, and baseline comparisons |
| [local/README.md](local/README.md) | Layout of the git-ignored `local/` workspace |
| [visualization/README.md](visualization/README.md) | Offline interactive recall explorer |
