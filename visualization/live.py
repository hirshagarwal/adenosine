"""Live inspector: run real memory operations on a test archive and watch every call.

    python visualization/live.py            # seeded synthetic data, in RAM
    python visualization/live.py --empty    # start with an empty archive
    python visualization/live.py --corpus testdata/generated/calls-60-42-032674fffb0b.jsonl

Serves http://127.0.0.1:8765 only. A development tool, not part of the library: it has no
authentication and should only ever see synthetic or disposable data.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import wraps
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import combinations, count
import inspect
import json
from math import fsum
from pathlib import Path
import queue
import re
import sys
import threading
from time import perf_counter
import traceback

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))

from adenosine import InMemoryStore, Memory, MiniLM, Page, Record, SQLiteStore  # noqa: E402
from adenosine.associations import Associations, Cluster  # noqa: E402

STATIC = HERE / "live"
REF = re.compile(r"^(?:ev|src|state|use|cluster):[\w:.-]+$|^L[12]$|^topic:.+$")
START_DATE = "2026-01-20"


# --------------------------------------------------------------------------- tracing

def short(value, depth=0):
    """A compact, JSON-safe description of an argument or result."""
    if isinstance(value, Record):
        return f"{value.kind} {value.ref}"
    if isinstance(value, Page):
        return f"page {value.record.ref}" + (" (suggestion)" if value.reason else "")
    if isinstance(value, Cluster):
        return f"{value.ref} ({len(value.passages)} passages, {value.strength:.2f})"
    if isinstance(value, Associations):
        return f"associations @ {value.now} ({len(value.events)} uses)"
    if isinstance(value, str):
        return value if len(value) <= 80 else value[:77] + "…"
    if isinstance(value, (int, float, bool)) or value is None:
        return round(value, 4) if isinstance(value, float) else value
    if isinstance(value, dict):
        if depth:
            return f"{{{len(value)} keys}}"
        items = list(value.items())[:6]
        out = {str(k): short(v, 1) for k, v in items}
        if len(value) > 6:
            out["…"] = f"{len(value) - 6} more"
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        seq = list(value)
        if depth:
            return f"[{len(seq)} items]"
        out = [short(v, 1) for v in seq[:6]]
        if len(seq) > 6:
            out.append(f"… {len(seq) - 6} more")
        return out
    return type(value).__name__


def refs_in(value, found, depth=0):
    if depth > 3:
        return
    if isinstance(value, str):
        if REF.match(value):
            found.add(value)
    elif isinstance(value, Record):
        found.add(value.ref)
    elif isinstance(value, Page):
        found.add(value.record.ref)
    elif isinstance(value, Cluster):
        found.add(value.ref)
    elif isinstance(value, dict):
        for k, v in list(value.items())[:200]:
            refs_in(k, found, depth + 1)
            refs_in(v, found, depth + 1)
    elif isinstance(value, (list, tuple, set)):
        for v in list(value)[:200]:
            refs_in(v, found, depth + 1)


class Tracer:
    """Records nested calls, their timing, SQL statements and the refs they touched."""

    def __init__(self):
        self.active = False
        self.stack = []
        self.touched = set()
        self.scores = []

    @contextmanager
    def capture(self, name):
        root = dict(name=name, layer="op", calls=1, ms=0.0, sql=[], children=[])
        self.active, self.stack, self.touched, self.scores = True, [root], set(), []
        start = perf_counter()
        try:
            yield root
        finally:
            root["ms"] = (perf_counter() - start) * 1000
            self.active, self.stack = False, []

    def on_sql(self, statement):
        if self.active and self.stack:
            self.stack[-1]["sql"].append(" ".join(statement.split())[:400])

    def wrap(self, obj, name, layer):
        fn = getattr(obj, name)
        tracer = self
        label = f"{layer}.{name}"

        @wraps(fn)
        def traced(*args, **kwargs):
            if not tracer.active:
                return fn(*args, **kwargs)
            span = dict(name=label, layer=layer, calls=1, ms=0.0, sql=[], children=[],
                        args=[short(a) for a in args] + [f"{k}={short(v)}" for k, v in kwargs.items()])
            tracer.stack[-1]["children"].append(span)
            tracer.stack.append(span)
            refs_in(args, tracer.touched)
            refs_in(kwargs, tracer.touched)
            start = perf_counter()
            try:
                result = fn(*args, **kwargs)
                # Drain generators inside the span so their queries are attributed here.
                if inspect.isgenerator(result):
                    result = list(result)
                    span["result"] = short(result)
                    refs_in(result, tracer.touched)
                    result = iter(result)
                else:
                    span["result"] = short(result)
                    refs_in(result, tracer.touched)
                    if name == "_associations":
                        tracer.instrument_associations(result)
                    elif name == "_score_parts":
                        tracer.scores.append(dict(ref=args[2].ref, parts=result,
                                                  lexical=args[4], similarity=args[5]))
                return result
            except Exception as error:
                span["error"] = f"{type(error).__name__}: {error}"
                raise
            finally:
                span["ms"] = (perf_counter() - start) * 1000
                tracer.stack.pop()

        setattr(obj, name, traced)

    def instrument_associations(self, associations):
        for name in ("clusters", "related", "_pairs"):
            self.wrap(associations, name, "assoc")


def collapse(span):
    """Merge repeated sibling calls into one row with a count, preserving first-call order."""
    merged = {}
    for child in span["children"]:
        key = child["name"]
        sample = dict(args=child.pop("args", []), result=child.pop("result", None))
        if key not in merged:
            child["samples"] = [sample]
            merged[key] = child
            continue
        into = merged[key]
        into["calls"] += child["calls"]
        into["ms"] += child["ms"]
        into["sql"] += child["sql"]
        into["children"] += child["children"]
        if "error" in child:
            into["error"] = child["error"]
        if len(into["samples"]) < 5:
            into["samples"].append(sample)
    span["children"] = list(merged.values())
    for child in span["children"]:
        collapse(child)
    span["sqlCount"] = len(span["sql"]) + sum(c["sqlCount"] for c in span["children"])
    span["sql"] = span["sql"][:40]
    return span


# --------------------------------------------------------------------------- the lab

SEED_CONVERSATIONS = [
    dict(title="Launch planning", date="2026-01-06", topics=["Launch"], people=["Ada", "Kai"],
         content="Ada: The product launch moves to March 12 at the Pier 9 venue.\n"
                 "Kai: I will book the caterer once the guest list is final.\n"
                 "Ada: Budget for the launch is capped at 40,000 euros.\n"
                 "Kai: Marketing wants the press kit ready two weeks before."),
    dict(title="Venue walkthrough", date="2026-01-09", topics=["Launch"], people=["Kai", "Noor"],
         content="Noor: Pier 9 has a loading dock on the north side.\n"
                 "Kai: Great, the AV crew can unload there on the morning of the launch.\n"
                 "Noor: Parking is limited, so guests should take the ferry."),
    dict(title="Hiring sync", date="2026-01-12", topics=["Hiring"], people=["Mira", "Ben"],
         content="Mira: We extended an offer to Lin for the data engineer role.\n"
                 "Ben: Lin asked to start on February 2 instead of January 26.\n"
                 "Mira: That works. Her laptop needs to ship by January 28."),
    dict(title="Budget review", date="2026-01-15", topics=["Launch"], people=["Ada", "Sam"],
         content="Sam: Finance approved raising the launch budget to 45,000 euros.\n"
                 "Ada: Then we can add a live stream for remote guests."),
]


class Lab:
    """Owns the archive. Every method runs on the single worker thread."""

    def __init__(self, args):
        self.args = args
        self.encoder = None
        self.encoder_note = "lexical only (--lexical)" if args.lexical else ""
        self.now = START_DATE
        self.log = []
        self.ids = count(1)
        self.store = None
        self.memory = None

    # Setup -----------------------------------------------------------------
    def load_encoder(self):
        if self.args.lexical:
            return
        for folder in [self.args.model_dir, ROOT / "local/models", ROOT / ".models"]:
            if folder and (Path(folder) / "model.onnx").exists() and (Path(folder) / "tokenizer.json").exists():
                try:
                    self.encoder = MiniLM(folder)
                    self.encoder_note = f"MiniLM from {Path(folder).name}"
                except ImportError:
                    self.encoder_note = "embedding dependencies missing: lexical only"
                return
        self.encoder_note = "no model found: lexical only"

    def open(self, mode):
        if self.store is not None:
            self.store.close()
        self.tracer = Tracer()
        self.now = START_DATE
        if self.args.db:
            self.store = SQLiteStore(self.args.db, self.encoder)
        else:
            self.store = InMemoryStore(self.encoder)
        self.memory = Memory(self.store, author="inspector", clock=lambda: self.now)
        if mode == "seed":
            self.seed()
        elif mode == "corpus":
            self.load_corpus(self.args.corpus)
        self.instrument()

    def instrument(self):
        t = self.tracer
        self.store.db.set_trace_callback(t.on_sql)
        for name in ("read", "write", "search", "clusters", "_associations", "_flags", "_context",
                     "_layer_two", "_topic_view", "_suggest", "_cluster_search", "_record_use",
                     "_score_parts", "_get"):
            t.wrap(self.memory, name, "memory")
        for name in ("get", "put", "ingest", "evidence", "remember", "uses", "is_current",
                     "states_on", "conflict", "states", "candidates", "_save", "_embed", "_index"):
            t.wrap(self.store, name, "store")
        if self.encoder is not None:
            for name in ("encode", "similarities"):
                t.wrap(self.encoder, name, "encoder")

    def ingest_row(self, row, ids=None):
        replaces = None
        if row.get("replaces") and ids is not None:
            replaces = ids.get(row["replaces"])
        ref = self.store.ingest(row["content"], title=row.get("title") or row.get("id", "Untitled"),
                                date=row["date"], media=row.get("media", "chat"),
                                fidelity=row.get("fidelity", "verbatim"), author="seed",
                                people=row.get("people", []), topics=row.get("topics", []),
                                replaces=replaces)
        if ids is not None and row.get("id"):
            ids[row["id"]] = ref
        return ref

    def load_corpus(self, path):
        ids = {}
        rows = [json.loads(line) for line in Path(path).read_text("utf-8").splitlines() if line.strip()]
        for row in sorted(rows, key=lambda r: r["date"]):
            self.ingest_row(row, ids)
        last = max((r["date"] for r in rows), default=START_DATE)
        self.now = max(self.now, last)

    def seed(self):
        """Synthetic data: fixtures, a revision, dated facts, a conflict and some feedback."""
        ids = {}
        fixtures = ROOT / "benchmarks/fixtures/examples.jsonl"
        rows = [json.loads(line) for line in fixtures.read_text("utf-8").splitlines() if line.strip()]
        rows += SEED_CONVERSATIONS
        for row in sorted(rows, key=lambda r: r["date"]):
            self.ingest_row(row, ids)
        p = {}
        for src in self.store.records():
            if src.kind == "source":
                p[src.title] = self.store.evidence(src.ref)
        m = self.memory
        launch, venue, hiring, budget = (p["Launch planning"], p["Venue walkthrough"],
                                         p["Hiring sync"], p["Budget review"])
        m.write("state", "Launch on March 12 at Pier 9", topic="Launch", item="Product launch",
                fact="date and venue", evidence=[launch[0]], date="2026-01-06")
        m.write("state", "Budget capped at 40,000 euros", topic="Launch", item="Product launch",
                fact="budget", evidence=[launch[2]], date="2026-01-06")
        m.write("state", "Budget raised to 45,000 euros", topic="Launch", item="Product launch",
                fact="budget", evidence=[budget[0]], date="2026-01-15")
        m.write("state", "Lin starts on February 2", topic="Hiring", item="Lin",
                fact="start date", evidence=[hiring[1]], date="2026-01-12")
        m.write("state", "Lin starts on January 26", topic="Hiring", item="Lin",
                fact="start date", evidence=[hiring[1]], date="2026-01-12")
        # Feedback from earlier sessions: launch logistics co-used twice, ferry once.
        for when, question, looked, helpful in [
            ("2026-01-10", "How do guests get to the launch?", [launch[0], venue[2], venue[0]], [launch[0], venue[2]]),
            ("2026-01-16", "Launch venue and transport", [launch[0], venue[2]], [launch[0], venue[2]]),
            ("2026-01-18", "Where is the AV crew unloading?", [venue[0], venue[1], launch[0]], [venue[0], venue[1]]),
        ]:
            self.now = when
            m.write("use", question, looked_up=looked, helpful=helpful)
        self.now = START_DATE
        m.write("L1", "Prepare the March launch: confirm budget and guest transport.")

    # Snapshot ----------------------------------------------------------------
    def snapshot(self):
        store, m = self.store, self.memory
        labels, sources, states, notes = {}, [], [], []
        records = list(store.records())
        by_source = {}
        titles = {}
        for r in records:
            if r.kind == "source":
                titles[r.title] = titles.get(r.title, 0) + 1
        consolidated = {r for r, in store.db.execute("SELECT ref FROM consolidated")}
        for r in records:
            if r.kind == "passage":
                by_source.setdefault(r.source, []).append(r)
        for r in records:
            if r.kind == "source":
                # Revisions usually keep their title. Tell versions apart by date.
                labels[r.ref] = title = r.title if titles[r.title] == 1 else f"{r.title} ({r.date})"
                kids = sorted(by_source.get(r.ref, []), key=lambda x: x.start or 0)
                passages = []
                for i, x in enumerate(kids):
                    labels[x.ref] = f"{title} #{i}"
                    passages.append(dict(ref=x.ref, index=i, speaker=x.speaker, text=x.content[:600],
                                         current=store.is_current(x.ref), consolidated=x.ref in consolidated))
                sources.append(dict(ref=r.ref, title=r.title, date=r.date, media=r.media,
                                    fidelity=r.fidelity, topics=list(r.topics), people=list(r.people),
                                    replaces=r.replaces, current=store.is_current(r.ref),
                                    passages=passages))
            elif r.kind == "state":
                f = m._flags(r, "9999-12-31")  # wrappers pass straight through outside capture()
                labels[r.ref] = r.content if len(r.content) <= 48 else r.content[:47] + "…"
                states.append(dict(ref=r.ref, topic=r.topics[0], item=r.item, fact=r.fact,
                                   content=r.content, date=r.date, author=r.author,
                                   evidence=list(r.evidence), flags=list(f.flags)))
            elif r.kind == "note":
                labels[r.ref] = r.ref
                notes.append(dict(ref=r.ref, content=r.content[:400], date=r.date))
        sources.sort(key=lambda s: (s["date"] or "", s["title"]))
        states.sort(key=lambda s: (s["topic"].casefold(), s["item"].casefold(), s["fact"].casefold(),
                                   s["date"] or ""))

        policy = m._policy
        assoc = Associations(store, self.now, policy)
        uses = []
        for key, event in assoc.events.items():
            labels[key] = event["question"]
            uses.append(dict(ref=key, question=event["question"], date=event["date"],
                             looked_up=event["looked_up"], helpful=event["helpful"],
                             author=event.get("author"), weight=assoc.weights[key]))
        # All co-use pairs, including those still below the promotion threshold.
        proofs = {}
        for key, event in assoc.events.items():
            for pair in combinations(sorted(set(event["helpful"])), 2):
                proofs.setdefault(pair, []).append(key)
        edges = []
        for (a, b), keys in proofs.items():
            support = fsum(assoc.weights[k] for k in keys)
            edges.append(dict(a=a, b=b, support=support, uses=keys,
                              promoted=support >= policy.min_support))
        edges.sort(key=lambda e: -e["support"])
        clusters = []
        for c in assoc.clusters():
            labels[c.ref] = c.title
            clusters.append(dict(ref=c.ref, title=c.title, members=list(c.members), uses=list(c.uses),
                                 strength=c.strength, last=c.last_activated))
        l1 = store.get("L1")
        context, directory = m._context()
        audit = dict(store.db.execute("SELECT kind,count(*) FROM catalog GROUP BY kind"))
        audit["use"] = len(uses)
        return dict(now=self.now, policy=dict(min_support=policy.min_support,
                                              half_life_days=policy.half_life_days),
                    encoder=self.encoder_note, counts=audit, labels=labels, sources=sources,
                    states=states, notes=notes, uses=uses, edges=edges, clusters=clusters,
                    l1=dict(content=context.content, stored=l1.content if l1 else "",
                            evidence=list(context.evidence), flags=list(context.flags),
                            directory=list(directory)))

    # Operations --------------------------------------------------------------
    def run(self, op, params):
        before = self.snapshot()
        entry = dict(id=next(self.ids), op=op, params=params, now=self.now)
        handler = getattr(self, "op_" + op, None)
        if handler is None:
            raise ValueError(f"Unknown operation {op}")
        with self.tracer.capture(op) as root:
            try:
                entry["result"] = handler(**params)
                entry["ok"] = True
            except Exception as error:  # report every failure to the UI, as the agent would see it
                entry["ok"] = False
                entry["error"] = f"{type(error).__name__}: {error}"
                if not isinstance(error, (ValueError, KeyError, PermissionError, TypeError)):
                    entry["traceback"] = traceback.format_exc(limit=6)
        entry["trace"] = collapse(root)
        entry["ms"] = root["ms"]
        entry["touched"] = sorted(self.tracer.touched)
        entry["scores"] = self.ranking(entry) if op == "search" else []
        after = self.snapshot()
        entry["changes"] = diff(before, after)
        self.log.append(entry)
        del self.log[:-200]
        return entry, after

    def ranking(self, entry):
        returned = [h["record"]["ref"] for h in (entry.get("result") or {}).get("direct", [])]
        rows = []
        for s in self.tracer.scores:
            rows.append(dict(ref=s["ref"], parts=s["parts"], total=sum(s["parts"].values()),
                             lexical=s["lexical"], similarity=s["similarity"],
                             returned=s["ref"] in returned))
        rows.sort(key=lambda r: -r["total"])
        return rows

    def op_search(self, query, limit=5, kind=None, semantic=True, suggest=True, as_of=None, history=False):
        hits = self.memory.search(query, int(limit), kind=kind or None, semantic=semantic,
                                  suggest=suggest, as_of=as_of or None, history=history)
        return dict(direct=[h.public() for h in hits if not h.reason],
                    suggestion=next((h.public() for h in hits if h.reason), None))

    def op_read(self, ref="L1", as_of=None, history=False, offset=0):
        return self.memory.read(ref, as_of=as_of or None, history=history, offset=int(offset)).public()

    def op_use(self, question, looked_up=(), helpful=()):
        return dict(ref=self.memory.write("use", question, looked_up=list(looked_up), helpful=list(helpful)))

    def op_state(self, content, topic, item, fact, evidence=(), date=None):
        return dict(ref=self.memory.write("state", content, topic=topic, item=item, fact=fact,
                                          evidence=list(evidence), date=date or None))

    def op_focus(self, content, evidence=()):
        return dict(ref=self.memory.write("L1", content, evidence=list(evidence)))

    def op_ingest(self, content, title, date=None, topics=(), people=(), media="chat",
                  fidelity="verbatim", replaces=None):
        ref = self.store.ingest(content, title=title, date=date or self.now, media=media,
                                fidelity=fidelity, author="inspector", topics=list(topics),
                                people=list(people), replaces=replaces or None)
        return dict(source=ref, passages=self.store.evidence(ref))

    def op_clock(self, date=None, days=0):
        from datetime import date as Date, timedelta
        if date:
            Date.fromisoformat(date)
            self.now = date
        else:
            self.now = (Date.fromisoformat(self.now) + timedelta(days=int(days))).isoformat()
        return dict(now=self.now)

    def op_reset(self, mode="seed"):
        if self.args.db:
            raise PermissionError("Reset is disabled for an on-disk archive")
        if mode == "corpus" and not self.args.corpus:
            raise ValueError("Start the server with --corpus to load one")
        self.open(mode)
        self.log.clear()
        return dict(mode=mode, now=self.now)


# --------------------------------------------------------------------------- diffing

def diff(before, after):
    """Human-readable changes between two snapshots, each with the refs it concerns."""
    out = []
    name = {**before["labels"], **after["labels"]}

    def add(kind, text, refs):
        out.append(dict(kind=kind, text=text, refs=list(refs)))

    if before["now"] != after["now"]:
        add("clock", f"Clock {before['now']} → {after['now']}", [])
    old = {s["ref"]: s for s in before["sources"]}
    for s in after["sources"]:
        if s["ref"] not in old:
            add("added", f"L4 source '{s['title']}' with {len(s['passages'])} L3 passages",
                [s["ref"], *(p["ref"] for p in s["passages"])])
        elif old[s["ref"]]["current"] and not s["current"]:
            add("moved", f"Source '{s['title']}' ({s['date']}) and its passages became historical",
                [s["ref"], *(p["ref"] for p in s["passages"])])
    old_states = {s["ref"]: s for s in before["states"]}
    for s in after["states"]:
        prior = old_states.get(s["ref"])
        if prior is None:
            add("added", f"L2 fact [{s['topic']}] {s['item']} · {s['fact']}: “{s['content']}”"
                + (f" ({', '.join(s['flags'])})" if s["flags"] else ""), [s["ref"], *s["evidence"]])
        elif prior["flags"] != s["flags"]:
            add("moved", f"Fact {s['item']} · {s['fact']} flags {prior['flags'] or '[]'} → {s['flags'] or '[]'}",
                [s["ref"]])
    old_uses = {u["ref"] for u in before["uses"]}
    for u in after["uses"]:
        if u["ref"] not in old_uses:
            add("added", f"Use recorded: “{u['question']}” — {len(u['helpful'])} helpful of "
                f"{len(u['looked_up'])} opened", [u["ref"], *u["helpful"]])
    old_edges = {(e["a"], e["b"]): e for e in before["edges"]}
    new_edges = {(e["a"], e["b"]): e for e in after["edges"]}
    for key, e in new_edges.items():
        prior = old_edges.get(key)
        a, b = (name.get(r, r) for r in key)
        if prior is None:
            add("weight", f"New link {a} ↔ {b}: support {e['support']:.2f}"
                + (" — promoted" if e["promoted"] else f" (needs {after['policy']['min_support']})"), key)
        elif abs(prior["support"] - e["support"]) > 1e-9:
            change = ""
            if e["promoted"] != prior["promoted"]:
                change = " — promoted into L2" if e["promoted"] else " — fell below threshold"
            add("weight", f"Link {a} ↔ {b}: {prior['support']:.2f} → {e['support']:.2f}{change}", key)
    old_clusters = {c["ref"]: c for c in before["clusters"]}
    new_clusters = {c["ref"]: c for c in after["clusters"]}
    # Cluster IDs hash their membership, so a group that gains or loses a passage gets a new ID.
    # Match old and new groups by shared members to report growth, shrinkage and merges.
    accounted = set()
    for ref, c in new_clusters.items():
        if ref in old_clusters:
            accounted.add(ref)
            if abs(old_clusters[ref]["strength"] - c["strength"]) > 1e-9:
                add("weight", f"Cluster {c['title']}: strength {old_clusters[ref]['strength']:.2f} → "
                    f"{c['strength']:.2f}", [ref])
            continue
        members = set(c["members"])
        prior = [o for k, o in old_clusters.items() if k not in new_clusters and members & set(o["members"])]
        if not prior:
            add("added", f"Cluster formed: {c['title']} ({len(members)} passages, strength {c['strength']:.2f})",
                [ref, *c["members"]])
            continue
        accounted.update(o["ref"] for o in prior)
        was = set().union(*(o["members"] for o in prior))
        verb = "merged" if len(prior) > 1 else "grew" if members > was else "shrank" if members < was else "changed"
        add("moved", f"Cluster {verb}: {c['title']} {' + '.join(str(len(o['members'])) for o in prior)} → "
            f"{len(members)} passages, strength {sum(o['strength'] for o in prior):.2f} → {c['strength']:.2f}",
            [ref, *sorted(members ^ was)])
    for ref, c in old_clusters.items():
        if ref not in new_clusters and ref not in accounted:
            add("removed", f"Cluster dissolved: {c['title']} ({len(c['members'])} passages)", [ref, *c["members"]])
    if before["l1"]["stored"] != after["l1"]["stored"]:
        add("moved", "L1 focus replaced", ["L1"])
    gone = set(before["l1"]["directory"]) - set(after["l1"]["directory"])
    came = set(after["l1"]["directory"]) - set(before["l1"]["directory"])
    if gone or came:
        add("moved", f"L1 directory: +{len(came)} / −{len(gone)} lines", ["L1"])
    return out


# --------------------------------------------------------------------------- HTTP

class Hub:
    def __init__(self):
        self.clients = set()
        self.lock = threading.Lock()

    def subscribe(self):
        q = queue.Queue(maxsize=50)
        with self.lock:
            self.clients.add(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            self.clients.discard(q)

    def publish(self, message):
        data = json.dumps(message, default=str)
        with self.lock:
            for q in list(self.clients):
                try:
                    q.put_nowait(data)
                except queue.Full:
                    self.clients.discard(q)


def make_handler(lab, worker, hub, port):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    types = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, code, body, kind="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def guard(self):
            # Refuse DNS-rebinding hosts. Cross-site JSON posts fail the CORS preflight.
            if self.headers.get("Host") not in allowed_hosts:
                self.send(403, {"error": "forbidden host"})
                return False
            return True

        def do_GET(self):
            if not self.guard():
                return
            path = self.path.split("?")[0]
            if path == "/api/state":
                snap = worker.submit(lab.snapshot).result()
                return self.send(200, dict(snapshot=snap, log=lab.log[-60:]))
            if path == "/api/events":
                return self.stream()
            name = "index.html" if path == "/" else path.lstrip("/")
            file = (STATIC / name).resolve()
            if STATIC not in file.parents or not file.is_file():
                return self.send(404, {"error": "not found"})
            self.send(200, file.read_bytes(), types.get(file.suffix, "application/octet-stream"))

        def do_POST(self):
            if not self.guard():
                return
            if self.path != "/api/op" or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self.send(400, {"error": "expected JSON at /api/op"})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                op, params = body["op"], body.get("params") or {}
                if not isinstance(params, dict):
                    raise ValueError("params must be an object")
            except (ValueError, KeyError) as error:
                return self.send(400, {"error": str(error)})
            try:
                entry, snap = worker.submit(lab.run, op, params).result()
            except Exception as error:
                return self.send(400, {"error": f"{type(error).__name__}: {error}"})
            message = dict(type="op", entry=entry, snapshot=snap)
            hub.publish(message)
            self.send(200, message)

        def stream(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            q = hub.subscribe()
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while True:
                    try:
                        data = q.get(timeout=15)
                        self.wfile.write(f"data: {data}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                hub.unsubscribe(q)

    return Handler


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--empty", action="store_true", help="Start with an empty in-memory archive")
    p.add_argument("--corpus", type=Path, help="Load a JSONL corpus (benchmark fixture format)")
    p.add_argument("--db", type=Path, help="Inspect an existing archive file. Writes are real.")
    p.add_argument("--model-dir", type=Path, help="MiniLM folder (defaults: local/models, .models)")
    p.add_argument("--lexical", action="store_true", help="Skip the embedding model")
    args = p.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")
    if args.db and not args.db.is_file():
        p.error("--db expects an existing archive")

    lab = Lab(args)
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="archive")
    mode = "empty" if args.empty or args.db else "corpus" if args.corpus else "seed"

    def setup():
        lab.load_encoder()
        lab.open(mode)

    worker.submit(setup).result()
    hub = Hub()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(lab, worker, hub, args.port))
    server.daemon_threads = True
    print(f"Adenosine live inspector: http://127.0.0.1:{args.port}  ({mode}; {lab.encoder_note})")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        worker.shutdown(wait=False)


if __name__ == "__main__":
    main()
