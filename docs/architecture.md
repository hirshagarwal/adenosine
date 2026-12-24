# Architecture

Adenosine keeps a small working context in front of a persistent local archive. A client can start at any level and follow references to the original text.

| Level | Contents | How it changes |
| --- | --- | --- |
| L1 · Current context | Versioned user context and a short directory | The agent edits the mental model and active topics. The store builds the directory on each read. |
| L2 · Concepts, associations and facts | Editable concepts, learned groups and dated statements | Agents revise concepts. Cross-turn retrievals and explicit feedback build groups. New statements supersede older values of the same fact. |
| L3 · Evidence | Exact passages, offsets, speakers, and neighbors | The importer splits a source once, preserving its wording. |
| L4 · Sources | Host-owned originals or managed snapshots | The host supplies revisions and source locators. |

## Storage

`Memory` depends on the `MemoryStore` protocol. The SQLite implementations support both dedicated files and [shared host connections](library.md#share-lighthouses-sqlite-database). Shared storage prefixes schema objects with `adenosine_`. Source ownership is independent of where the index lives.

The standalone SQLite tables include `memory` for current records, `revisions` for retained versions of L1 and L2 concepts, `usage` for explicitly submitted requests, `retrievals` for conversation turns and `fetches` for individual logged lookups. They can be read without a particular agent, model or SDK. The catalog, reverse references, FTS5 postings and vector rows are disposable. Store operations use transactions. The in-memory variant uses the identical SQLite schema. Missing source fidelity is treated as unknown.

## Sources and evidence

For [external indexing](library.md#index-an-external-source), the host owns L4. A local source record holds metadata and an empty body. Each L3 passage carries an external reference with provider, source type, source ID, revision, unit key and locator. Offsets in an external unit’s `turns` are relative to that unit. The locator identifies its position in L4. The index retains current external content. Historical source revisions remain the host’s responsibility.

A delta describes new or changed units and explicitly removed keys. A full manifest also specifies order and removes omitted units. Unchanged keys with identical content, attribution and fidelity keep their L3 identifiers as the source advances. The host can supply an expected revision to guard against concurrent changes. Expansion requires an authorized reader for the provider and source type.

For managed imports, a trusted importer registers a UTF-8 snapshot. Capture metadata includes the author's or model's label, event date, media type, origin, fidelity, people and topics. A version points to the ID it replaces. Each source receives a new ID. Avoid re-importing identical files unnecessarily. L3 IDs derive from the original source ID and passage number. The stored offsets preserve CRLF and Unicode code points, and adjacent passages link both ways. Claude imports group each human message with its replies. Each exchange is one L3 passage, one search result and one ID for L2 associations. Its `turns` list identifies speakers and absolute L4 message offsets. Plain chats and transcripts with Human/Assistant labels infer message boundaries. Other documents use headings, speaker labels and blank lines, subdividing long sections at around 1,000 characters.

Keyword search indexes the full exchange. MiniLM pools token representations across 256-token windows into one vector per exchange. Existing archives keep their original segmentation when reopened or reindexed.

Original records and passages cannot be overwritten by an agent. A model-written export is useful context even though it cannot confirm a quote. Historical questions can open exact IDs or use dates. Importing a summary never recreates missing original text.

## Learned L2 groups

The [association module](../src/adenosine/associations.py) builds L2 groups at read time from two independent signals. Both use current public L3 passages and decay over time. No background job, embedding model or LLM is needed.

### Conversation turns

A Python host can opt in by supplying both IDs. Use a stable conversation ID across turns and a unique turn ID within that conversation. Use opaque IDs and only enable capture for prompts appropriate to retain in the public archive.

```python
memory.search("Anima", kind="passage", conversation_id="career-1", turn_id="1",
              prompt="Where did I leave things with Anima?")
memory.search("salary floor", kind="passage", conversation_id="career-1", turn_id="2")
for group in memory.clusters():
    print(group.members, group.retrievals)
```

Private, historical, dated and cluster searches skip capture. Use `store.retrievals()` to replay in capture order. The log stores the prompt (defaulting to the query), time, IDs and direct passage references. The first capture wins on retry. For multiple searches per turn, run ordinary searches and call `memory.record_retrieval(conversation_id, turn_id, prompt, direct)` once with up to 20 combined direct passage IDs in descending relevance order. Keep suggestions out of that list.

Only the first three direct L3 hits per turn earn automatic credit. The log retains the complete ranked list. Compare distinct passages across the previous three recorded turns in the same conversation. Empty turns count. Results from a single turn cannot link each other.

Multiply both rank weights (1, 0.7, 0.4) by a distance factor (1, 0.7, 0.4 for gaps of one, two or three turns). If a pair occurs in both directions, count its strongest match once per turn pair. Support decays from the later turn with a 90-day half-life. A link forms when accumulated support reaches 0.4.

For two adjacent turns, second place on both sides contributes 0.49 and qualifies immediately. Second and third contribute 0.28, which needs more evidence. A topic switch can create spurious links. Inspect them with `memory.read("links:" + passage_id)` before treating them as relevant. Search does not automatically expand these groups.

### Explicit feedback

The latest 1,000 public feedback records through the requested day supply a separate signal.

1. A completed request gives each pair of distinct helpful passage IDs one unit of support. That contribution halves every 90 days.
2. A pair becomes a link when its contributions sum to at least 1.25. Two fresh requests suffice. Replaced passages and private passages cannot connect groups.

### Group formation

Each connected component of links from either signal forms one cluster. If A links to B and B links to C, all three belong together. Only the direct neighbors appear in `links:B`. Co-use indicates relevance. The passages can still contradict each other.

Cluster strength sums the decayed contributions of distinct supporting requests. Each distinct supporting retrieval turn contributes a quarter of a request, subject to decay. Explicit links take precedence when both signals qualify. A request that supports three edges counts once. Stronger groups rank first, then more recently activated groups. L1 alternates groups and topic lines within its existing budget.

For example, two explicit uses on the same day give a pair strength 2. After 90 days without reinforcement, support is 1 and the group disappears. The original passages remain. Losing a link can also split a larger group. `cluster:` IDs depend on membership, so they survive reinforcement and index rebuilds but can change after a merge or split. Cite the `ev:` IDs for durable evidence.

Use `memory.read("L2")` for the directory, `memory.clusters()` for membership, strength, last activation and supporting use IDs, and `memory.read(group.ref)` for passages. Pass `as_of="YYYY-MM-DD"` for a dated snapshot. The host can tune the defaults via `Memory(store, association_policy=AssociationPolicy(min_support=1.5, half_life_days=60))`. This policy also controls pairwise links and the half-life for feedback hints and suggestions.

## Consolidation

The host can optionally call `consolidate(store, complete)` to add explicit statements alongside the groups. The supplied function receives the [instructions](../src/adenosine/consolidation.py) and one passage with its speaker and date. Only public passages are selected by default. Passing `private_topic` selects that exact scope alone. Use a model authorized for that scope.

The model returns up to eight objects with `topic`, `item`, `fact` and `content`. The host validates the fields, attaches the passage ID, date and scope, then calls `Memory.write("state", ...)`. The model decides what the text means. Verify consequential claims against the original. The host skips identical evidence-backed values for the same key and day. Different wording can still produce a conflict. Later dates use normal state supersession.

The `consolidated` table stores completed passage IDs, including those that returned `[]`. Each passage and its writes commit together. A failure stops the batch and leaves that passage pending for retry. Progress survives reopening and reindexing. New source versions get new passage IDs. Forgetting a source also clears its passage markers.

## Current state and bounded context

The state key combines privacy scope, topic, item and fact, with case folded for identity. A newer event date hides older values for that key. Same-date alternatives carry a conflict flag. Use distinct item identifiers for different people who share a name. Topics with more than 12 current lines group by item. Every view is assembled from the dated records at read time.

L1 and authored L2 concepts keep versioned bodies, authors, dates and evidence references. Restoring an earlier version creates another revision. Generated directories and association groups are computed separately. Status and evidence IDs establish dependencies. A superseded link marks the affected line stale. A stale linked focus is replaced in the response by a prompt to check the references. A weekday mismatch is flagged for review. These checks cannot verify arbitrary prose assertions, so a client must consult the cited record for consequential decisions.

By default L1 fits the core and up to ten directory lines into 500 estimated tokens and 4,000 characters. The host can configure both limits. The default estimate rounds UTF-8 byte count up in groups of four. A host may supply its own token counter. The limit covers visible memory text, excluding tool protocol metadata. Reads and search pages for exchanges and concepts hold up to 4,000 characters. Longer exchange hits can also include a short opening for context. Other search excerpts are limited to 320 characters. The client controls cumulative context and should stop fetching when it has sufficient evidence.

## Retrieval and learning

Known IDs resolve directly. Lexical retrieval uses FTS5 over text, names, dates, topics and other metadata. For registered originals, full text is indexed through L3 and L4 is the register. Up to 100 lexical candidates and 40 vector candidates enter a deterministic ranking based on word coverage, BM25 position, phrase matches, similarity and record type. An exact ID or historical query bypasses learned suggestions.

[MiniLM](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) runs on CPU through ONNX Runtime. Masked mean pooling and normalization yield one vector per indexed record. The encoder ID includes a version and fingerprints of the weights and tokenizer. Only the current model's vectors participate. Cosine similarity is scanned in batches over visible records, with an initial 0.45 cutoff. The cost of a vector search grows with the number of visible records. Index rebuilds run synchronously and can be done on a copy. To swap the encoder, provide a compatible `name`, `encode` and `similarities` implementation to the store. Use `rebuild(vectors_only=True)` to refresh that index independently.

The optional suggestion in `search` uses token-set overlap with a 90-day half-life, over the latest 1,000 submitted requests. A score of at least 0.50 permits a single extra result. Repeated joint use with weighted support of at least 1.25 yields up to five connections with example request IDs. This never boosts or replaces direct results. Private queries cannot submit feedback. Only explicit helpful feedback contributes to this suggestion. These are initial settings for local measurement.

### Unified fetch

`Memory.fetch` ranks current passages separately from evidence-backed facts and summaries. Up to three direct L3 matches seed a one-hop lookup of their strongest neighbors. This avoids pulling a whole connected group into context. Prior prompts can also point to evidence. This path compares meaningful words in the query and original prompt with the latest 1,000 public turn prompts. A Jaccard score of at least 0.5 after age decay qualifies the first three direct references from a matching turn. It does not embed prompt history.

When three direct hits would fill the first three positions, the third can go to an additional linked neighbor scoring at least 60% of the best direct hit, provided it does not displace a higher-ranked synthesis. The text budget reserves room for up to three results. A result reached by several paths keeps its strongest score. The response omits duplicate text and can skip passages already covered by a higher-ranked synthesis. Use the returned reference and offsets for the full record. L1 stays separate. Private requests bypass learned paths and logging.

### Fetch history

The [host integration](library.md#fetch-and-log-a-turn) distinguishes each lookup from the user turn that triggered it. The log keeps the prompt, query, candidate references and scores by path, link provenance, returned ordering, offsets, token counts and linked expansions. The archive stores this text locally. Avoid logging private prompts.

Multiple fetches in one turn contribute a single ordered list of direct L3 references to learning. Best rank wins, with ties in fetch order. Automatic links, historical prompt matches and context expansions contribute no additional credit. Retrieval history remains distinct from explicit helpful feedback.

## Integrity and control

- Run `audit` for row counts, fidelity, vector identities, database integrity and passage and dependency checks. The backup command refuses an existing destination and verifies a separately opened copy. Restoring uses that copy under a new path. Archive and backup files need the same protection.
- `rebuild` regenerates derived indexes from records. `rebuild --vectors-only` requires a loaded encoder. A failed encoder during ingestion rolls back the full write. Use lexical mode if the runtime is unavailable.
- `store.forget(ref)` previews removal. This trusted Python method is unavailable to the model. A passage belongs to an immutable original, so the preview includes that whole source family, related passages, dependent rows, affected usage records and linked retrieval and fetch history. Review it and obtain explicit approval before passing `confirm=True`. The local operation removes those records, rebuilds the indexes and compacts the database. Unlinked free-text copies, original files, backups, remote stores and text already in client context need a separate review. Physical media erasure is outside the scope of this operation.
- Host code assigns private labels, supplies real writer identities, authorizes durable notes and verifies requests before external actions. There is no automated sensitive-text classifier. A user-raised topic should be handled in its own short-lived private process. Do not give the agent file-system authority over the archive.
