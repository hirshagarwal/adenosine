# Local (uncommitted) workspace

Everything in this directory **except this `README.md`** is ignored by git (`.gitignore`). Use it for all personal data, local databases, downloaded models, generated corpora, benchmark reports, and ad-hoc test scripts.

| Subdirectory | Purpose |
| --- | --- |
| `archives/` | Persistent SQLite memory archives (default: `local/archives/memory.db`) |
| `models/` | Optional local MiniLM weights (`model.onnx`, `tokenizer.json`) downloaded by `scripts/setup_model.*` |
| `exports/` | Raw personal exports (e.g. Claude `conversations.json`) |
| `corpora/` | Local JSONL benchmark corpora and `generated/` synthetic corpora |
| `reports/` | Markdown + JSON reports written by `python -m benchmarks` |
| `claude_test/` | Optional personal ingestion/testing harness and custom `questions.json` |
