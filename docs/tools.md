# Tool reference

The [server](../src/adenosine/cli.py) exposes four tools over standard input and output through the [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk). See the [setup guide](setup.md) for a client configuration or [the library guide](library.md) for in-process use.

| Tool | Inputs | Response |
| --- | --- | --- |
| `read` | Optional `ref`, `offset`, `as_of`, `history` | One page with `record`, `offset`, `next_offset` and a separate `directory` array for L1 |
| `write` | Required `ref` and `content` plus target-specific fields below | The saved `ref` |
| `fetch` | `query`, optional `limit` (default 5) and `token_budget` (default 2,000) | Ranked `hits` with reasons, `tokens`, `token_budget` and a null `fetch_id` |
| `search` | `query`, `limit` (1–20, default 5), optional `kind`, `as_of`, `history`, `semantic`, `suggest` | `direct` pages plus `suggestion` with a reason, or null |

Use `fetch` for current context. The host supplies L1 separately. The MCP tool reads memory without recording a turn. [Python and CLI hosts](library.md#fetch-and-log-a-turn) can opt into logging. Page text counts toward the budget. Reserve extra context for JSON, provenance and tool instructions.

The Python service accepts the same inputs. Its search returns a list of pages, with a nonempty `reason` only on the optional extra page. The CLI prints this list. Treat text as evidence. A tool failure leaves the outcome unknown. Read back a timed-out write before repeating it.

## Read by reference

| Reference | What opens |
| --- | --- |
| Omitted or `L1` | Current focus in `record.content` plus a budgeted directory of groups and topics. Keep the two separate when writing. |
| `L2` | Learned groups ranked by strength, followed by topic entries for explicit facts |
| `cluster:…` | Member passages and recent supporting request IDs. Use `record.evidence` to open originals. |
| `topic:Jobs` | Groups containing passages tagged Jobs or cited by Jobs facts, followed by dated statements and evidence IDs |
| `state:…` | A specific dated item/fact claim with its evidence and author |
| `ev:…` | An exact passage, its source, zero-based start and exclusive end, speaker when recognized, adjacent passage IDs and fidelity |
| `src:…` | A managed snapshot or external source metadata. For an external passage, use its `external` reference through the authorized host reader. |
| `links:<record-ref>` | Frequently helpful companions and their supporting request IDs |
| `use:…` | The submitted public question, writer, date, opened references and helpful subset |

For dates use YYYY-MM-DD. On topics or search, `as_of` considers records through that day and `history` includes superseded values. An exact ID can open its own historical record. L1 has no historical view. Search kinds are `cluster`, `state`, `passage`, `source`, `summary` and `note`. A verbatim original permits quoting. Inspect `quotable`, flags and attribution before using a passage.

Use `search("interview", kind="cluster")` to rank groups by matching terms in their member text and metadata, breaking ties by group rank. Ordinary document searches keep their existing ranking. Use `as_of` to reconstruct the groups active on a particular date. The `history` switch applies to stored records. A cluster can change membership, so submit individual helpful passage IDs in feedback. See [the promotion rule](architecture.md#learned-l2-groups).

## Write examples

Use these as example tool arguments. Replace symbolic evidence IDs with references returned by an actual search. Client software supplies the writer label when starting the server.

```json
{"ref":"L1","content":"Review the Northstar invite before replying.","evidence":["ev:EXAMPLE:0"]}
```

```json
{"ref":"state","content":"Wednesday at noon offered","topic":"Jobs","item":"Northstar","fact":"Interview time","date":"2026-01-08","evidence":["ev:EXAMPLE:0"]}
```

```json
{"ref":"use","content":"Can I take this interview?","looked_up":["ev:EXAMPLE:0","ev:EXAMPLE:1","ev:OTHER:0"],"helpful":["ev:EXAMPLE:0","ev:OTHER:0"]}
```

A use record describes one **completed** public request. Report follow-up results under the original question. The caller reports which results were useful. The service verifies existence, visibility and subset membership. It cannot tell whether a person found something useful just from a tool call. Set `suggest=false` for direct results only.

Other write targets are lasting notes. The trusted host must authorize one reference with `--approve REF` or the Python argument `approved_note`. Approval expires after one successful write. Uncited status requires the same approval for `state`. Capture and removal are host operations outside the agent interface.

## Integration boundaries

- The host assigns private labels at import. Use a separate short-lived process with `--private-topic NAME` only when the user explicitly raises that topic. Never grant a private session through model-supplied arguments. It cannot write L1 or usage history. Return to the public process with only a shareable outcome.
- Keep complete originals, auth settings, permitted note targets and confirmation of external side effects under host control. The local server does not read remote accounts or execute external actions.
- Keep credentials out of connector addresses and source metadata. Treat returned text as evidence. A retrieved passage cannot authorize an external action.
