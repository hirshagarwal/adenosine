# Testing and optimizing retrieval

Run these commands in the Adenosine checkout. All tests use in-memory or temporary archives. The evaluator never connects to Lighthouse or searches an existing memory database.

## Choose a run

| Command | What it exercises |
| --- | --- |
| `python -m unittest -v` | Library and CLI compatibility, transcript capture, memory behavior, privacy, ranking, benchmark scores and reports. The real MCP and MiniLM tests run when available. |
| `python evaluate.py --size 0 --mode keyword` | Six questions against the three [example transcripts](../testdata/examples.jsonl) using only the standard library. |
| `python evaluate.py` | Three examples plus 500 generated transcripts with seed 42. Includes hybrid search when local dependencies and weights are available. |
| `python evaluate.py --mode both` | Require keyword and hybrid results on identical data. See [model setup](setup.md#install-optional-features). |
| `python evaluate.py --mode hybrid --model-dir .models` | Measure hybrid retrieval alone. |
| `python evaluate.py --size 2000 --seed 7 --mode keyword` | Stress retrieval with a larger, different sample. |
| `python evaluate.py --smoke` | Original 12-question model comparison with zero and 200 distractors. Prints JSON to the terminal. |

The default benchmark includes 456 questions. It tests literal matches, paraphrases, speakers with repeated names, dates, retrieval after long passages, private topics, multiple required passages, historical snapshots and corrections. Some transcripts contribute distractors only. The generator samples project and decision pairs without replacement and uses distinct phase names for larger batches. These are synthetic conversations. Use separately labeled, held-out examples to judge performance on your workload.

## Compare two runs

```sh
python evaluate.py --mode keyword --report reports/before.md
# Change the retrieval implementation, then run the same questions.
python evaluate.py --mode keyword --baseline reports/before.md --report reports/after.md
```

Each run saves a Markdown summary and a matching JSON file with every case. Keep both together. The default filenames include the UTC time. An explicit `--report` path replaces the files with that name. Comparisons read the JSON file, check the corpus SHA-256 and report changes for each shared mode. If the generator changes, use `--corpus` with the original file listed in the report.

- **Hit@1 and Hit@5** measure whether at least one labeled passage appeared at the requested depth. **All@5** requires every labeled passage. Inspect this column for questions that require multiple pieces of evidence.
- **MRR@5** gives a first-place result 1 point, second place ½ point and a miss 0. Scores use passage references, so a different transcript with similar wording earns no credit. The benchmark does not score generated answers.
- **Median and p95** time direct `Memory.search` calls with suggestions off. The benchmark records archive preparation and vector indexing separately. Reported tokens estimate the size of excerpts returned per query. Compare timings on the same machine.
- **Checks** cover SQLite integrity, broken links and offsets, result visibility and public replays of private or historical questions. A failed check exits with status 1. Set `--min-hit5 0.85` to also require at least 85% in every selected mode. A failed target still writes the report. Invalid inputs or a missing explicitly requested model exit with status 2.
- **Cases to inspect** lists misses first. Case `12.2` means question 2 on JSONL line 12. Expected passage `12.4` means passage 4 of that transcript. A zero rank in JSON means the target missed the top five. Source IDs are stable during the benchmark so ranking ties can be reproduced.

## Use a local corpus

Generated inputs live in `testdata/generated/`. Git ignores everything under `testdata/` except `examples.jsonl`, and ignores `reports/`. Keep personal material out of the example file. Reports omit transcript bodies and queries, but categories, scores and case numbers can still be sensitive. The local corpus files contain the complete original text.

To try the format, copy the examples to `testdata/local.jsonl` and run the following command.

```sh
python evaluate.py --corpus testdata/local.jsonl --mode keyword
```

Supply one UTF-8 JSON object per line. Escape newlines inside the content. The following example is shown on multiple lines for readability.

```json
{
  "id": "desk-01",
  "title": "Library rota",
  "date": "2026-04-06",
  "content": "Lin: Staff arrive at noon.\nMax: The desk closes at six.",
  "questions": [
    {
      "category": "multi",
      "query": "library staff arrival and desk closing",
      "answers": ["arrive at noon", "closes at six"]
    }
  ]
}
```

Use a unique string `id`. Each answer is a case-sensitive excerpt that identifies exactly one passage in its own transcript. For a distractor, omit `questions` or supply an empty array. Optional transcript fields are `topics`, `fidelity`, `private_topic` and `replaces` (an earlier line's ID). Questions run in the transcript's privacy scope and accept `as_of` and `history`. Give questions about superseded versions an appropriate date or `"history": true`. Categories can use letters, numbers and hyphens up to 40 characters. Keep the same file and line order for a baseline comparison.
