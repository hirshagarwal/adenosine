# Embedding Adenosine in Lighthouse

Install from the Lighthouse environment. For sibling checkouts, run this from the Lighthouse directory.

```sh
python -m pip install ../adenosine
```

Use `python -m pip install -e ../adenosine` while developing. The wheel installs the `adenosine` package and CLI. Importing it leaves host modules such as `memory` alone. The core uses the standard library and SQLite with FTS5. It opens no database, loads no model and starts no server on import.

## Index an external source

Keep the original in Lighthouse or another host. Adenosine stores L3 text for search and a source entry with provenance, without a second L4 body. Each unit has a stable key and a locator within a particular revision. Only a trusted host supplies readers and updates. A source ID is opaque and grants no access by itself.

For a completed exchange, send just the new unit. The following standalone example uses host-assigned turn IDs as keys and locators.

```python
from adenosine import ExternalSource, InMemoryStore, Memory
from adenosine.units import exchange_unit

source = ExternalSource("my-app", "conversation", "career")
metadata = dict(title="Job search", author="host", fidelity="model", date="2026-01-15")

with InMemoryStore() as store:
    first = exchange_unit("q1", "Anima?", "January.")
    ref = store.index_external(source, "1", [first], **metadata)
    original, = store.evidence(ref)
    second = exchange_unit("q2", "Salary?", "$200k.")
    store.index_external(source, "2", [second], expected_revision="1", **metadata)
    assert store.evidence(ref)[0] == original
    print(Memory(store).fetch("salary").public())
```

- Keep keys stable when text moves. Pass `removed=["q1"]` alongside a new revision to retire a unit. Use `replace=True` only for a complete ordered manifest, since omissions then mean deletion.
- For Markdown, use `list(markdown_units(text))` from `adenosine.units`. Sections use ATX headings and occurrence numbers. Renaming a heading or reordering duplicate headings can change identity. For Claude JSON, use `list(claude_units(chat))` with one linear conversation per source. Use the chat UUID as its source ID. Message UUIDs identify exchanges.
- The host must notify Adenosine when data changes or disappears. Call `store.remove_external(source, expected_revision="2")` for a deleted source. This removes the local source, its units, dependent records (including linked L1 focus), and associated retrieval history. It leaves the host original untouched. Preview the impact with `store.forget(ref)` before removal. Match the original `private_topic` for scoped sources. Treat the index and backups as sensitive because L3 includes the searchable text.

A unit edit retires the old passage and its dependent facts. Authored notes and L1 can retain stale citations. Earlier logs may still contain prompts and retired IDs. Cite individual L3 units when writing facts. Changing fidelity requires a complete manifest.

## Connect a Lighthouse transcript reader

```python
from adenosine import Memory
from adenosine.lighthouse import TranscriptAdapter, index_transcript

ref = index_transcript(store, transcripts, transcript_id, author="lighthouse", fidelity="model")
memory = Memory(store, external_adapters={
    ("lighthouse", "transcript"): TranscriptAdapter(transcripts)
})
pages = memory.expand(store.evidence(ref)[0], before=1, after=1)
```

This adapter reads a complete pinned Lighthouse revision to reconcile the index. Use it for initial sync and hosts with a paged text interface. Human/Assistant transcripts use exchange positions as keys. Appends keep those positions stable. For inserts and reordering, prefer native message IDs with the unit API. Expansion reads the pinned revision again. The reader must be authorized for that scope. For a private reader, supply the same `private_topic` to the indexer, `Memory` and `TranscriptAdapter`.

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

## Fetch and log a turn

Use one stable conversation ID per thread and one turn ID per user message. Each lookup within a turn gets its own globally unique fetch ID. Reuse it only when retrying that lookup. A retry recomputes against current memory and preserves the original log entry. The host can omit the fetch ID to generate one.

