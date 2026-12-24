# Live memory inspector

Run the inspector from the repository root. It uses the local Adenosine library and a loopback HTTP server. No Lighthouse account, remote API or LLM is needed.

```powershell
.venv\Scripts\python.exe visualization\live.py
```

Open [the inspector](http://127.0.0.1:8765). A fresh demo imports [two synthetic chats](sample-conversations.json) through [the conversation importer](../src/adenosine/conversations.py). All four passages are in L3. L2 and L1 start empty.

## Test the learning loop

1. Run the first suggested query. Check **Helpful** on both assistant replies and choose **Record use**. The L2 panel shows one link at 1.00 support, below the default threshold of 1.25.
2. Choose **Try the second question** and repeat with the same two passages. Two fresh uses give the pair 2.00 support. A group appears in L2 and the generated L1 directory. Open its references to check the evidence.
3. Choose **+90d**. Support halves to 1.00, so the group disappears. The original passages remain searchable.
4. Choose **Cite in fact** on a result. Enter a topic, item, attribute and statement to write a dated L2 fact. Claude exports use model fidelity, so their facts are marked unconfirmed. **Link to focus** lets you edit the shared L1 focus and cite evidence. The generated directory stays separate.

Searching never reinforces a result. While a query is active, reading a stable record or checking **Helpful** adds it to the opened set. Only checked IDs earn credit when you record the request. Read individual members of a group to rate them. Running another search starts a new request. The **All records** option allows learned suggestions when date and history filters are off.

## Use a conversation export

For a fresh in-memory archive of your own, stop the original server with Ctrl+C and run the following command.

```powershell
.venv\Scripts\python.exe visualization\live.py --conversations local\conversations.json
```

You can also open **Import** in the running inspector, choose **Start with an empty archive** to remove the sample chats, then select a JSON file. Otherwise imports add to the current archive. The browser sends the file to the loopback server. The server streams it through the same importer as `adenosine import-conversations`. It never takes a file path from the browser. Check **Import** for the counts of imported, duplicate, changed, branched, empty and invalid chats.

The importer commits each complete chat separately. After a malformed file or interruption, fix the export and retry. Existing IDs, including changed ones, are skipped. The original upload is excluded from operation history. Visible chat text, queries, results and SQL samples are accessible to local users of this unauthenticated server. Use test data on a trusted machine. All tabs share the archive. The inspector works in the public scope.

## What corresponds to Lighthouse

The inspector uses a Claude export as a stand-in for host capture. [Lighthouse's real adapter](../src/adenosine/lighthouse.py) reads a pinned transcript revision. Both capture paths use `SQLiteStore.ingest` to create immutable L4 sources and indexed L3 passages. The inspector calls the same `Memory.search`, `read` and `write` methods a host would use. You supply relevance judgments, facts and focus. No automatic fact extraction runs. See [integration details](../docs/library.md) and [association rules](../docs/architecture.md#learned-l2-groups).

Use **Evidence** for paged source previews, offsets and adjacent passages. **Graph** shows the current query and weighted links. **Uses** shows the feedback behind those links. Choose a history entry to inspect its changes, ranking, calls and JSON. Bulk imports keep a summary in place of per-passage SQL traces. The server keeps the latest 60 operations in memory and publishes updates to connected tabs.

## Startup options

| Option | Behavior |
| --- | --- |
| No data option | Two sample chats in memory |
| `--empty` | Blank in-memory archive |
| `--conversations FILE` | Claude JSON array imported into memory |
| `--seed` | Original synthetic fixtures with existing groups, facts and focus |
| `--corpus FILE` | Benchmark JSONL loaded in date order |
| `--db FILE` | Existing Adenosine test archive. **Imports, feedback, facts and focus persist.** Reset is disabled. Use a copy. |
| `--model-dir DIR` | Enable local MiniLM embeddings. Opening an archive indexes missing vectors synchronously. |
| `--lexical` | Keyword search only, the default |
| `--port N` | Listen on 127.0.0.1, default port 8765 |

Pick one data option. In-memory changes last until reset or shutdown. The simulated clock controls feedback aging and default write dates. Use **Options → As of** to filter searches by date.
