# Live memory inspector

Run the inspector from the repository root. It uses the local Adenosine library and a loopback HTTP server. No Lighthouse account, remote API or LLM is needed.

```powershell
.venv\Scripts\python.exe visualization\live.py
```

Open [the inspector](http://127.0.0.1:8765). A fresh demo imports [two synthetic chats](sample-conversations.json) through [the conversation importer](../src/adenosine/conversations.py). Each chat contains one L3 question–response exchange. L2 and L1 start empty.

## Test the learning loop

**Fetch L2 + L3 context** is the default lookup. It returns current grounded facts and passages in delivery order, with a reason for each hit and the token budget used. Use **Options** to change the budget, limit, associations, intent matching or original prompt. Choose a record type to run a search with **As of** and **History** filters.

**Automatic learning** starts enabled for in-memory archives. With `--db`, enable it explicitly to save prompts, queries, candidate and delivered references, and linked expansions in the database. Each tab starts its own conversation. The archive and learned groups are shared.

1. With the sample chats and **Fetch L2 + L3 context** selected, fetch `boarding`. One exchange appears.
2. Fetch `bikes` in the same conversation. Check L2 and **Graph** for the new link.
3. Use **New conversation** when changing topics. This starts a fresh learning window and preserves existing groups.

Automatic links use the first three direct L3 candidates from each logged fetch across the previous three turns. Rank and distance both reduce support. A link needs [0.4 accumulated support](../docs/architecture.md#conversation-turns) to join a group. Expand **weak automatic links** under L2 to inspect pairs below the threshold. These pairs stay off the graph unless they also have explicit feedback. Try **Options → Limit** set to 1 to isolate a pair of exchanges in a large archive.

**Record use** is optional. Mark **Helpful** on results that actually helped, then record the request. Explicit feedback can link two results from the same search when you mark them together on repeated requests. The **Uses** panel tracks that separate signal.

## Use a conversation export

For a fresh in-memory archive of your own, stop the original server with Ctrl+C and run the following command.

```powershell
uv run python visualization/live.py --conversations local/exports/conversations.json
```

You can also open **Import** in the running inspector, choose **Start with an empty archive** to remove the sample chats, then select a JSON file. Otherwise imports add to the current archive. The browser sends the file to the loopback server. The server streams it through the same importer as `adenosine import-conversations`. It never takes a file path from the browser. Check **Import** for the counts of imported, duplicate, changed, branched, empty and invalid chats.

The importer commits each complete chat separately. After a malformed file or interruption, fix the export and retry. Existing IDs, including changed ones, are skipped. The original upload is excluded from operation history. Visible chat text, queries, results and SQL samples are accessible to local users of this unauthenticated server. Use test data on a trusted machine. All tabs share the archive. The inspector works in the public scope.

## What corresponds to Lighthouse

The inspector uses a Claude export as a stand-in for host capture. [Lighthouse's real adapter](../src/adenosine/lighthouse.py) reads a pinned transcript revision. Both capture paths use `SQLiteStore.ingest` to create immutable L4 sources and indexed L3 passages. The inspector calls the same `Memory.fetch`, `search`, `read` and `write` methods a host would use. You supply relevance judgments, facts and focus. See [integration details](../docs/library.md) and [association rules](../docs/architecture.md#learned-l2-groups).

Open an exchange with neighbors and choose **View surrounding exchanges** to see up to two earlier and two later exchanges in the same conversation. When opened from a logged fetch result, this action records the expansion against that fetch. Use **Evidence** for paged source previews, offsets and adjacent passages. **Graph** shows the current passages and weighted links. **Uses** shows the feedback behind those links. Choose a history entry to inspect its changes, ranking, calls and JSON. Bulk imports keep a summary in place of per-passage SQL traces. The server keeps the latest 60 operations in memory and publishes updates to connected tabs.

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

Pick one data option. In-memory changes last until reset or shutdown. The simulated clock controls current context, feedback aging and default write dates. Choose a record type and use **Options → As of** to filter searches by date.
