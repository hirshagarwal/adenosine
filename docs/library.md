# Embedding Adenosine in Lighthouse

Install from the Lighthouse environment. For sibling checkouts, run this from the Lighthouse directory.

```sh
python -m pip install ../adenosine
```

Use `python -m pip install -e ../adenosine` while developing. The wheel installs the `adenosine` package and CLI. Importing it leaves host modules such as `memory` alone. The core uses the standard library and SQLite with FTS5. It opens no database, loads no model and starts no server on import.

## Import one approved snapshot

The following host function accepts an existing Lighthouse `TranscriptStore` instance and a transcript ID. Give it a dedicated Adenosine SQLite file in a directory the host owns. Keep it separate from Lighthouse's `library.sqlite3`.

```python
from adenosine import Memory, SQLiteStore
from adenosine.lighthouse import ingest_transcript


def capture(db_path, transcripts, transcript_id, *, fidelity, private_topic,
            revision=None, previous_source=None):
    with SQLiteStore(db_path) as store:
        source = ingest_transcript(
            store, transcripts, transcript_id, author="lighthouse-import",
            fidelity=fidelity, private_topic=private_topic,
            revision=revision, replaces=previous_source,
        )
        return source, store.evidence(source)


def lookup(db_path, query, *, private_topic=None):
    with SQLiteStore(db_path) as store:
        agent = Memory(store, author="lighthouse", private_topic=private_topic)
        return [page.public() for page in agent.search(query, kind="passage")]
```

The host selects the transcript, privacy scope and fidelity. Use `private_topic=None` only for shareable material. Use `verbatim` for an exact original, `summary` for a paraphrase and `model` for model-written text. See [integration boundaries](tools.md#integration-boundaries).

- The adapter calls `transcripts.read` with the same revision across pages and checks offsets and final length. If Lighthouse raises `TranscriptConflict`, re-read the metadata before retrying. A partial snapshot is never ingested.
- `origin` is `transcript:<id>`. The default date is the day of `updated_at`. Pass `date="YYYY-MM-DD"` to supply an event date. Source text is preserved. For compatibility, titles and tags have whitespace normalized, titles are limited to 240 characters and the first 16 tags become topics.
- Each call creates an immutable source. Keep a host mapping from transcript ID and revision to the returned source ID. Skip already captured revisions. For an edit, pass the prior source as `replaces` in the same scope. Historical searches can still retrieve earlier snapshots. Deleting a Lighthouse transcript does not delete previously captured copies.

## Import a Claude export for testing

From the repository root in PowerShell, use a separate local archive. The first line makes the source checkout available without installation.

```powershell
$env:PYTHONPATH = "src"
.venv\Scripts\python.exe -m adenosine --lexical --db local/archives/conversations-test.db import-conversations local/conversations.json
.venv\Scripts\python.exe -m adenosine --lexical --db local/archives/conversations-test.db audit
```

The archive contains personal text. Keep it local. By default all its readers can search it. For scoped access, add `--private-topic NAME` before the subcommand on both import and search. The lexical option skips embedding generation.

The importer streams a UTF-8 JSON array. Each linear chat becomes one L4 snapshot dated by `updated_at`, with origin `claude:<uuid>`. Only human and assistant text blocks enter the transcript. Flat message text, summaries, attachments, tool payloads and reasoning blocks are excluded. Mixed transcripts use model fidelity so they cannot certify quotes. The normal L3 passage index is built automatically.

Run one importer per archive. Each snapshot commits separately. After interruption, rerun the command to resume. The JSON report counts unchanged and changed IDs within the same privacy scope. Both are skipped to preserve the existing dataset. Use a fresh database to test a revised export. Empty, nonlinear (including branched or out-of-order) and invalid conversations are counted separately. Malformed JSON stops the run.

## Use the memory API

`Memory.read()` returns a `Page`. `Memory.write(...)` returns a reference. `Memory.search(...)` returns a list of pages. Use `page.public()` for a JSON-compatible representation. See the [tool reference](tools.md) for fields, provenance and permissions. Keep the store under host control and expose only the intended operations.

Reuse the same database path across requests. Each store belongs to the thread that opened it. Close it with a `with` block. Use `InMemoryStore()` for a disposable archive. For local semantic retrieval install `python -m pip install "../adenosine[semantic]"`, [prepare the weights](setup.md#install-optional-features), and pass an explicit `encoder=MiniLM(model_dir)` to the store. A host can reuse the encoder. Opening a store with an encoder indexes any missing vectors synchronously.
