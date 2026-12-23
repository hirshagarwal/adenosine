# Getting started

Run commands from the repository root. The package requires Python 3.10+ with SQLite FTS5.

## Install with `uv` (recommended)

```sh
uv sync --all-extras
uv run adenosine --lexical demo
```

`uv sync --all-extras` creates `.venv/` and installs `adenosine` along with both optional extras (`mcp` and `semantic`).

## Install with `pip`

Create and activate a virtual environment, then install the core package or optional extras:

```sh
python -m venv .venv
source .venv/bin/activate        # macOS / Linux
# .\.venv\Scripts\Activate.ps1   # Windows PowerShell

python -m pip install -e .                 # core (stdlib + SQLite FTS5 only)
python -m pip install -e ".[mcp]"          # + MCP server
python -m pip install -e ".[semantic]"     # + local ONNX embeddings
python -m pip install -r requirements.txt  # pinned full dev environment
```

## Try the local demo

```sh
uv run adenosine --lexical demo
```

The demo uses only the standard library and synthetic data in memory. One agent saves a decision and another retrieves the current context, the topic, and its supporting evidence.

The same commands work with `python -m adenosine` or the `adenosine` console script. By default these use `local/archives/memory.db` and `local/models/` under the working directory (both git-ignored). Pass `--db` and `--model-dir` before the subcommand to select explicit locations. See [the Python integration guide](library.md) to call the library directly.

## Download optional semantic weights (MiniLM)

For local semantic / hybrid search, download the pinned [MiniLM model](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) and tokenizer into `local/models/` with SHA-256 verification:

```sh
./scripts/setup_model.sh     # macOS / Linux
```

```powershell
./scripts/setup_model.ps1    # Windows PowerShell
```

Inference runs locally on CPU. Without the weights the CLI uses keyword search. Pass `--lexical` before a subcommand to force keyword search.

## Create a sample archive

This example imports the public README into a separate persistent SQLite file under `local/archives/`. Set the date to the date of the document when importing your own records. Each import creates a new source ID.

```sh
uv run adenosine --db local/archives/sample.db ingest README.md --date 2026-01-01 --fidelity model --topic Adenosine
uv run adenosine --db local/archives/sample.db search "local memory" --kind passage
uv run adenosine --db local/archives/sample.db write L1 "Review the search results"
uv run adenosine --db local/archives/sample.db read
uv run adenosine --db local/archives/sample.db audit
```

Use `verbatim` only for exact originals. Use `summary` for paraphrases and `model` for model-written notes. See the [tool reference](tools.md) for writing a dated status with evidence and reviewing a source.

## Connect an MCP client

Use a client that supports local MCP over standard input and output. Replace the example paths with absolute paths to the virtual environment's Python executable (`.venv/bin/python` on macOS/Linux, `.venv\Scripts\python.exe` on Windows).

```json
{
  "mcpServers": {
    "adenosine": {
      "command": "/path/to/adenosine/.venv/bin/python",
      "args": [
        "-m", "adenosine",
        "--db", "/path/to/adenosine/local/archives/memory.db",
        "--model-dir", "/path/to/adenosine/local/models",
        "--agent", "local-client",
        "serve"
      ]
    }
  }
}
```

Use the same database for each client, one agent at a time. Set a distinct `--agent` label for each writer and instruct each client to call `read()` on startup. The server cannot force that first call.

## Protect your data

The database stores text, request history, and source paths without application-level encryption. Keep real archives, backups, exports, and local configuration inside the git-ignored `local/` directory (or outside the repository). Import only records you intend to share with the connected client. The host must classify private topics. Review the [privacy controls](tools.md#integration-boundaries) before using personal data.

## Test and evaluate

```sh
uv run python -m unittest -v
uv run python -m benchmarks --mode keyword
```

The suite skips optional integrations when dependencies or model weights are absent. The [transcript evaluation](evaluation.md) writes a Markdown report and a JSON file under `local/reports/`. It includes hybrid search when local dependencies and weights are available. Neither command needs a personal archive.
