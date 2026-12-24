# Adenosine visualization

## Live inspector

A working view of the real memory code. Every button runs an actual `Memory` or `SQLiteStore`
call against a test archive, and the page shows what was called, how candidates were weighted,
and what changed.

```powershell
.venv\Scripts\python visualization\live.py
```

Then open <http://127.0.0.1:8765>. Options:

| Flag | Effect |
| --- | --- |
| *(none)* | In-memory archive seeded with synthetic data: the benchmark fixtures, four launch and hiring chats, dated facts (one superseded, one same-day conflict), L1 focus and three earlier uses that form one cluster |
| `--empty` | Start from an empty in-memory archive |
| `--corpus FILE.jsonl` | Load a corpus in the fixture format, e.g. one from `testdata/generated/` |
| `--db FILE` | Open an existing archive. **Writes are real**, so only use a copy |
| `--lexical` | Skip the embedding model. Otherwise MiniLM loads from `--model-dir`, `local/models` or `.models` if present |
| `--port N` | Default 8765. The server only binds to 127.0.0.1 |

### Layout

- **Actions** (left) — Search, Read, Feedback (record a use), Ingest, Fact (write a dated state), Focus (replace L1).
  After a search, tick the results that helped and press **Record use** to reinforce them together.
  Use **cite** on any passage to add it to the evidence of a fact, focus or feedback.
- **Operation** (middle) — the selected call:
  - **Calls**: the nested call tree across `memory.*`, `store.*`, `assoc.*` and `encoder.*`, with time,
    SQL statement counts and, on click, sample arguments, results and the SQL itself. Repeated calls are merged (×N).
  - **Ranking**: every search candidate with its score split into the weighted parts
    (coverage, lexical, semantic, phrase, original, verbatim, state), showing which made the top *k*.
  - **Changes**: a plain-language diff of the archive: new records, link weights moving, links promoted
    or falling below threshold, clusters forming, growing or dissolving, facts becoming historical, stale or conflicting.
  - **Result**: the raw JSON an agent would receive.
- **Archive** (right) — L1 focus and generated directory; L2 clusters, all links with support against the
  promotion threshold, dated facts with flags; L3/L4 sources and passages; uses with decay weight; a link graph.
  Rows are highlighted by the selected operation: orange = returned, green = added or changed, blue = touched by calls.
- **Clock** (top) — the simulated date that all feedback weights decay against. Jump +1/+7/+30/+90 days to
  watch clusters fade (support halves every 90 days; links promote at 1.25 by default).
- **History** (bottom) — every operation this session. Click one to inspect it again. Other open tabs update live.

Click any reference chip to read that record, which is traced like any other call.

### How it works

[live.py](live.py) is a standard-library HTTP server. A single worker thread owns the SQLite connection.
Tracing wraps the instance methods of one `Memory`, its `SQLiteStore`, each `Associations` snapshot and
the encoder, and attaches SQL statements via `sqlite3`'s trace callback. Library code is unchanged apart
from `Memory._score_parts`, which exposes the existing ranking terms. Snapshots before and after each
operation produce the diff. Updates stream to the page over server-sent events.

It is a development tool with no authentication. It refuses non-local `Host` headers and requires JSON
posts, so other websites cannot drive it. Keep real personal or client data out of it.
