"""Public, host-driven L2 review. No model call runs inside a write transaction."""
from collections import defaultdict
from hashlib import sha256
import json

from .memory import Memory, _CONCEPT_LIMIT
from .records import strings
from .storage import DistillationStore


def _digest(*values):
    return sha256(json.dumps(values, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _public(memory):
    if memory._topic is not None:
        raise PermissionError("Distillation requires a public session")


def _groups(snapshot):
    by_member = defaultdict(list)
    # A confirmed link still needs review when new retrievals reinforce it.
    edges = {(a, b): dict(a=a, b=b, support=strength, proofs=list(proofs))
             for (a, b), strength, proofs in snapshot.pairs()}
    for (a, b), support, turns in snapshot.retrieval_pairs():
        edge = edges.setdefault((a, b), dict(a=a, b=b, support=.5 * support, proofs=[]))
        edge["proofs"].extend(turns)
    for edge in edges.values():
        by_member[edge["a"]].append(edge)
    for cluster in snapshot.clusters():
        links = [link for ref in cluster.members for link in by_member[ref]]
        # Decay alone shouldn't enqueue an unchanged group every day.
        mark = _digest("review", cluster.ref,
                       [(edge["a"], edge["b"], edge["proofs"]) for edge in links])
        yield cluster, links, mark


def _editable(record):
    if record is None:
        return dict(content="", revision=0, evidence=[])
    return dict(content=record.content, revision=record.revision or 0, evidence=list(record.evidence))


def get_distillation_context(memory: Memory, *, limit=8, concept_refs=(), include_empty=False):
    """Return unreviewed groups and related concepts. Explicit refs also select unrelated concepts.

    With include_empty, allow a host to edit concepts or L1 even when no groups are pending.
    The token guards against concurrent changes and does not confer authorization.
    """
    _public(memory)
    if type(limit) is not int or not 1 <= limit <= 50 or type(include_empty) is not bool:
        raise ValueError("Expected limit 1–50 and a boolean include_empty")
    refs = strings(concept_refs, 100, label_maximum=256)
    store: DistillationStore = memory._store
    snapshot = memory._associations()
    groups, members, wanted = [], set(), set()
    for cluster, links, mark in _groups(snapshot):
        if store.distillation_marked(mark):
            continue
        members.update(cluster.members)
        wanted.update(key for link in links for key in link["proofs"] if key in snapshot.turns)
        prompts = [dict(ref=key, prompt=snapshot.events[key]["question"],
                        date=snapshot.events[key]["date"]) for key in cluster.uses]
        evidence = [dict(ref=p.ref, title=p.title, date=p.date, source=p.source, content=p.content)
                    for p in cluster.passages]
        groups.append(dict(ref=cluster.ref, title=cluster.title, members=list(cluster.members),
                           links=links, evidence=evidence, prompts=prompts))
        if len(groups) == limit:
            break
    if wanted:
        turns = {key: event for key, event in store.retrievals(until=snapshot.now) if key in wanted}
        for group in groups:
            proofs = dict.fromkeys(key for link in group["links"] for key in link["proofs"])
            group["prompts"].extend(dict(ref=key, prompt=turns[key]["prompt"],
                                         timestamp=turns[key]["timestamp"],
                                         conversation_id=turns[key]["conversation_id"],
                                         turn_id=turns[key]["turn_id"])
                                    for key in proofs if key in turns)

    concepts = [dict(ref=r.ref, title=r.title, **_editable(r)) for r in store.concepts(None)
                if not r.retired and (r.ref in refs or members.intersection(r.evidence))]
    if set(refs).difference(c["ref"] for c in concepts):
        raise ValueError("Expected active public concept refs")
    context = dict(status="ready" if groups or include_empty else "empty",
                   groups=groups, concepts=concepts, core=_editable(store.get("L1")),
                   limits=dict(l1_tokens=memory._l1_tokens, l1_characters=memory._l1_characters,
                               concept_characters=_CONCEPT_LIMIT, evidence_per_record=16))
    options = dict(limit=limit, concept_refs=refs, include_empty=include_empty)
    context["batch_token"] = json.dumps([options, _digest(options, context)], separators=(",", ":"))
    return context


def _validate(plan):
    if not isinstance(plan, dict) or plan.keys() - {"core", "concepts", "retire", "prune", "reviewed"}:
        raise ValueError("Unexpected distillation plan fields")
    for field in ("concepts", "retire", "prune", "reviewed"):
        if not isinstance(plan.get(field, []), list):
            raise ValueError(f"Expected a list for {field}")
    revisions = {}
    for field, required in (("core", {"content"}), ("concepts", {"ref", "title", "content"}),
                            ("retire", {"ref"})):
        if field not in plan:
            continue
        items = [plan[field]] if field == "core" else plan[field]
        required.add("expected_revision")
        optional = {"evidence"} if field != "retire" else set()
        for item in items:
            if not isinstance(item, dict) or required - item.keys() or item.keys() - required - optional:
                raise ValueError(f"Invalid {field} fields")
            rev, ref = item["expected_revision"], item.get("ref", "L1")
            if type(rev) is not int or rev < 0 or not isinstance(ref, str) or ref in revisions:
                raise ValueError("Expected unique refs and nonnegative revision numbers")
            revisions[ref] = rev + 1
    reviewed = list(strings(plan.get("reviewed", []), 50))
    pairs = []
    for pair in plan.get("prune", []):
        refs = strings(pair, 2, label_maximum=256)
        if len(refs) != 2:
            raise ValueError("Expected two distinct passage refs")
        pairs.append(sorted(refs))
    if not (pairs or reviewed or revisions):
        raise ValueError("Empty distillation plan")
    return dict(status="applied", revisions=revisions, reviewed=reviewed, pruned=pairs)


def _review(memory, groups, result):
    store = memory._store
    reviewed = {g["ref"]: set(g["members"]) for g in groups if g["ref"] in result["reviewed"]}
    if len(reviewed) != len(result["reviewed"]):
        raise ValueError("Unknown review group")
    pairs = set(map(tuple, result["pruned"]))
    if pairs:
        visible = {(e["a"], e["b"]) for g in groups for e in g["links"]}
        if not pairs <= visible:
            raise ValueError("Unknown link")
        snapshot = memory._associations()
        # Suppress both signals, even if the weaker one wasn't needed to qualify the link.
        for signal in (snapshot.pairs, snapshot.retrieval_pairs):
            for (a, b), _, proofs in signal(include_weak=True):
                if (a, b) in pairs:
                    store.prune_link(a, b, proofs, snapshot.now)
    if reviewed:
        # A pruned bridge can split the reviewed component into multiple groups.
        for cluster, _, mark in _groups(memory._associations()):
            if any(members.issuperset(cluster.members) for members in reviewed.values()):
                store.mark_distillation(mark)


def apply_distillation(memory: Memory, batch_token: str, plan: dict):
    """Apply explicit concepts, retirements, core, prune and reviewed changes atomically.

    All edits require expected_revision (zero for creation). Retrying the same JSON
    plan with the same token returns the original result without writing again.
    """
    _public(memory)
    result = _validate(plan)
    try:
        options, _ = json.loads(batch_token)
        if options.keys() != {"limit", "include_empty", "concept_refs"}:
            raise ValueError
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("Invalid distillation token") from exc
    receipt = _digest("applied", batch_token, plan)
    store: DistillationStore = memory._store
    with store.transaction():
        if store.distillation_marked(receipt):
            return result
        context = get_distillation_context(memory, **options)
        if context["batch_token"] != batch_token or context["status"] != "ready":
            raise ValueError("Stale distillation batch")
        visible = {c["ref"] for c in context["concepts"]}
        for item in plan.get("concepts", []):
            if item["expected_revision"] and item["ref"] not in visible:
                raise ValueError("Concept outside batch")
            memory.write_concept(**item)
        for item in plan.get("retire", []):
            if item["ref"] not in visible:
                raise ValueError("Concept outside batch")
            memory.retire_concept(**item)
        if "core" in plan:
            memory.write("L1", **plan["core"])
        _review(memory, context["groups"], result)
        store.mark_distillation(receipt)
    return result
