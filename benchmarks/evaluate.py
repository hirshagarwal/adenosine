"""Benchmark isolated transcript retrieval and save Markdown and JSON results."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import sqlite3

from adenosine import InMemoryStore, Memory, MiniLM
from .corpus import generated_corpus, load
from .report import compare, failures, markdown, summarize
from .retrieval import measure


ROOT = Path(__file__).resolve().parents[1]


CASES = [
    ("Transport", "Mia: The automobile is parked in the garage.", "Where is my car?"),
    ("Northstar", "Jules: Our interview is on Wednesday at noon.", "Northstar interview"),
    ("Northstar", "Reese: The exclusivity clause expires next year.", "exclusivity clause"),
    ("Caravel", "Dana: We will reimburse the train ticket.", "Caravel train ticket"),
    ("Travel", "My flight to Madrid departs on Sunday.", "airplane departure"),
    ("Repairs", "Rosa: A plumber will fix the leaking kitchen pipe.", "water leak"),
    ("Garden", "Kai: Water basil at dawn.", "Kai basil"),
    ("Northstar", "Mira: We moved the board meeting to March.", "Northstar board meeting"),
    ("Library", "Shirin: Books must be returned by Thursday.", "Library Thursday"),
    ("Greenwich", "I biked across the river on a bicycle.", "cycling"),
    ("Bluebird", "Max: Hotel reservations are refundable.", "Max refundable"),
    ("Bluebird", "Max: The recruiting panel will meet in June.", "recruiting panel"),
]


def evaluate(model_dir=ROOT / "local" / "models"):
    """Original twelve-question smoke comparison, retained for existing callers."""
    encoder = MiniLM(model_dir)
    report = []
    for extra in (0, 200):
        store = InMemoryStore()
        try:
            expected = []
            for i, (title, text, query) in enumerate(CASES):
                src = store.ingest(text, title=title, date=f"2026-{1+i:02d}-01",
                                   media="chat", fidelity="verbatim", author="fixture")
                expected.append((query, store.evidence(src)[0]))
            for i in range(extra):
                store.ingest(f"Alex: Weekly planning notes for project {i}.", title=CASES[i % len(CASES)][0],
                             date="2025-12-01", media="chat", fidelity="verbatim", author="fixture")
            store.encoder = encoder
            store.rebuild(vectors_only=True)
            agent = Memory(store)
            for semantic in (False, True):
                top1 = top5 = 0
                misses = []
                for query, ref in expected:
                    hits = agent.search(query, kind="passage", limit=5, semantic=semantic, suggest=False)
                    found = [p.record.ref for p in hits]
                    top1 += ref in found[:1]
                    top5 += ref in found
                    if ref not in found:
                        misses.append(query)
                report.append(dict(passages=extra+len(expected), questions=len(expected),
                                   search="hybrid" if semantic else "keyword",
                                   top1=top1, top5=top5, misses=misses))
        finally:
            store.close()
    return report


def select_modes(mode, folder):
    if mode == "keyword":
        return ["keyword"], None, None
    try:
        encoder = MiniLM(folder)
    except (FileNotFoundError, ImportError) as exc:
        if mode != "auto":
            raise ValueError("Hybrid search needs the semantic extra and local model files") from exc
        return ["keyword"], None, "Hybrid search skipped because the local model or dependencies are missing."
    return (["hybrid"] if mode == "hybrid" else ["keyword", "hybrid"]), encoder, None


def run(args):
    now = datetime.now(timezone.utc)
    path = args.report or ROOT / "local" / "reports" / now.strftime("run-%Y%m%dT%H%M%S-%fZ.md")
    if path.suffix.lower() != ".md":
        raise ValueError("Use a .md path for the report")
    path.parent.mkdir(parents=True, exist_ok=True)
    if args.corpus:
        corpus = args.corpus
        description = "User-supplied JSONL corpus."
    else:
        corpus = generated_corpus(args.size, args.seed)
        description = f"Examples plus {args.size} synthetic conversations, seed {args.seed}. File `{corpus.name}`."
    rows, digest = load(corpus)
    if args.baseline:
        baseline = json.loads(args.baseline.with_suffix(".json").read_text(encoding="utf-8"))
        if baseline.get("corpus_sha256") != digest:
            raise ValueError("Baseline corpus differs. Use the same JSONL file for both runs.")
    modes, encoder, skip = select_modes(args.mode, args.model_dir)
    if skip:
        print(skip)
    print(f"Evaluating {len(rows)} transcripts with {' and '.join(modes)} search.", flush=True)
    result = measure(rows, modes, encoder)
    result.update(utc=now.isoformat(timespec="seconds"), python=platform.python_version(),
                  sqlite=sqlite3.sqlite_version, input=description, corpus_sha256=digest,
                  min_hit5=args.min_hit5, skip=skip)
    if args.baseline:
        result.update(changes=compare(result, baseline), baseline_utc=baseline["utc"])
    result["summary"] = {mode: summarize(cases) for mode, cases in result["modes"].items()}
    for mode, s in result["summary"].items():
        print(f"{mode}  Hit@1 {s['top1']:.1%}  Hit@5 {s['top5']:.1%}  "
              f"All@5 {s['complete']:.1%}  p95 {s['p95']:.2f} ms")
    path.write_text(markdown(result), encoding="utf-8")
    path.with_suffix(".json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Report saved to {path}")
    errors = failures(result)
    for error in errors:
        print(f"FAIL  {error}")
    return int(bool(errors))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--size", type=int, default=500, help="Additional transcripts (default 500, 0 for examples)")
    inputs.add_argument("--corpus", type=Path, help="Evaluate only this local JSONL file")
    inputs.add_argument("--smoke", action="store_true", help="Run the original 12-question model comparison as JSON")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--mode", choices=["auto", "keyword", "hybrid", "both"], default="auto")
    parser.add_argument("--model-dir", type=Path, default=ROOT / "local" / "models")
    parser.add_argument("--report", type=Path, help="Markdown output path (default local/reports/run-<UTC>.md)")
    parser.add_argument("--baseline", type=Path, help="Prior .md or .json report on the same corpus")
    parser.add_argument("--min-hit5", type=float, default=0, help="Fail if any mode scores below this fraction (0–1)")
    args = parser.parse_args(argv)
    if args.size < 0 or not 0 <= args.min_hit5 <= 1:
        parser.error("Size must be nonnegative and min-hit5 must be between 0 and 1")
    try:
        if args.smoke:
            print(json.dumps(evaluate(args.model_dir), indent=2))
            return 0
        return run(args)
    except (ValueError, OSError, ImportError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
