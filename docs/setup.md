# Getting started

Run commands from the repository root. The package requires Python 3.10+ with SQLite FTS5. The examples use Python 3.14. Use `py -3.14` on Windows if `python` points to another interpreter.

## Try the local demo

```sh
python lighthouse.py --lexical demo
```

The demo uses only the standard library and synthetic data in memory. One agent saves a decision and another retrieves the current context, the topic, and its supporting evidence.

The same commands work with `python -m adenosine` or the `adenosine` command after `python -m pip install .`. These use `.local/memory.db` and `.models/` under the **working directory**. The original `lighthouse.py` launcher keeps both defaults relative to the checkout. Pass `--db` and `--model-dir` before the subcommand to select explicit locations. See [the Python integration guide](library.md) to call the library directly.

## Install optional features

Create a virtual environment and activate it with the command for your shell.

```sh
python -m venv .venv
```

| Shell | Activate |
| --- | --- |
| PowerShell | `.\.venv\Scripts\Activate.ps1` |
| Bash or Zsh | `source .venv/bin/activate` |

Install the pinned development environment with the virtual environment active. For just the standalone MCP server or embeddings, the package also offers `python -m pip install ".[mcp]"` and `python -m pip install ".[semantic]"`.

```sh
python -m pip install -r requirements.txt
```

For semantic search, run [setup_model.ps1](../setup_model.ps1) in PowerShell. It downloads a pinned [MiniLM model](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) and tokenizer to `.models/` and verifies their checksums. The model targets AVX2 CPUs. Inference runs locally. Without the weights the CLI uses keyword search. Pass `--lexical` before a subcommand to force keyword search.

```powershell
./setup_model.ps1
```

## Create a sample archive

This example imports the public README into a separate persistent SQLite file. Set the date to the date of the document when importing your own records. Each import creates a new source ID.

```sh
python lighthouse.py --db .local/sample.db ingest README.md --date 2026-01-01 --fidelity model --topic Adenosine
python lighthouse.py --db .local/sample.db search "local memory" --kind passage
python lighthouse.py --db .local/sample.db write L1 "Review the search results"
python lighthouse.py --db .local/sample.db read
python lighthouse.py --db .local/sample.db audit
```

Use `verbatim` only for exact originals. Use `summary` for paraphrases and `model` for model-written notes. See the [tool reference](tools.md) for writing a dated status with evidence and reviewing a source.

## Connect an MCP client

Use a client that supports local MCP over standard input and output. Replace the example paths with absolute paths to the virtual environment's Python executable and the server script. On Windows, the executable is `.venv\Scripts\python.exe`. Use forward slashes or escape backslashes in JSON.

```json
{
  "mcpServers": {
    "adenosine": {
      "command": "/path/to/adenosine/.venv/bin/python",
      "args": [
        "/path/to/adenosine/lighthouse.py",
        "--agent", "local-client",
        "serve"
      ]
    }
  }
}
```

The server uses `.local/memory.db` under the repository by default. To use a different archive, add `"--db", "/absolute/path/to/memory.db"` before `"serve"`. Use the same database for each client, one agent at a time. Set a distinct `--agent` label for each writer and instruct each client to call `read()` on startup. The server cannot force that first call.

## Protect your data

The database stores text, request history, and source paths without application-level encryption. Keep real archives, backups, transcripts, and local configuration outside public repositories. Import only records you intend to share with the connected client. The host must classify private topics. Review the [privacy controls](tools.md#integration-boundaries) before using personal data.

## Test and evaluate

```sh
python -m unittest -v
python evaluate.py
```

The suite skips optional integrations when dependencies are absent. The [transcript evaluation](evaluation.md) writes a Markdown report and a JSON file under `reports/`. It includes hybrid search when local dependencies and weights are available. Neither command needs a personal archive.