```python
result = memory.fetch(
    "Anima", prompt="Help me prepare for the Anima call",
    conversation_id="career-2", turn_id="1", fetch_id="career-2-1-company",
    token_budget=2000,
)
for hit in result.hits:
    print(hit.reason, hit.record.ref, hit.record.content)
```

The equivalent CLI call uses the selected archive. For an unlogged lookup omit the conversation, turn and fetch IDs.

```sh
uv run adenosine fetch Anima --prompt "Help me prepare for the Anima call" \
  --conversation-id career-2 --turn-id 1 --fetch-id career-2-1-company
```

Treat the prompt and query as archive data. Use these IDs only for requests appropriate to retain in public memory. `store.fetches()` exposes the host log of candidates and delivered references. A delivered hit means Adenosine returned it to the host. Only the host can establish whether it reached the model or helped.

Use `associations=False` and `intent=False` (CLI `--no-associations --no-intent`) for a comparison without learned paths. For a direct L3 baseline, use `memory.search(query, kind="passage")`. Use `search` for historical queries as well.

## Read surrounding exchanges

For a conversation hit with `hit.record.turns`, expand by exchange ID. The result includes the anchor, in chronological order with its neighbors from the same source revision. Expansion gives no association credit. By default it is read-only. For an exchange delivered by a logged fetch, pass `fetch_id=result.fetch_id` to `memory.expand` to append the expansion to that lookup’s history.

```python
for part in memory.expand(hit.record.ref, before=2, after=2):
    print(part.record.content, end="")
    while part.next_offset is not None:
        part = memory.read(part.record.ref, offset=part.next_offset)
        print(part.record.content, end="")
```

## Import a Claude export for testing

From the repository root in PowerShell, use a separate local archive. The first line makes the source checkout available without installation.

```powershell
$env:PYTHONPATH = "src"
.venv\Scripts\python.exe -m adenosine --lexical --db local/archives/conversations-test.db import-conversations local/conversations.json
.venv\Scripts\python.exe -m adenosine --lexical --db local/archives/conversations-test.db audit
```

The archive contains personal text. Keep it local. By default all its readers can search it. For scoped access, add `--private-topic NAME` before the subcommand on both import and search. The lexical option skips embedding generation.

The importer streams a UTF-8 JSON array. Each linear chat becomes one L4 snapshot dated by `updated_at`, with origin `claude:<uuid>`. Only human and assistant text blocks enter the transcript. Flat message text, summaries, attachments, tool payloads and reasoning blocks are excluded. Mixed transcripts use model fidelity so they cannot certify quotes. Each visible human message starts an L3 exchange that includes the assistant replies up to the next human message. The importer uses the message boundaries in the export, so blank lines and headings inside answers stay together.

To try the new grouping on previously imported data, import the original export into a fresh archive or start the in-memory inspector with `uv run python visualization/live.py --conversations local/exports/conversations.json`. Existing archives retain their passage IDs and associated feedback. Rebuilding search indexes does not change passage boundaries.

Run one importer per archive. Each snapshot commits separately. After interruption, rerun the command to resume. The JSON report counts unchanged and changed IDs within the same privacy scope. Both are skipped to preserve the existing dataset. Use a fresh database to test a revised export. Empty, nonlinear (including branched or out-of-order) and invalid conversations are counted separately. Malformed JSON stops the run.

## Use the memory API

`Memory.read()` returns a `Page`. `Memory.write(...)` returns a reference. `Memory.search(...)` returns a list of pages. Use `page.public()` for a JSON-compatible representation. See the [tool reference](tools.md) for fields, provenance and permissions. Keep the store under host control and expose only the intended operations.

Reuse the same database path across requests. Each store belongs to the thread that opened it. Close it with a `with` block. Use `InMemoryStore()` for a disposable archive. For local semantic retrieval install `python -m pip install "../adenosine[semantic]"`, [prepare the weights](setup.md#install-optional-features), and pass an explicit `encoder=MiniLM(model_dir)` to the store. A host can reuse the encoder. Opening a store with an encoder indexes any missing vectors synchronously.
