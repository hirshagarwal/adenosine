# Adenosine

Adenosine is a local memory system designed to give AI agents a shared, evolving understanding of a user. The goal is continuity across models and apps. A new agent should know what matters to you, pick up active threads and trace what it remembers back to the original conversation or document.

## How memory works

| Layer | Role in the design |
| --- | --- |
| L1 · Core context | A short, actively maintained portrait of the user and a list of active topics. It keeps enduring context in view even when it's rarely mentioned. |
| L2 · Knowledge and associations | Links between passages often retrieved together, plus optional summaries and facts that cite their evidence. A single passage can support a fact. |
| L3 · Evidence | Searchable question–response exchanges in chats and passages in documents, linked to their neighbors and original text. |
| L4 · Sources | Original conversations and documents, held by the host or imported as snapshots. Edits create new versions. |

**Awake**, the system should learn from ordinary use without extra model calls. Ingestion indexes L3 passages with pointers to L4. Repeated retrieval of passages together should strengthen L2 links over time. Those links suggest relevance, not proof that a passage helped.

**During optional sleep**, a model chosen by the host can review new passages and related groups, distill L2 knowledge and propose revisions to the existing L1 portrait and active topics.

## Retrieving memory

The host supplies L1 separately. Use `fetch` for ranked, budgeted context. It combines direct L3 matches, current L2 concepts and facts, one hop through learned links and evidence recalled for similar past prompts. Each hit explains how it was found. Use `search` to inspect direct matches or history and `read` to follow citations back to L4.

Python and CLI hosts can [record fetches](docs/library.md#fetch-and-log-a-turn) by passing conversation and turn IDs. Only direct L3 hits teach new links. MCP fetch is read-only. L1 core context and authored L2 concepts share [revision history and restore](docs/library.md#edit-core-context-and-concepts). [Fact extraction](examples/consolidate.py) is available today. Automated sleep cycles remain planned.

## Quickstart

From the repository root, use Python 3.10+ with SQLite FTS5 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --all-extras
uv run adenosine --lexical demo
uv run python examples/fetch.py
```

Both examples run in memory. The second compares direct and associative recall for a job interview. For a core-only install, use `python -m pip install -e .` and `python -m adenosine --lexical demo`.

The CLI defaults to `local/archives/memory.db`. SQLite provides keyword search. [Optional local MiniLM embeddings](docs/setup.md#download-optional-semantic-weights-minilm) add semantic search. Use `--lexical` to skip embeddings.

## Connect a source

Use a standalone SQLite archive or [share Lighthouse’s existing SQLite connection](docs/library.md#share-lighthouses-sqlite-database) with isolated Adenosine tables.

[Incremental indexing](docs/library.md#index-an-external-source) lets Lighthouse or another host keep the originals. Send a new exchange or reconcile a complete document. Unchanged units keep their L3 IDs and learned links.

## Import a Claude export

Place `conversations.json` in the Git-ignored `local/` directory. These commands use a separate test archive.

```sh
uv run adenosine --lexical --db local/archives/conversations-test.db import-conversations local/conversations.json
uv run adenosine --lexical --db local/archives/conversations-test.db audit
```

Each linear conversation becomes one L4 transcript. Each user message and its replies form one searchable L3 exchange. The importer skips empty and branched chats, excludes reasoning and tool payloads, and reports changes to previously imported IDs without overwriting them. [Import details and privacy](docs/library.md#import-a-claude-export-for-testing)

## Try the Lighthouse workflow locally

Run `uv run python visualization/live.py` and open [the live inspector](http://127.0.0.1:8765). The sample starts with two imported chats and no feedback. Search for `boarding`, then `bikes` in the same conversation. The two exchanges form an L2 group automatically. **Record use** adds optional feedback.

Use `--conversations local/conversations.json` to start from your own export in memory. [Inspector controls and storage options](visualization/README.md)

## Test and benchmark

```sh
uv run python -m unittest discover
uv run python -m benchmarks --mode keyword
```

Use `--mode both` with the model installed to compare keyword and hybrid retrieval.

## Guides

- [Setup and MCP configuration](docs/setup.md) · [Python and MCP tools](docs/tools.md) · [Lighthouse integration](docs/library.md)
- [Architecture](docs/architecture.md) · [Optional LLM fact extraction](examples/consolidate.py) · [Evaluation](docs/evaluation.md)
- [Local files](local/README.md) · [Live inspector](visualization/README.md)
