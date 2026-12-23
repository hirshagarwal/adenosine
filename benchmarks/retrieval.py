"""Measure the public search API against independently labeled passages."""
from dataclasses import dataclass
import re
from time import perf_counter
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

from adenosine import InMemoryStore, Memory, estimate_tokens


@dataclass(frozen=True)
class Case:
    key: str
    category: str
    query: str
    expected: tuple[str, ...]
    private_topic: str | None
    as_of: str | None
    history: bool


def _targets(answers, passages):
    refs = []
    for answer in answers:
        matches = [p.ref for p in passages if answer in p.content]
        if len(matches) != 1:
            raise ValueError("Each answer must match exactly one passage in this transcript")
        refs.append(matches[0])
    return tuple(dict.fromkeys(refs))


def _index(store, rows):
    sources, labels, replaced, cases = {}, {}, {}, []
    for line, row in enumerate(rows, 1):
        try:
            prior = sources.get(row.get("replaces"))
            # Random source IDs break ranking ties. Stabilize only this test archive.
            stable_id = uuid5(NAMESPACE_URL, "adenosine/benchmark/" + row["id"]).hex
            with patch("adenosine.stores.identifier", new=lambda prefix: prefix + ":" + stable_id):
                source = store.ingest(row["content"], title=row["title"], date=row["date"],
                                      media="transcript", fidelity=row.get("fidelity", "verbatim"),
                                      author="benchmark", topics=row.get("topics", []),
                                      private_topic=row.get("private_topic"), replaces=prior)
            sources[row["id"]] = source
            if prior:
                replaced[prior] = min(row["date"], replaced.get(prior, row["date"]))
            passages = [store.get(ref) for ref in store.evidence(source)]
            for number, record in enumerate(passages, 1):
                labels[record.ref] = f"{line}.{number}"
            for number, question in enumerate(row.get("questions", []), 1):
                category = question.get("category", "custom")
                if not re.fullmatch(r"[A-Za-z0-9-]{1,40}", category):
                    raise ValueError("Use a short alphanumeric category with optional hyphens")
                cases.append(Case(f"{line}.{number}", category, question["query"],
                                  _targets(question["answers"], passages),
                                  row.get("private_topic"), question.get("as_of"),
                                  question.get("history", False)))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Corpus line {line}: {exc}") from exc
    return labels, replaced, cases


def _search(store, case, semantic, labels, replaced):
    agent = Memory(store, private_topic=case.private_topic)
    opts = dict(kind="passage", limit=5, semantic=semantic, suggest=False)
    start = perf_counter()
    hits = agent.search(case.query, as_of=case.as_of, history=case.history, **opts)
    elapsed = (perf_counter() - start) * 1000
    found = [p.record.ref for p in hits]
    ranks = [found.index(ref) + 1 for ref in case.expected if ref in found]
    checks = {}
    until = case.as_of or "9999-12-31"
    checks["visibility"] = all(
        p.record.private_topic in (None, case.private_topic) and p.record.date <= until
        and (case.history or p.record.source not in replaced or replaced[p.record.source] > until)
        for p in hits
    )
    # Probe the same query outside its authorized scope / historical snapshot.
    if case.private_topic or case.as_of or case.history:
        public = Memory(store).search(case.query, **opts)
        if case.private_topic:
            checks["privacy"] = all(p.record.private_topic is None for p in public)
        if case.as_of or case.history:
            checks["supersession"] = all(p.record.source not in replaced for p in public)
    return dict(case=case.key, category=case.category, rank=min(ranks, default=0),
                complete=len(ranks) == len(case.expected),
                expected=[labels[ref] for ref in case.expected],
                found=[labels[ref] for ref in found], checks=checks, ms=elapsed,
                tokens=sum(estimate_tokens(p.record.content) for p in hits))


def measure(rows, modes, encoder=None):
    """Use the same lexical index and cases in both modes. Time search calls only."""
    if "hybrid" in modes and encoder is None:
        raise ValueError("Hybrid evaluation requires an encoder")
    with InMemoryStore() as store:
        start = perf_counter()
        labels, replaced, cases = _index(store, rows)
        setup = perf_counter() - start
        audit = store.audit()
        result = dict(sources=len(rows), passages=len(labels), questions=len(cases),
                      setup_s=setup, integrity=audit["integrity"], broken=len(audit["broken"]),
                      modes={})
        if "hybrid" in modes:
            store.encoder = encoder
            start = perf_counter()
            store.rebuild(vectors_only=True)
            result.update(model=encoder.name, embed_s=perf_counter() - start)
        for mode in modes:
            result["modes"][mode] = [_search(store, case, mode == "hybrid", labels, replaced)
                                    for case in cases]
        return result
