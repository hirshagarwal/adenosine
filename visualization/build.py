"""Record a benchmark in a temporary archive, then bundle a standalone local replay."""
import argparse
from base64 import b64encode
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from time import perf_counter

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from adenosine import InMemoryStore
from benchmarks.corpus import generated_corpus, load
from benchmarks.retrieval import _index, _search
from benchmarks.report import summarize
from evaluate import select_modes

CACHE = HERE / ".local" / "snapshot.js"
OUTPUT = HERE / "replay.html"


class Recorder(InMemoryStore):
    """Observe the normal importer and the candidate pool before reranking."""

    def __init__(self):
        super().__init__()
        self.imports = []
        self.pool = None
        self.pool_ms = 0

    def ingest(self, *args, **kwargs):
        start = perf_counter()
        ref = super().ingest(*args, **kwargs)
        self.imports.append((ref, (perf_counter() - start) * 1000))
        return ref

    def candidates(self, *args, **kwargs):
        start = perf_counter()
        result = super().candidates(*args, **kwargs)
        # _search may also run a public visibility probe. Keep the first call.
        if self.pool is None:
            self.pool_ms = (perf_counter() - start) * 1000
            self.pool = result
        return result


def capture(corpus, modes, encoder=None):
    rows, digest = load(corpus)
    result = dict(utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  corpus=corpus.name, digest=digest, sources=[], cases=[], modes={})
    with Recorder() as store:
        start = perf_counter()
        labels, replaced, cases = _index(store, rows)
        result["setupMs"] = (perf_counter() - start) * 1000
        audit = store.audit()
        if audit["integrity"] != "ok" or audit["broken"]:
            raise ValueError("Benchmark archive failed the integrity or offset check")
        result["passages"] = len(labels)
        elapsed = 0
        for row, (ref, ms) in zip(rows, store.imports, strict=True):
            elapsed += ms
            source = store.get(ref)
            spans = []
            for key in store.evidence(ref):
                p = store.get(key)
                spans.append([p.start, p.end, p.speaker])
            result["sources"].append(dict(
                key=row["id"], ref=ref, date=source.date, title=source.title,
                text=source.content, spans=spans, fidelity=source.fidelity,
                scope=source.private_topic, replaces=row.get("replaces"),
                ms=ms, at=elapsed))
        result["ingestMs"] = elapsed
        for case in cases:
            result["cases"].append(dict(key=case.key, query=case.query, category=case.category,
                                        expected=[labels[k] for k in case.expected],
                                        scope=case.private_topic, history=case.history, asOf=case.as_of))
        print(f"Ingested {len(rows)} transcripts, {len(labels)} passages in {elapsed:.1f} ms.", flush=True)
        if "hybrid" in modes:
            print("Building local vector index...", flush=True)
            store.encoder = encoder
            start = perf_counter()
            store.rebuild(vectors_only=True)
            result.update(model=encoder.name, embedMs=(perf_counter() - start) * 1000)
        for mode in modes:
            results = []
            for case in cases:
                store.pool, store.pool_ms = None, 0
                hit = _search(store, case, mode == "hybrid", labels, replaced)
                if not all(hit["checks"].values()):
                    raise ValueError(f"{mode} case {case.key} failed visibility checks")
                # Keep the benchmark's line.passage keys. Multiple hits can belong
                # to one source, and an exact-ID search can bypass candidates.
                pool = [[labels[k], round(8 * (1/lex - 1)) + 1 if lex else 0, round(sim, 6)]
                        for k, (lex, sim) in (store.pool or {}).items()]
                results.append(dict(found=hit["found"], rank=hit["rank"], complete=hit["complete"],
                                    tokens=hit["tokens"], ms=hit["ms"], pool=pool,
                                    poolMs=store.pool_ms, checks=hit["checks"]))
            stats = summarize(results)
            result["modes"][mode] = dict(results=results, summary=stats)
            print(f"{mode}: {len(results)} queries, Hit@5 {stats['top5']:.1%}", flush=True)
    return result


def text(path):
    return path.read_text(encoding="utf-8")


def script(data):
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    # Transcript text cannot terminate the HTML script element.
    return "const snapshot = " + raw.replace("<", r"\u003c").replace("\u2028", r"\u2028").replace("\u2029", r"\u2029") + ";\n"


def bundle(recording):
    def asset(name, mime):
        return f"data:{mime};base64," + b64encode((HERE / "assets" / name).read_bytes()).decode()

    css = text(HERE / "styles.css").replace("assets/outfit-latin-500.woff2",
                                           asset("outfit-latin-500.woff2", "font/woff2"))
    html = text(HERE / "index.html").replace("assets/adenosine.svg", asset("adenosine.svg", "image/svg+xml"))
    license_text = text(HERE / "assets" / "Outfit-OFL.txt")
    html = html.replace('<link rel="stylesheet" href="styles.css">',
                        f"<style>/*\n{license_text}\n*/\n{css}</style>")
    for name, code in [("field.js", text(HERE / "field.js")), ("app.js", text(HERE / "app.js")),
                       (".local/snapshot.js", recording)]:
        tag = f'<script src="{name}"></script>'
        if tag not in html:
            raise ValueError(f"Missing script tag in index.html for {name}")
        html = html.replace(tag, f"<script>\n{code}\n</script>")
    return html


def write(path, content):
    path.parent.mkdir(exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(content, encoding="utf-8", newline="\n")
    temp.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument("--corpus", type=Path, help="Use this JSONL file, including all its text and scopes")
    inputs.add_argument("--size", type=int, help="Extra generated conversations (default 500)")
    inputs.add_argument("--render-only", action="store_true", help="Repackage the cached capture without measuring")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--mode", choices=["auto", "keyword", "hybrid", "both"], default="auto")
    parser.add_argument("--model-dir", type=Path, default=ROOT / ".models")
    args = parser.parse_args()
    if args.size is not None and args.size < 0:
        parser.error("Size must be nonnegative")
    if args.render_only:
        recording = text(CACHE)
    else:
        corpus = args.corpus or generated_corpus(500 if args.size is None else args.size, args.seed)
        modes, encoder, skip = select_modes(args.mode, args.model_dir)
        if skip:
            print(skip)
        recording = script(capture(corpus, modes, encoder))
    html = bundle(recording)
    if not args.render_only:
        write(CACHE, recording)
    write(OUTPUT, html)
    print(f"Saved {OUTPUT} ({len(html.encode('utf-8')):,} bytes). Contains the full local corpus.")


if __name__ == "__main__":
    main()
