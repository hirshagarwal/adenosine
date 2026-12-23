"""Reproducible retrieval smoke test. Uses only generated examples in RAM."""
import json
from pathlib import Path
from memory import Memory
from stores import InMemoryStore
from semantics import MiniLM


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


def evaluate():
    encoder = MiniLM(Path(__file__).with_name(".models"))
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


if __name__ == "__main__":
    print(json.dumps(evaluate(), indent=2))
