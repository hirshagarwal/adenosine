# Adenosine

Adenosine is a local memory system designed to give AI agents a shared, evolving understanding of a user. The goal is continuity across models and apps. A new agent should know what matters to you, pick up active threads and trace what it remembers back to the original conversation or document.

## How memory works

| Layer | Role in the design |
| --- | --- |
| L1 · Core context | A short, actively maintained portrait of the user and a list of active topics. It keeps enduring context in view even when it's rarely mentioned. |
| L2 · Knowledge and associations | Links between passages often retrieved together, plus optional summaries and facts that cite their evidence. A single passage can support a fact. |
| L3 · Evidence | Searchable passages with speaker labels, source offsets and links to adjacent passages. |
| L4 · Sources | Immutable snapshots of conversations and documents. Edits create new versions. |

**Awake**, the system should learn from ordinary use without extra model calls. Ingestion creates L4 sources and indexes L3 passages. Repeated retrieval of passages together should strengthen L2 links over time. Those links suggest relevance, not proof that a passage helped.

**During optional sleep**, a model chosen by the host can review new passages and related groups, distill L2 knowledge and propose revisions to the existing L1 portrait and active topics.

## Intended retrieval behavior

The host supplies L1 as default context. Each fetch searches both L2 and L3. For equally relevant results, prefer a current L2 synthesis, then passages reached through L2 links, then direct L3 matches. A fresh direct match can outrank an older summary. Return a compact set without duplicates, with references back to L4 for verification.

## What works today

Python, the CLI and the Model Context Protocol (MCP) server expose `read`, `write` and `search`. L1 combines editable focus text with an automatically generated directory. Python hosts can [learn L2 links across turns](docs/architecture.md#learned-l2-groups) by supplying conversation and turn IDs. Explicit helpful feedback also builds links. Both signals fade over time. Search can add one related suggestion. A host can also run [fact extraction](examples/consolidate.py) on individual passages.

Automatic expansion of search results through these links, unified ranking and periodic revision of group summaries and L1 are planned.

## Quickstart

From the repository root, use Python 3.10+ with SQLite FTS5 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --all-extras
uv run adenosine --lexical demo
uv run python examples/associations.py
```

Both examples run in memory. The second shows two passages forming a group after two helpful uses, then drifting apart. For a core-only install, use `python -m pip install -e .` and `python -m adenosine --lexical demo`.

The CLI defaults to `local/archives/memory.db`. SQLite provides keyword search. [Optional local MiniLM embeddings](docs/setup.md#download-optional-semantic-weights-minilm) add semantic search. Use `--lexical` to skip embeddings.

## Import a Claude export

Place `conversations.json` in the Git-ignored `local/` directory. These commands use a separate test archive.

```sh
uv run adenosine --lexical --db local/archives/conversations-test.db import-conversations local/conversations.json
uv run adenosine --lexical --db local/archives/conversations-test.db audit
```

Each linear conversation becomes one L4 transcript of visible text turns. The importer skips empty and branched chats, excludes reasoning and tool payloads, and reports changes to previously imported IDs without overwriting them. [Import details and privacy](docs/library.md#import-a-claude-export-for-testing)

## Try the Lighthouse workflow locally

Run `uv run python visualization/live.py` and open [the live inspector](http://127.0.0.1:8765). The sample starts with two imported chats and no feedback. Run the two suggested queries, mark the same passages helpful for each and record each use. Watch the link become an L2 group and enter the L1 directory.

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
