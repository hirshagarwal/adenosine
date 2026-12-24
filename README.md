<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="logo/adenosine-mark-dark.svg">
    <img src="logo/adenosine-mark.svg" alt="Adenosine logo" width="38" height="38" align="absmiddle">
  </picture>
  Adenosine
</h1>

Adenosine gives AI agents a shared local memory. Agents can pick up the current focus, search past conversations and documents, and trace each passage back to its source. Python, the CLI and the Model Context Protocol (MCP) server expose `read`, `write` and `search`.

## How memory works

| Layer | What it holds |
| --- | --- |
| L1 · Current context | The agent’s editable focus and a short directory of topics and groups. |
| L2 · Topics and associations | Dated facts linked to evidence and groups of passages repeatedly marked helpful together. |
| L3 · Evidence | Searchable passages with source offsets, speaker labels and links to adjacent passages. |
| L4 · Sources | Immutable snapshots with provenance. Edits create new versions. |

Importing a source creates L4 and L3 records. L2 groups form from explicit feedback on completed requests and fade as that feedback ages. Importing or searching alone gives passages no credit. [How associations work](docs/architecture.md#learned-l2-groups)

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
