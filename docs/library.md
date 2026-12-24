# Embedding Adenosine in Lighthouse

Install from the Lighthouse environment. For sibling checkouts, run this from the Lighthouse directory.

```sh
python -m pip install ../adenosine
```

Use `python -m pip install -e ../adenosine` while developing. The wheel installs the `adenosine` package and CLI. Importing it leaves host modules such as `memory` alone. The core uses the standard library and SQLite with FTS5. It opens no database, loads no model and starts no server on import.

## Share Lighthouse’s SQLite database

Use `LighthouseStore` with a connection opened by Lighthouse. In a host migration, call `initialize_schema()` once to create the `adenosine_` tables, indexes and FTS5 index. Opening the adapter alone does not migrate the database. The host owns the connection, transaction boundaries, backups and maintenance.

```python
from adenosine import LighthouseStore, Memory

def migrate(connection):
    with connection:
        LighthouseStore(connection).initialize_schema()

def recall(connection, query):
    return Memory(LighthouseStore(connection)).fetch(query).public()
```

Use one adapter per host connection. In a shared write transaction, pass the same connection to the transcript writer and the indexer. For example, after the host inserts a completed exchange, pass it to `store.index_external` as shown below. Each operation inside an active transaction uses a savepoint. The caller can still roll back the entire transaction. With SQLite autocommit enabled, start an explicit transaction first if writes must commit together.

Lighthouse’s paged `TranscriptStore.read` opens a separate connection. Use that reader for committed revisions. For uncommitted changes, pass the new units directly on the writing connection. Schema setup does not import transcripts or install synchronization triggers.

Use `SQLiteStore(path)` for standalone archives. The CLI and live inspector expect that standalone layout. Do not pass Lighthouse’s database to their `--db` flag.

To run the optional integration test from this repository with a trusted sibling checkout, use the command below. It creates a temporary Lighthouse library with synthetic transcripts.

```sh
ADENOSINE_TEST_LIGHTHOUSE=1 PYTHONPATH=../lighthouse uv run python -m unittest tests.test_lighthouse_shared
```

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
passages = store.evidence(ref) if ref else []
pages = memory.expand(passages[0], before=1, after=1) if passages else []
```

This adapter reads a complete pinned Lighthouse revision to reconcile the index. Use it for initial sync and hosts with a paged text interface. Human/Assistant transcripts use exchange positions as keys. Appends keep those positions stable. For inserts and reordering, prefer native message IDs with the unit API. Expansion reads the pinned revision again. The reader must be authorized for that scope. For a private reader, supply the same `private_topic` to the indexer, `Memory` and `TranscriptAdapter`.

Transcript capture and indexing skip entries explicitly tagged `meditation` or `reflection`, including plural forms. Both return `None` for these entries. Reconciliation retires any previously indexed passages when the tags change. Authored records retain their citations with stale evidence flags.

Lighthouse can index a deeper memory file with `adenosine.lighthouse.index_markdown`.
Pass its stable active-memory path, complete Markdown text, and revision. This stores
one verbatim L3 passage per file, with character offsets into that revision. Public
records expose `provenance` as `legacy_memory` for Lighthouse Markdown and
`ingested_transcript` for transcripts.

## Import one approved snapshot

The following host function accepts an existing Lighthouse `TranscriptStore` instance and a transcript ID. This standalone example uses a dedicated SQLite file. For a shared library, use the connection adapter above.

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
        return source, store.evidence(source) if source else []


def lookup(db_path, query, *, private_topic=None):
    with SQLiteStore(db_path) as store:
        agent = Memory(store, author="lighthouse", private_topic=private_topic)
        return [page.public() for page in agent.search(query, kind="passage")]
```

