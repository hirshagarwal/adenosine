# Adenosine developer map

[Core](#srcadenosine) · [Benchmarks](#benchmarks) · [Tests](#tests) · [Live inspector](#visualization)

Use Find for a function name. Each definition links to its source line in this working tree. This is a snapshot of named functions and methods, including nested Python functions and named JavaScript helpers. Anonymous callbacks stay with their enclosing file.

```mermaid
flowchart TD
    A["CLI or MCP · cli.py"] --> M["Memory · memory.py"]
    P["Python client"] --> M
    F["CLI file import"] --> I["SQLiteStore.ingest"]
    L["Lighthouse · ingest_transcript"] --> I
    I --> R["records.py · passages"]
    R --> S["SQLiteStore · stores.py"]
    S -->|L3 passages and helpful uses| G["associations.py · weighted links"]
    G -->|L2 clusters| M
    S -.->|pending L3| C["consolidation.py · optional LLM"]
    C -.->|dated facts| M
    M -->|get, states, put, remember, candidates| S
    S <--> D[("SQLite · memory + usage + consolidated")]
    S <--> X["Derived catalog, links, FTS5 and vectors"]
    S <--> E["Optional MiniLM · semantics.py"]
```

## Follow one conversation

1. **Import** — A trusted host calls `store.ingest`. The full transcript becomes an immutable L4 source. `passages` creates L3 evidence with exact offsets and neighbor IDs. An edit creates another source linked by `replaces`.
2. **Build L2** — Mark passages that helped together on completed requests. Repeated co-use builds groups in `read("L2")`. For an additional dated statement, cite a passage in `Memory.write("state", ...)` or run optional extraction. A newer date supersedes an older value of the same fact. Same-day alternatives can conflict.
3. **Resume** — `Memory.write("L1", ...)` replaces the shared focus. `Memory.read()` assembles the focus and topic directory within a budget. Follow a topic to its facts and open evidence IDs to inspect the original words. These levels are record types and views in one archive.
4. **Search** — A visible exact ID can return immediately. Otherwise `candidates` filters by scope, date, kind and version, merging up to 100 FTS5 hits with up to 40 optional vector hits. `Memory.search` scores excerpts by term coverage, lexical rank, similarity, phrase match, kind and quotation eligibility. Ties favor newer dates, then ascending IDs.
5. **Learn** — A client explicitly writes a `use` event with looked-up and helpful references. Repeated helpful pairings feed `links:` views. An unrestricted search can append one explained suggestion after direct results.

## Where to make a change

| Symptom or goal | First place to inspect | Verify with |
|---|---|---|
| Groups appear too easily or fade too quickly | `AssociationPolicy` and `Associations.clusters` | test_associations and [the example](../examples/associations.py) |
| A relevant passage never enters the pool | `records.cuts`, `SQLiteStore._index` and `candidates` | test_layers and benchmark retrieval |
| The right passage ranks too low | `_excerpt` and the score in `Memory.search` | Compare the same cases in keyword and hybrid modes |
| Context is too long or stale | `_context`, `_flags`, `states` and `is_current` | test_memory and test_layers |
| Change what an agent can do | `Memory.write` and the wrappers in `make_server`. The host sets scope and approval. | test_memory and test_stdio |
| See what a query calls, how it ranks and what feedback changes | `visualization/live.py` (tracing, diff) and `live/app.js` (views) | test_live_inspector, then run the inspector |

Run `uv run python -m unittest -v` from the repository root. For a retrieval baseline use `uv run python -m benchmarks --mode keyword`. Use `--mode both` with local model weights.

## Supporting files

- **Packaging** — `pyproject.toml` defines the package, extras and CLI entry point. `uv.lock` locks dependencies. `requirements.txt` supplies pip pins. The two `scripts/setup_model` scripts download model files for PowerShell and Unix shells.
- **Evaluation** — `benchmarks/fixtures/examples.jsonl` contains labeled examples. To watch retrieval live, run `visualization/live.py` with the seeded data or `--corpus` and a JSONL file in the same format.
- **Presentation** — `visualization/live/` holds the inspector page, script and styles. `logo/Adenosine logo.html` is a separate brand asset. The visualization ignore file keeps old replay output local.
- **Reference** — The root README introduces the project. [Architecture](architecture.md) describes invariants, [library](library.md) covers embedding, [tools](tools.md) covers permissions, [setup](setup.md) covers installation and [evaluation](evaluation.md) explains metrics. The visualization and local READMEs cover the live inspector and private workspace. Git attributes and ignore rules control repository handling. Local archives, personal corpora, dependencies and generated builds are outside this index.

## src/adenosine

### [__init__.py](../src/adenosine/__init__.py)

Exports Memory, stores, MiniLM, Page, Record, AssociationPolicy, Cluster and estimate_tokens.

### [__main__.py](../src/adenosine/__main__.py)

Runs cli.main for python -m.

### [associations.py](../src/adenosine/associations.py)

Derives public L2 groups from L3 evidence and helpful use records. Run [the example](../examples/associations.py) to watch promotion and decay.

| Definition | What it does |
|---|---|
| [`AssociationPolicy.__post_init__`](../src/adenosine/associations.py#L17) | Validate support and half-life settings |
| [`AssociationPolicy.weight`](../src/adenosine/associations.py#L23) | Decay each supporting event by age |
| [`Cluster.members`](../src/adenosine/associations.py#L37) | List the L3 references |
| [`Cluster.ref`](../src/adenosine/associations.py#L41) | Derive a repeatable ID from the membership |
| [`Cluster.topics`](../src/adenosine/associations.py#L47) | Collect passage topics |
| [`Cluster.title`](../src/adenosine/associations.py#L51) | Label a group with existing topics or source titles |
| [`Cluster.summary`](../src/adenosine/associations.py#L55) | Format one directory entry |
| [`Cluster.record`](../src/adenosine/associations.py#L59) | Assemble a readable group with evidence and use IDs |
| [`Associations.__init__`](../src/adenosine/associations.py#L69) | Load dated feedback and calculate weights |
| [`Associations._pairs`](../src/adenosine/associations.py#L77) | Keep directly reinforced pairs reaching the support threshold |
| [`Associations.related`](../src/adenosine/associations.py#L91) | Rank direct neighbors and include supporting request IDs |
| [`Associations.clusters`](../src/adenosine/associations.py#L100) | Find connected public passage groups and rank them by distinct weighted uses |

### [cli.py](../src/adenosine/cli.py)

Command dispatcher and MCP tool definitions. The three nested tools share an agent.

| Definition | What it does |
|---|---|
| [`make_server`](../src/adenosine/cli.py#L10) | Build the MCP server around one host-configured Memory instance |
| [`make_server.read`](../src/adenosine/cli.py#L25) | Forward a page request and return the public fields |
| [`make_server.write`](../src/adenosine/cli.py#L31) | Forward an edit under the session’s permissions |
| [`make_server.search`](../src/adenosine/cli.py#L45) | Convert ranked pages into tool results |
| [`parser`](../src/adenosine/cli.py#L58) | Define command options and defaults |
| [`demo`](../src/adenosine/cli.py#L105) | Import a conversation and demonstrate recall across two agents |
| [`run`](../src/adenosine/cli.py#L122) | Dispatch agent operations and trusted archive commands |
| [`main`](../src/adenosine/cli.py#L163) | Parse arguments and handle command errors |
| [`_execute`](../src/adenosine/cli.py#L171) | Choose the encoder and store and run the command |

### [consolidation.py](../src/adenosine/consolidation.py)

Run [the example](../examples/consolidate.py) to try one LLM reply in an in-memory archive.

| Definition | What it does |
|---|---|
| [`get_pending_passages`](../src/adenosine/consolidation.py#L16) | Select unprocessed passages from current sources in one scope |
| [`_validate`](../src/adenosine/consolidation.py#L31) | Check the number, keys and text of the proposed facts |
| [`extract_facts`](../src/adenosine/consolidation.py#L42) | Send the prompt and passage to the supplied function and parse its reply |
| [`reconcile_facts`](../src/adenosine/consolidation.py#L49) | Skip same-day repeats that already have current evidence |
| [`commit_facts`](../src/adenosine/consolidation.py#L64) | Save the linked facts and mark the passage complete in one transaction |
| [`consolidate`](../src/adenosine/consolidation.py#L81) | Run a batch and return new state IDs |

### [lighthouse.py](../src/adenosine/lighthouse.py)

One-way adapter from a paginated TranscriptStore.

| Definition | What it does |
|---|---|
| [`ingest_transcript`](../src/adenosine/lighthouse.py#L5) | Check lineage, revision, offsets and total length before joining all pages and calling ingest |

### [memory.py](../src/adenosine/memory.py)

Agent behavior and final ranking. Memory owns the rules for a session.

| Definition | What it does |
|---|---|
| [`estimate_tokens`](../src/adenosine/memory.py#L12) | Estimate token cost from UTF-8 byte length |
| [`_terms`](../src/adenosine/memory.py#L16) | Extract normalized terms for overlap scoring |
| [`_excerpt`](../src/adenosine/memory.py#L20) | Choose a bounded window around matching terms |
| [`Memory.__init__`](../src/adenosine/memory.py#L33) | Bind the store, identity, scope, note approval, clock and budget settings |
| [`Memory._get`](../src/adenosine/memory.py#L44) | Resolve a reference under the session’s visibility rules |
| [`Memory._flags`](../src/adenosine/memory.py#L50) | Annotate outdated records, disputed evidence and conflicting facts |
| [`Memory._associations`](../src/adenosine/memory.py#L77) | Build an association snapshot for the chosen date |
| [`Memory.clusters`](../src/adenosine/memory.py#L80) | Inspect ranked L2 groups in Python |
| [`Memory._layer_two`](../src/adenosine/memory.py#L84) | Assemble the L2 directory of groups and topic entries |
| [`Memory._line`](../src/adenosine/memory.py#L95) | Format a state entry and its references for display |
| [`Memory._context`](../src/adenosine/memory.py#L104) | Fit shared focus, groups and topics into one budget |
| [`Memory._topic_lines`](../src/adenosine/memory.py#L128) | Select public topic lines and recent feedback hints |
| [`Memory._topic_view`](../src/adenosine/memory.py#L149) | Select dated states for a topic and group long lists by item |
| [`Memory.read`](../src/adenosine/memory.py#L168) | Open L1, L2, a cluster, topic, use, links or exact ID and return a page |
| [`Memory._cluster_search`](../src/adenosine/memory.py#L299) | Match queries against cluster members and their metadata |
| [`Memory._record_use`](../src/adenosine/memory.py#L204) | Validate explicit feedback and persist the request with its references |
| [`Memory.write`](../src/adenosine/memory.py#L221) | Route use, focus, state or approved note writes and enforce evidence rules |
| [`Memory._suggest`](../src/adenosine/memory.py#L276) | Compare request terms with prior questions and choose one eligible helpful record |
| [`Memory.search`](../src/adenosine/memory.py#L316) | Resolve an exact ID or rerank candidates, flag hits and optionally append a suggestion |

### [records.py](../src/adenosine/records.py)

Record carries text and provenance. Page wraps part of a record for a bounded response.

| Definition | What it does |
|---|---|
| [`today`](../src/adenosine/records.py#L9) | Get the current UTC calendar date |
| [`day`](../src/adenosine/records.py#L13) | Validate an ISO day |
| [`identifier`](../src/adenosine/records.py#L19) | Prefix a fresh UUID to make a reference |
| [`label`](../src/adenosine/records.py#L23) | Check text length and strip outer whitespace |
| [`strings`](../src/adenosine/records.py#L29) | Validate a bounded list of labels and remove duplicates in order |
| [`state_identity`](../src/adenosine/records.py#L35) | Build the shared comparison key used by state records and consolidation |
| [`Record.__post_init__`](../src/adenosine/records.py#L66) | Enforce record constraints including shared L1 and valid text |
| [`Record.quotable`](../src/adenosine/records.py#L80) | Allow quotations only for verbatim sources and passages |
| [`Record.identity`](../src/adenosine/records.py#L84) | Build the state comparison key from scope, topic, item and fact |
| [`Record.dump`](../src/adenosine/records.py#L88) | Serialize the record as JSON |
| [`Page.public`](../src/adenosine/records.py#L101) | Drop empty optional record fields and include quotation eligibility |
| [`page`](../src/adenosine/records.py#L109) | Slice content by character offset and calculate continuation metadata |
| [`cuts`](../src/adenosine/records.py#L117) | Find passage boundaries while retaining speaker and original positions |
| [`passages`](../src/adenosine/records.py#L143) | Create evidence records with source, offsets and neighbor references |

### [semantics.py](../src/adenosine/semantics.py)

Optional local MiniLM encoder for semantic matching.

| Definition | What it does |
|---|---|
| [`MiniLM.__init__`](../src/adenosine/semantics.py#L7) | Load the tokenizer and ONNX model and fingerprint the pair |
| [`MiniLM.encode`](../src/adenosine/semantics.py#L23) | Pool token outputs and normalize each vector into float32 bytes |
| [`MiniLM.similarities`](../src/adenosine/semantics.py#L34) | Score stored vectors against the encoded query |

### [stores.py](../src/adenosine/stores.py)

SQLiteStore owns persistence, candidate retrieval and maintenance. InMemoryStore inherits the same behavior.

| Definition | What it does |
|---|---|
| [`decode`](../src/adenosine/stores.py#L32) | Reconstruct a Record from stored JSON |
| [`metadata`](../src/adenosine/stores.py#L36) | Collect searchable metadata for indexing and ranking |
| [`SQLiteStore.__init__`](../src/adenosine/stores.py#L48) | Open SQLite, prepare the schema and initialize derived indexes |
| [`SQLiteStore.__enter__`](../src/adenosine/stores.py#L61) | Return this store for a with block |
| [`SQLiteStore.__exit__`](../src/adenosine/stores.py#L64) | Release the connection when the block ends |
| [`SQLiteStore.close`](../src/adenosine/stores.py#L67) | Close the SQLite connection |
| [`SQLiteStore.get`](../src/adenosine/stores.py#L70) | Resolve a single record by ID |
| [`SQLiteStore.records`](../src/adenosine/stores.py#L74) | Iterate over decoded archive records |
| [`SQLiteStore._index`](../src/adenosine/stores.py#L78) | Populate derived lookup, link and keyword data for a record |
| [`SQLiteStore._embed`](../src/adenosine/stores.py#L91) | Encode pending rows when an encoder is available |
| [`SQLiteStore.rebuild`](../src/adenosine/stores.py#L112) | Run index reconstruction inside a transaction |
| [`SQLiteStore._reindex`](../src/adenosine/stores.py#L117) | Refresh all derived data or just the vector index |
| [`SQLiteStore._save`](../src/adenosine/stores.py#L127) | Persist a record and maintain its index entries |
| [`SQLiteStore.put`](../src/adenosine/stores.py#L140) | Save an agent record and update its embedding as applicable |
| [`SQLiteStore.ingest`](../src/adenosine/stores.py#L147) | Store a source version and its passages together and index them |
| [`SQLiteStore.evidence`](../src/adenosine/stores.py#L171) | List passage references in source order |
| [`SQLiteStore.remember`](../src/adenosine/stores.py#L175) | Save an explicit feedback event under a use ID |
| [`SQLiteStore.uses`](../src/adenosine/stores.py#L182) | Yield saved events, optionally for one ID |
| [`SQLiteStore.is_current`](../src/adenosine/stores.py#L193) | Check for a replacement or a later fact at the requested cutoff |
| [`SQLiteStore.states_on`](../src/adenosine/stores.py#L201) | Find all reports about one fact on a given day |
| [`SQLiteStore.conflict`](../src/adenosine/stores.py#L208) | Detect competing values for the same fact and date |
| [`SQLiteStore.states`](../src/adenosine/stores.py#L212) | Select visible state records by topic, time and history settings |
| [`SQLiteStore.candidates`](../src/adenosine/stores.py#L227) | Merge scoped FTS5 results and optional vector neighbors by reference |
| [`SQLiteStore.audit`](../src/adenosine/stores.py#L259) | Check SQLite integrity, source metadata and broken evidence links |
| [`SQLiteStore.backup`](../src/adenosine/stores.py#L277) | Copy the database to a backup destination |
| [`SQLiteStore.forget`](../src/adenosine/stores.py#L286) | Preview affected lineage and dependencies, then delete and rebuild only on confirmation |
| [`InMemoryStore.__init__`](../src/adenosine/stores.py#L323) | Use the same schema with SQLite’s in-memory database |
| [`InMemoryStore.__del__`](../src/adenosine/stores.py#L326) | Close an initialized temporary store on cleanup |

## benchmarks

### [__init__.py](../benchmarks/__init__.py)

Marks the directory as a Python package.

### [__main__.py](../benchmarks/__main__.py)

Runs evaluate.main for python -m.

### [corpus.py](../benchmarks/corpus.py)

Benchmark inputs and repeatable synthetic data.

| Definition | What it does |
|---|---|
| [`generate`](../benchmarks/corpus.py#L49) | Yield reproducible labeled conversations from a seed |
| [`generated_corpus`](../benchmarks/corpus.py#L99) | Cache a generated corpus under a content-based name |
| [`load`](../benchmarks/corpus.py#L117) | Read JSONL examples for evaluation |

### [evaluate.py](../benchmarks/evaluate.py)

Benchmark configuration, execution and report orchestration.

| Definition | What it does |
|---|---|
| [`evaluate`](../benchmarks/evaluate.py#L34) | Run the original twelve-question smoke comparison |
| [`select_modes`](../benchmarks/evaluate.py#L70) | Choose keyword or hybrid runs and resolve model availability |
| [`run`](../benchmarks/evaluate.py#L82) | Run measurements, collect metrics and write reports |
| [`main`](../benchmarks/evaluate.py#L122) | Parse benchmark options and dispatch a run |

### [report.py](../benchmarks/report.py)

Measurement summaries and regression reporting.

| Definition | What it does |
|---|---|
| [`summarize`](../benchmarks/report.py#L6) | Aggregate per-query retrieval and timing metrics |
| [`compare`](../benchmarks/report.py#L16) | Compute changes against a baseline |
| [`failures`](../benchmarks/report.py#L36) | Identify failed evaluation checks |
| [`markdown`](../benchmarks/report.py#L49) | Format evaluation results for a human reader |

### [retrieval.py](../benchmarks/retrieval.py)

Case describes one labeled query. This module exercises the public search API.

| Definition | What it does |
|---|---|
| [`_targets`](../benchmarks/retrieval.py#L22) | Resolve expected answers to passage labels |
| [`_index`](../benchmarks/retrieval.py#L32) | Ingest examples and prepare cases with expected references |
| [`_search`](../benchmarks/retrieval.py#L63) | Call Memory.search and evaluate hits and scope for one case |
| [`measure`](../benchmarks/retrieval.py#L92) | Time searches over a shared index across requested modes |

## tests

### [__init__.py](../tests/__init__.py)

Marks the directory as a Python package.

### [test_associations.py](../tests/test_associations.py)

Exercises promotion, reinforcement, decay, merging and splitting, visibility, historical views, forgetting and L1 budget limits.

### [test_benchmarks.py](../tests/test_benchmarks.py)

Generated cases, labels, metrics and evaluation gates.

| Definition | What it does |
|---|---|
| [`BenchmarkTests.setUp`](../tests/test_benchmarks.py#L16) | Prepare an isolated test fixture |
| [`BenchmarkTests.test_seed_and_repeatability`](../tests/test_benchmarks.py#L22) | Check seed and repeatability |
| [`BenchmarkTests.test_invalid_labels_fail_loudly`](../tests/test_benchmarks.py#L43) | Check invalid labels fail loudly |
| [`BenchmarkTests.test_generated_decisions_are_unambiguous_even_with_distractors`](../tests/test_benchmarks.py#L57) | Check generated decisions are unambiguous even with distractors |
| [`BenchmarkTests.test_metrics_and_change_detection`](../tests/test_benchmarks.py#L70) | Check metrics and change detection |
| [`BenchmarkTests.test_reports_gates_and_comparison`](../tests/test_benchmarks.py#L89) | Check reports gates and comparison |
| [`BenchmarkTests.test_optional_model`](../tests/test_benchmarks.py#L116) | Check optional model |

### [test_consolidation.py](../tests/test_consolidation.py)

Exercises L3 through L1 with simulated model replies, including retry, rollback, revisions, privacy, duplicate handling and persistent progress.

### [test_layers.py](../tests/test_layers.py)

Versioning, evidence integrity, privacy, co-use, recovery and indexing.

| Definition | What it does |
|---|---|
| [`LayerTests.setUp`](../tests/test_layers.py#L13) | Prepare an isolated test fixture |
| [`LayerTests.capture`](../tests/test_layers.py#L19) | Import a test source |
| [`LayerTests.state`](../tests/test_layers.py#L26) | Write a test fact linked to evidence |
| [`LayerTests.test_offsets_speaker_neighbors_and_metadata`](../tests/test_layers.py#L30) | Check offsets speaker neighbors and metadata |
| [`LayerTests.test_immutable_versions_and_historical_search`](../tests/test_layers.py#L50) | Check immutable versions and historical search |
| [`LayerTests.test_summaries_and_model_text_never_confirm_or_quote`](../tests/test_layers.py#L63) | Check summaries and model text never confirm or quote |
| [`LayerTests.test_same_fact_only_and_conflicting_reports`](../tests/test_layers.py#L76) | Check same fact only and conflicting reports |
| [`LayerTests.test_stale_propagation_and_disagreement`](../tests/test_layers.py#L94) | Check stale propagation and disagreement |
| [`LayerTests.test_portable_focus_fades_under_budget`](../tests/test_layers.py#L105) | Check portable focus fades under budget |
| [`LayerTests.test_privacy_survives_indexing_and_derived_views`](../tests/test_layers.py#L119) | Check privacy survives indexing and derived views |
| [`LayerTests.test_association_only_from_helpful_followups`](../tests/test_layers.py#L141) | Check association only from helpful followups |
| [`LayerTests.test_backup_restore_and_disposable_index`](../tests/test_layers.py#L169) | Check backup restore and disposable index |
| [`LayerTests.test_erasure_preview_and_lineage`](../tests/test_layers.py#L188) | Check erasure preview and lineage |
| [`LayerTests.test_rebuild_keeps_current_view_and_passage_order`](../tests/test_layers.py#L205) | Check rebuild keeps current view and passage order |
| [`LayerTests.test_forget_preserves_unrelated_context_and_feedback`](../tests/test_layers.py#L214) | Check forget preserves unrelated context and feedback |
| [`LayerTests.test_archive_survives_missing_word_index`](../tests/test_layers.py#L227) | Check archive survives missing word index |
| [`LayerTests.test_failure_rolls_back_capture`](../tests/test_layers.py#L241) | Check failure rolls back capture |
| [`LayerTests.test_failure_rolls_back_capture.Broken.encode`](../tests/test_layers.py#L245) | Simulate encoder behavior |
| [`LayerTests.test_real_semantics_model_swap_and_rebuild`](../tests/test_layers.py#L256) | Check real semantics model swap and rebuild |
| [`LayerTests.test_real_semantics_model_swap_and_rebuild.OtherEncoder.encode`](../tests/test_layers.py#L270) | Simulate encoder behavior |

### [test_library.py](../tests/test_library.py)

Package entry points, optional dependencies and Lighthouse import.

| Definition | What it does |
|---|---|
| [`LibraryTests.test_import_isolated_from_checkout_module_names_and_optional_packages`](../tests/test_library.py#L20) | Check import isolated from checkout module names and optional packages |
| [`LibraryTests.test_module_and_script_share_library_archive`](../tests/test_library.py#L39) | Check module and script share library archive |
| [`TranscriptReader.__init__`](../tests/test_library.py#L59) | Initialize a transcript fixture |
| [`TranscriptReader.read`](../tests/test_library.py#L62) | Return a simulated transcript page |
| [`CaptureTests.setUp`](../tests/test_library.py#L72) | Prepare an isolated test fixture |
| [`CaptureTests.capture`](../tests/test_library.py#L77) | Import a test source |
| [`CaptureTests.test_capture_and_revision`](../tests/test_library.py#L81) | Check capture and revision |
| [`CaptureTests.test_bad_pages_fail_before_ingestion`](../tests/test_library.py#L98) | Check bad pages fail before ingestion |
| [`CaptureTests.test_bad_pages_fail_before_ingestion.changed`](../tests/test_library.py#L102) | Simulate a revision change |

### [test_memory.py](../tests/test_memory.py)

Public operations, authorization, paging and persistence.

| Definition | What it does |
|---|---|
| [`MemoryTests.setUp`](../tests/test_memory.py#L9) | Prepare an isolated test fixture |
| [`MemoryTests.seed`](../tests/test_memory.py#L13) | Populate the test archive |
| [`MemoryTests.test_context`](../tests/test_memory.py#L19) | Check context |
| [`MemoryTests.test_budget`](../tests/test_memory.py#L30) | Check budget |
| [`MemoryTests.test_privacy`](../tests/test_memory.py#L37) | Check privacy |
| [`MemoryTests.test_authorization`](../tests/test_memory.py#L51) | Check authorization |
| [`MemoryTests.test_evidence`](../tests/test_memory.py#L62) | Check evidence |
| [`MemoryTests.test_paging`](../tests/test_memory.py#L71) | Check paging |
| [`SQLiteTests.setUp`](../tests/test_memory.py#L83) | Prepare an isolated test fixture |
| [`SQLiteTests.test_reopen`](../tests/test_memory.py#L91) | Check reopen |

### [test_stdio.py](../tests/test_stdio.py)

End-to-end MCP calls over standard input and output.

| Definition | What it does |
|---|---|
| [`StdioTests.test_three_tools_and_two_clients`](../tests/test_stdio.py#L15) | Check three tools and two clients |
| [`StdioTests.test_three_tools_and_two_clients.run`](../tests/test_stdio.py#L19) | Exercise a client session |
| [`StdioTests.test_three_tools_and_two_clients.run.call`](../tests/test_stdio.py#L29) | Dispatch a tool request |

## visualization

### [live.py](../visualization/live.py)

Local HTTP server that runs real operations on a test archive, traces them and diffs the archive before and after. One worker thread owns the SQLite connection.

| Definition | What it does |
|---|---|
| [`short`](../visualization/live.py#L41) | Summarize an argument or result for the trace |
| [`refs_in`](../visualization/live.py#L74) | Collect record references from arguments and results |
| [`Tracer`](../visualization/live.py#L95) | Record nested calls, timing, SQL and touched references |
| [`Tracer.capture`](../visualization/live.py#L105) | Open the root span for one operation |
| [`Tracer.on_sql`](../visualization/live.py#L115) | Attach an SQL statement to the current call |
| [`Tracer.wrap`](../visualization/live.py#L119) | Replace an instance method with a traced version |
| [`Tracer.instrument_associations`](../visualization/live.py#L161) | Trace each new association snapshot |
| [`collapse`](../visualization/live.py#L166) | Merge repeated sibling calls and total their SQL |
| [`Lab`](../visualization/live.py#L215) | Own the archive, memory, clock and operation log |
| [`Lab.load_encoder`](../visualization/live.py#L229) | Load MiniLM if weights are available |
| [`Lab.open`](../visualization/live.py#L242) | Create the archive, load data and instrument it |
| [`Lab.instrument`](../visualization/live.py#L258) | Wrap memory, store and encoder methods |
| [`Lab.ingest_row`](../visualization/live.py#L272) | Import one fixture-format row |
| [`Lab.load_corpus`](../visualization/live.py#L285) | Import a JSONL corpus in date order |
| [`Lab.seed`](../visualization/live.py#L293) | Build synthetic sources, facts, focus and feedback |
| [`Lab.snapshot`](../visualization/live.py#L330) | Describe every layer, link weight and cluster |
| [`Lab.run`](../visualization/live.py#L407) | Execute one traced operation and diff the archive |
| [`Lab.ranking`](../visualization/live.py#L432) | Order captured score breakdowns |
| [`Lab.op_search`](../visualization/live.py#L442) | Search memory |
| [`Lab.op_read`](../visualization/live.py#L448) | Read a record or view |
| [`Lab.op_use`](../visualization/live.py#L451) | Record a completed request |
| [`Lab.op_state`](../visualization/live.py#L454) | Write a dated fact |
| [`Lab.op_focus`](../visualization/live.py#L458) | Replace L1 |
| [`Lab.op_ingest`](../visualization/live.py#L461) | Import a source |
| [`Lab.op_clock`](../visualization/live.py#L468) | Move the simulated date |
| [`Lab.op_reset`](../visualization/live.py#L477) | Reload seed, corpus or empty data |
| [`diff`](../visualization/live.py#L489) | Describe changes between two snapshots |
| [`Hub`](../visualization/live.py#L572) | Fan out operations to event-stream clients |
| [`make_handler`](../visualization/live.py#L597) | Serve the page, state, operations and events |
| [`main`](../visualization/live.py#L680) | Parse options and start the local server |

### [live/app.js](../visualization/live/app.js)

Browser client. Posts operations and renders traces, rankings, changes and the archive.

| Definition | What it does |
|---|---|
| [`chip`](../visualization/live/app.js#L30) | Render a clickable record reference |
| [`bar`](../visualization/live/app.js#L36) | Render a weight bar with an optional threshold |
| [`receive`](../visualization/live/app.js#L71) | Apply an operation result and new snapshot |
| [`connect`](../visualization/live/app.js#L81) | Subscribe to live updates |
| [`renderCalls`](../visualization/live/app.js#L126) | Draw the call tree |
| [`renderRanking`](../visualization/live/app.js#L149) | Draw score breakdowns for a search |
| [`renderChanges`](../visualization/live/app.js#L173) | List archive changes |
| [`renderHits`](../visualization/live/app.js#L183) | Show search hits and feedback controls |
| [`renderL2`](../visualization/live/app.js#L226) | Show clusters, link weights and facts |
| [`renderL3`](../visualization/live/app.js#L253) | Show sources and passages |
| [`renderGraph`](../visualization/live/app.js#L280) | Draw the feedback link graph |
| [`highlight`](../visualization/live/app.js#L317) | Mark records returned, changed or touched |
| [`wire`](../visualization/live/app.js#L385) | Bind forms, clock and reference clicks |