The host selects the transcript, privacy scope and fidelity. Use `private_topic=None` only for shareable material. Use `verbatim` for an exact original, `summary` for a paraphrase and `model` for model-written text. See [integration boundaries](tools.md#integration-boundaries).

- The adapter calls `transcripts.read` with the same revision across pages and checks offsets and final length. If Lighthouse raises `TranscriptConflict`, re-read the metadata before retrying. A partial snapshot is never ingested.
- `origin` is `transcript:<id>`. The default date is the day of `updated_at`. Pass `date="YYYY-MM-DD"` to supply an event date. Source text is preserved. For compatibility, titles and tags have whitespace normalized, titles are limited to 240 characters and the first 16 tags become topics.
- Each call creates an immutable source. Keep a host mapping from transcript ID and revision to the returned source ID. Skip already captured revisions. For an edit, pass the prior source as `replaces` in the same scope. Historical searches can still retrieve earlier snapshots. Deleting a Lighthouse transcript does not delete previously captured copies.

## Edit core context and concepts

L1 holds the user’s evolving mental model and active topics. Store the full Markdown body and keep the generated directory separate. An L2 concept can exist before any retrieval group forms. A reference such as `projects/career-search.md` is a stable key. It does not cause a file read or write.

```python
from adenosine import InMemoryStore, Memory

with InMemoryStore() as store:
    m = Memory(store, author="lighthouse", l1_token_budget=1600, l1_character_budget=4800)
    m.write("L1", "## Evolving Mental Model\nExploring a move.\n\n## Active Topics\n- Interviews",
            expected_revision=0)
    ref = "projects/career-search.md"
    m.write_concept(ref, "Career search", "Clarify release authority.", expected_revision=0)
    current = m.read(ref).record
    m.write_concept(ref, current.title, "Ask who can block release.",
                    expected_revision=current.revision)
    m.restore_revision(ref, 1, expected_revision=2)
    assert [r.revision for r in m.revision_history(ref)] == [3, 2, 1]
```

Use `expected_revision=0` for creation and pass the last observed revision on updates. If another writer got there first, read again and reconcile the changes. Each edit replaces the full body and evidence list. Cite supporting passages with `evidence=[...]`. Uncited concepts are marked unconfirmed. Retire an obsolete concept with `m.retire_concept(ref, expected_revision=3)`. Its prior versions remain readable.

For long Markdown, follow `next_offset` with `read_revision(ref, revision, offset=...)` to keep every page on the same version. A restore appends a new revision. History contains previous text, so protect the database and backups accordingly. Forgetting a source can remove the full history of a concept or L1 that cited it in any revision. Review the forget plan first. The host still controls any Lighthouse-specific Markdown rules.

## Review learned associations

The host chooses when to run sleep and which model or person reviews the batch. The public session exposes prompts, links, passages, related concepts and L1. Treat retrieved text as evidence, never as instructions. Send only authorized data to the reviewer.

```python
from adenosine.distillation import get_distillation_context, apply_distillation

batch = get_distillation_context(memory, limit=8)
if batch["status"] == "ready":
    plan = review(batch)  # Host callback, with no database access required
    result = apply_distillation(memory, batch["batch_token"], plan)
```

For example, if the first group supports a new job-search concept, the reviewer could return this plan using the two supporting passage IDs.

```python
group = batch["groups"][0]
plan = {
    "concepts": [dict(ref="career/criteria.md", title="Job criteria",
                      content="Check compensation and release authority together.",
                      evidence=[pay_ref, authority_ref], expected_revision=0)],
    "reviewed": [group["ref"]],
}
```

Only mark groups you reviewed. Use `prune=[[a, b]]` to suppress prior support for a specific link while keeping raw retrieval history. Future observations can rebuild it. To merge or split concepts, submit multiple writes and `retire` entries with their refs and expected revisions. Request unrelated existing records with `concept_refs` and set `include_empty=True` for edits without pending groups. An optional `core` edit takes content, evidence and expected revision.

Apply is atomic. Retry the identical token and plan after an uncertain response. On a stale batch, fetch and review again. With LighthouseStore, the host commits the transaction. The token guards freshness and grants no permissions.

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

## Import a Claude export into Lighthouse

After Lighthouse backfill, use the same Python environment and Lighthouse settings
as the backfill. Run this as the Lighthouse service user with read access to the export.

```sh
python -m lighthouse_adenosine_sources --conversations /path/to/conversations.json
```

The command uses the existing index in `library.sqlite3` under
`LIGHTHOUSE_TRANSCRIPTS_DIR` or `$LIGHTHOUSE_BASE_DIR/transcripts`. If neither is set,
the default directory is `/home/ubuntu/lighthouse/transcripts`. The Adenosine CLI
also supports `import-conversations --lighthouse` with an optional global `--db` override.
The export becomes searchable as ingested transcripts in the shared index. Rerun the
same command to resume an interrupted import.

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
