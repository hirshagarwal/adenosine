"""Local Lighthouse simulation with a disposable archive by default.

    python visualization/live.py                       # two synthetic chats
    python visualization/live.py --conversations local/conversations.json
    python visualization/live.py --db local/archives/test.db

Loopback only. No authentication. Use a test copy of any persistent archive.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import wraps
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
import inspect
import io
import json
from pathlib import Path
import queue
import sys
import threading
from time import perf_counter
from urllib.parse import parse_qs
from uuid import uuid4

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))

from adenosine import FetchResult, Memory, MiniLM, Page, Record, SQLiteStore  # noqa: E402
from adenosine.associations import Associations, Cluster  # noqa: E402
from adenosine.conversations import import_conversations  # noqa: E402
from adenosine.records import day, today  # noqa: E402
from adenosine.stores import decode  # noqa: E402

STATIC = HERE / "live"
LOGO = ROOT / "logo"
BRAND_FILES = {
    "/adenosine-mark.svg": LOGO / "adenosine-mark.svg",
    "/adenosine-icon.svg": LOGO / "adenosine-icon.svg",
}
DEMO = HERE / "sample-conversations.json"
SOURCE_PAGE = 10
PASSAGE_PAGE = 12
START_DATE = "2026-01-20"


def record_label(record):
    if record.kind == "passage":
        return f"{record.title} #{record.ref.rsplit(':', 1)[-1]}"
    return record.title


# --------------------------------------------------------------------------- tracing

def short(value, depth=0):
    """A compact, JSON-safe description of an argument or result."""
    if isinstance(value, Record):
        return f"{value.kind} {value.ref}"
    if isinstance(value, Page):
        return f"page {value.record.ref}" + (f" ({value.reason})" if value.reason else "")
    if isinstance(value, FetchResult):
        return dict(hits=len(value.hits), tokens=value.tokens, token_budget=value.token_budget,
                    fetch_id=value.fetch_id)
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


class Tracer:
    """Records nested calls, their timing, SQL statements and search scores."""

    def __init__(self):
        self.active = False
        self.stack = []
        self.scores = []

    @contextmanager
    def capture(self, name):
        root = dict(name=name, layer="op", calls=1, ms=0.0, sql=[], children=[])
        self.active, self.stack, self.scores = True, [root], []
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
            start = perf_counter()
            try:
                result = fn(*args, **kwargs)
                # Drain generators inside the span so their queries are attributed here.
                if inspect.isgenerator(result):
                    result = list(result)
                    span["result"] = short(result)
                    result = iter(result)
                else:
                    span["result"] = short(result)
                    if name == "_associations":
                        tracer.instrument_associations(result)
                    elif name == "_score_parts":
                        tracer.scores.append(dict(ref=args[2].ref, date=args[2].date or "",
                                                  title=record_label(args[2]), parts=result,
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
        for name in ("clusters", "related", "pairs"):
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
        self.encoder_note = "Keyword search"
        self.now = START_DATE
        self.log = []
        self.ids = count(1)
        self.store = None
        self.memory = None
        self.tracer = Tracer()

    # Setup -----------------------------------------------------------------
    def load_encoder(self):
        if self.args.lexical or not self.args.model_dir:
            return
        self.encoder = MiniLM(self.args.model_dir)
        self.encoder_note = "MiniLM + keywords"
        for name in ("encode", "similarities"):
            self.tracer.wrap(self.encoder, name, "encoder")

    def open(self, mode):
        if self.store is not None:
            self.store.close()
        self.mode = "database" if self.args.db else mode
        self.now = START_DATE if mode in ("seed", "corpus") else today()
        self.import_report = None
        self.archive_id = uuid4().hex
        self.log.clear()
        self.store = SQLiteStore(self.args.db or ":memory:", self.encoder)
        self.memory = Memory(self.store, author="inspector", clock=lambda: self.now)
        if mode == "seed":
            self.seed()
        elif mode == "corpus":
            self.load_corpus(self.args.corpus)
        elif mode == "demo":
            with DEMO.open(encoding="utf-8") as stream:
                self.import_chats(stream)
        self.instrument()

    def instrument(self):
        t = self.tracer
        self.store.db.set_trace_callback(t.on_sql)
        for name in ("read", "expand", "write", "fetch", "search", "record_retrieval", "clusters",
                     "_associations", "_flags", "_context", "_rank", "_intent", "_pack",
                     "_layer_two", "_topic_view", "_suggest", "_cluster_search", "_record_use",
                     "_score_parts", "_get"):
            t.wrap(self.memory, name, "memory")
        for name in ("get", "put", "ingest", "evidence", "remember", "uses", "_remember_retrieval",
                     "_remember_fetch", "_remember_expansion", "is_current",
                     "states_on", "conflict", "states", "candidates", "_save", "_embed", "_index"):
            t.wrap(self.store, name, "store")

    def import_chats(self, stream):
        """Use the CLI's streaming importer. Never put raw exports into the operation log."""
        self.import_report = None
        try:
            self.import_report = import_conversations(self.store, stream)
            return self.import_report
        finally:
            # Even a malformed array may already have committed complete chats.
            latest, = self.store.db.execute(
                "SELECT max(day) FROM catalog WHERE kind='source' AND privacy IS NULL").fetchone()
            self.now = max(self.now, latest or self.now)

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

    # Browse a bounded window of public evidence, including on a large disk archive.
    def passages(self, source, offset=0, limit=PASSAGE_PAGE):
        rows = self.store.db.execute("""
            SELECT m.data, d.ref IS NOT NULL
            FROM catalog c JOIN memory m ON m.ref=c.ref
            LEFT JOIN consolidated d ON d.ref=c.ref
            WHERE c.parent=? AND c.privacy IS NULL
            ORDER BY c.rowid LIMIT ? OFFSET ?""", (source, limit, offset))
        result = []
        for i, (data, done) in enumerate(rows, offset):
            p = decode(data)
            result.append(dict(ref=p.ref, index=i, speaker=p.speaker, text=p.content[:320],
                               exchange=bool(p.turns),
                               start=p.start, end=p.end, consolidated=bool(done)))
        return result

    def sources(self, offset=0):
        rows = self.store.db.execute("""
            SELECT m.data, (SELECT count(*) FROM catalog p WHERE p.parent=c.ref AND p.privacy IS NULL)
            FROM catalog c JOIN memory m ON m.ref=c.ref
            WHERE c.kind='source' AND c.privacy IS NULL
            ORDER BY c.rowid DESC LIMIT ? OFFSET ?""", (SOURCE_PAGE, offset))
        sources = []
        for data, size in rows:
            r = decode(data)
            sources.append(dict(ref=r.ref, title=r.title, date=r.date, media=r.media,
                                origin=r.origin, fidelity=r.fidelity, topics=r.topics,
                                replaces=r.replaces, current=self.store.is_current(r.ref),
                                size=size, passages=self.passages(r.ref, limit=3)))
        return sources

    def snapshot(self):
        store, m = self.store, self.memory
        counts = dict(store.db.execute(
            "SELECT kind,count(*) FROM catalog WHERE privacy IS NULL GROUP BY kind"))
        sources = self.sources()
        labels = {}
        for src in sources:
            labels[src["ref"]] = src["title"]
            for p in src["passages"]:
                labels[p["ref"]] = f"{src['title']} #{p['index']}"
        states = []
        for r in store.states(None, history=True):
            labels[r.ref] = short(r.content)
            states.append(dict(ref=r.ref, topic=r.topics[0], item=r.item, fact=r.fact,
                               content=r.content, date=r.date, author=r.author,
                               evidence=r.evidence, flags=m._flags(r, "9999-12-31").flags))

        assoc = m._associations()
        policy = assoc.policy
        uses = []
        for key, event in assoc.events.items():
            labels[key] = event["question"]
            uses.append(dict(ref=key, weight=assoc.weights[key], **event))
        counts["use"] = len(uses)
        counts["retrieval"] = len(assoc.turns)
        clusters = []
        members = set()
        for c in assoc.clusters():
            labels[c.ref] = c.title
            members.update(c.members)
            clusters.append(dict(ref=c.ref, title=c.title, members=list(c.members), uses=c.uses, retrievals=c.retrievals,
                                 strength=c.strength, last=c.last_activated))
        edges = {}
        for pair, support, keys in assoc.pairs(include_weak=True):
            a, b = pair
            # Above-threshold links to facts or obsolete passages do not form L2 groups.
            strong = support >= policy.min_support
            edges[pair] = dict(a=a, b=b, support=support, uses=keys, strong=strong,
                               promoted=strong and a in members and b in members)
        for pair, support, turns in assoc.retrieval_pairs(include_weak=True):
            a, b = pair
            edge = edges.setdefault(pair, dict(a=a, b=b, support=0, uses=[], strong=False, promoted=False))
            strong = support >= policy.retrieval_min_support
            edge["automatic"] = dict(support=support, turns=turns, strong=strong,
                                     grouped=strong and a in members and b in members)
        edges = sorted(edges.values(), key=lambda e: -max(e["support"], e.get("automatic", {}).get("support", 0)))
        l1 = store.get("L1")
        context = m.read("L1")
        # Resolve citations outside the preview window without scanning the archive.
        refs = {ref for u in uses for ref in u["looked_up"]}
        refs.update(ref for e in edges for ref in (e["a"], e["b"]))
        refs.update(ref for s in states for ref in s["evidence"])
        refs.update(context.record.evidence)
        for ref in refs - labels.keys():
            r = store.get(ref)
            if r and not r.private_topic and r.title:
                labels[ref] = record_label(r)
        return dict(now=self.now, mode=self.mode, persistent=bool(self.args.db), archiveId=self.archive_id,
                    fetchSupported=True,
                    imported=self.import_report, sourcePage=SOURCE_PAGE,
                    policy=dict(min_support=policy.min_support, half_life_days=policy.half_life_days,
                                retrieval_min_support=policy.retrieval_min_support),
                    encoder=self.encoder_note, semantic=self.encoder is not None,
                    counts=counts, labels=labels, sources=sources,
                    states=states, uses=uses, edges=edges, clusters=clusters,
                    l1=dict(content=context.record.content, stored=l1.content if l1 else "",
                            evidence=context.record.evidence, flags=context.record.flags,
                            directory=context.directory))

    # Operations --------------------------------------------------------------
    def run(self, op, params, *, stream=None):
        handler = getattr(self, "op_" + op, None)
        if handler is None and op != "conversations":
            raise ValueError(f"Unknown operation {op}")
        read_only = op in ("read", "expand") or (op in ("fetch", "search") and not params.get("conversation_id"))
        before = None if read_only else self.snapshot()
        entry = dict(id=next(self.ids), op=op, params=params, now=self.now)
        # Bulk operations can issue millions of SQL statements. Keep just the report.
        bulk = op in ("conversations", "reset")
        with self.tracer.capture(op) as root:
            self.tracer.active = not bulk
            try:
                if op == "conversations":
                    if stream is None or params:
                        raise ValueError("Send a JSON array to /api/conversations")
                    entry["result"] = self.import_chats(stream)
                    self.mode = "database" if self.args.db else "conversations"
                else:
                    entry["result"] = handler(**params)
                entry["ok"] = True
            except Exception as error:
                entry["ok"] = False
                entry["error"] = f"{type(error).__name__}: {error}"
        entry["trace"] = collapse(root)
        entry["ms"] = root["ms"]
        entry["scores"] = self.ranking(entry) if op in ("fetch", "search") else []
        after = self.snapshot()
        entry["changes"] = diff(before, after) if before else []
        self.log.append(entry)
        del self.log[:-60]
        return entry, after

    def ranking(self, entry):
        key = "hits" if entry["op"] == "fetch" else "direct"
        returned = {h["record"]["ref"] for h in (entry.get("result") or {}).get(key, [])}
        rows = [dict(s, total=sum(s["parts"].values()), returned=s["ref"] in returned)
                for s in self.tracer.scores]
        rows.sort(key=lambda r: r["ref"])
        rows.sort(key=lambda r: (r["total"], r["date"]), reverse=True)
        return rows

    def op_fetch(self, query, limit=5, token_budget=2000, semantic=True, associations=True, intent=True,
                 archive_id=None, conversation_id=None, turn_id=None, prompt=None, fetch_id=None):
        self.check_archive(archive_id)
        return self.memory.fetch(query, limit, token_budget=token_budget, semantic=semantic,
                                 associations=associations, intent=intent, conversation_id=conversation_id,
                                 turn_id=turn_id, prompt=prompt, fetch_id=fetch_id).public()

    def check_archive(self, archive_id):
        if archive_id is not None and archive_id != self.archive_id:
            raise ValueError("The archive was reset. Run the query again in the new conversation.")

    def op_search(self, query, limit=5, kind=None, semantic=True, suggest=True, as_of=None, history=False,
                  archive_id=None, conversation_id=None, turn_id=None):
        self.check_archive(archive_id)
        if (conversation_id is None) != (turn_id is None):
            raise ValueError("Learning requires both a conversation and a turn ID")
        hits = self.memory.search(query, int(limit), kind=kind or None, semantic=semantic,
                                  suggest=suggest, as_of=as_of or None, history=history,
                                  conversation_id=conversation_id, turn_id=turn_id)
        return dict(direct=[h.public() for h in hits if not h.reason],
                    suggestion=next((h.public() for h in hits if h.reason), None))

    def op_read(self, ref="L1", as_of=None, history=False, offset=0):
        return self.memory.read(ref, as_of=as_of or None, history=history, offset=int(offset)).public()

    def op_expand(self, exchange_id, fetch_id=None, archive_id=None):
        self.check_archive(archive_id)
        return [result.public() for result in self.memory.expand(exchange_id, fetch_id=fetch_id)]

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
            self.now = day(date)
        else:
            self.now = (Date.fromisoformat(self.now) + timedelta(days=int(days))).isoformat()
        return dict(now=self.now)

    def op_reset(self, mode="demo"):
        if mode not in ("empty", "demo", "seed", "corpus"):
            raise ValueError("Unknown reset mode")
        if self.args.db:
            raise PermissionError("Reset is disabled for an on-disk archive")
        if mode == "corpus" and not self.args.corpus:
            raise ValueError("Start the server with --corpus to load one")
        self.open(mode)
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
    added = after["counts"].get("source", 0) - before["counts"].get("source", 0)
    if added > SOURCE_PAGE:
        passages = after["counts"].get("passage", 0) - before["counts"].get("passage", 0)
        add("added", f"{added} L4 sources and {passages} L3 passages. Showing the latest {SOURCE_PAGE}.", [])
    old = {s["ref"]: s for s in before["sources"]}
    for s in after["sources"]:
        if s["ref"] not in old:
            add("added", f"L4 source '{s['title']}' with {s['size']} L3 passages",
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
    captured = after["counts"]["retrieval"] - before["counts"]["retrieval"]
    if captured > 0 and before["archiveId"] == after["archiveId"] and before["now"] == after["now"]:
        add("added", "Retrieval turn captured for cross-turn learning", [])
    old_edges = {(e["a"], e["b"]): e for e in before["edges"]}
    new_edges = {(e["a"], e["b"]): e for e in after["edges"]}
    for key, e in new_edges.items():
        prior = old_edges.get(key)
        a, b = (name.get(r, r) for r in key)
        if e["uses"] and (prior is None or not prior["uses"]):
            add("weight", f"New link {a} ↔ {b}: support {e['support']:.2f}"
                + (" — promoted" if e["promoted"] else " — outside L2" if e["strong"]
                   else f" (needs {after['policy']['min_support']})"), key)
        elif prior and (prior["promoted"] != e["promoted"] or abs(prior["support"] - e["support"]) > 1e-9):
            change = ""
            if e["promoted"] != prior["promoted"]:
                change = (" — promoted into L2" if e["promoted"] else
                          " — no longer eligible" if e["strong"] else " — fell below threshold")
            add("weight", f"Link {a} ↔ {b}: {prior['support']:.2f} → {e['support']:.2f}{change}", key)
        automatic = e.get("automatic")
        old_auto = prior.get("automatic") if prior else None
        if automatic and automatic != old_auto:
            start = f"{old_auto['support']:.2f} → " if old_auto else ""
            status = "in group" if automatic["grouped"] else "outside groups" if automatic["strong"] else "forming"
            add("weight", f"Automatic link {a} ↔ {b}: support {start}{automatic['support']:.3f} ({status})", key)
    for key, e in old_edges.items():
        if e.get("automatic") and not new_edges.get(key, {}).get("automatic"):
            add("removed", f"Automatic link {name.get(key[0], key[0])} ↔ {name.get(key[1], key[1])} expired", key)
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
    if (before["l1"]["stored"], before["l1"]["evidence"]) != (after["l1"]["stored"], after["l1"]["evidence"]):
        add("moved", "L1 focus replaced", ["L1"])
    gone = set(before["l1"]["directory"]) - set(after["l1"]["directory"])
    came = set(after["l1"]["directory"]) - set(before["l1"]["directory"])
    if gone or came:
        add("moved", f"L1 directory: +{len(came)} / −{len(gone)} lines", ["L1"])
    return out


# --------------------------------------------------------------------------- HTTP

class Upload(io.RawIOBase):
    """Let the streaming JSON decoder see EOF at Content-Length, not socket close."""
    def __init__(self, reader, length):
        self.reader = reader
        self.remaining = length

    def readable(self):
        return True

    def readinto(self, buffer):
        if not self.remaining:
            return 0
        n = self.reader.readinto(memoryview(buffer)[:self.remaining])
        if not n:
            raise ValueError("Incomplete upload")
        self.remaining -= n
        return n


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
                    # Drop old updates. Signal a reconnect to fetch a consistent snapshot.
                    self.clients.discard(q)
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                    q.put_nowait(None)


class LocalServer(ThreadingHTTPServer):
    # SO_REUSEADDR can let two processes share a live port on Windows.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, port, lab, worker):
        super().__init__(("127.0.0.1", port), None)
        self.RequestHandlerClass = make_handler(lab, worker, Hub(), self.server_port)


def make_handler(lab, worker, hub, port):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    types = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}

    def execute(op, params, stream=None):
        entry, snap = lab.run(op, params, stream=stream)
        message = dict(type="op", entry=entry, snapshot=snap)
        hub.publish(message)
        return message

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, code, body, kind="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
            self.end_headers()
            try:
                self.wfile.write(data)
            except ConnectionError:
                pass  # A tab closed while the worker was finishing its request.

        def guard(self):
            # Refuse DNS-rebinding hosts. Cross-site JSON posts fail the CORS preflight.
            if self.headers.get("Host") not in allowed_hosts:
                self.send(403, {"error": "forbidden host"})
                return False
            return True

        def do_GET(self):
            if not self.guard():
                return
            path, _, query = self.path.partition("?")
            if path == "/favicon.ico":
                return self.send(204, b"")
            if path in BRAND_FILES and BRAND_FILES[path].is_file():
                return self.send(200, BRAND_FILES[path].read_bytes(), types[".svg"])
            if path == "/api/state":
                state = worker.submit(lambda: dict(snapshot=lab.snapshot(), log=lab.log.copy()))
                return self.send(200, state.result())
            if path in ("/api/sources", "/api/passages"):
                args = parse_qs(query)
                try:
                    offset = int(args.get("offset", ["0"])[0])
                    if not 0 <= offset < 2**63:
                        raise ValueError("Expected a nonnegative offset")
                    if path == "/api/sources":
                        rows = worker.submit(lab.sources, offset)
                    else:
                        rows = worker.submit(lab.passages, args["source"][0], offset)
                    return self.send(200, rows.result())
                except (KeyError, ValueError) as error:
                    return self.send(400, {"error": str(error)})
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
            if self.path not in ("/api/op", "/api/conversations") or self.headers.get_content_type() != "application/json":
                return self.send(400, {"error": "Expected JSON at /api/op or /api/conversations"})
            try:
                length = int(self.headers.get("Content-Length", 0))
                if length <= 0:
                    raise ValueError("Expected a nonempty body")
                self.connection.settimeout(30)
                if self.path == "/api/conversations":
                    raw = Upload(self.rfile, length)
                    with io.TextIOWrapper(io.BufferedReader(raw), encoding="utf-8-sig") as stream:
                        message = worker.submit(execute, "conversations", {}, stream).result()
                else:
                    if length > 2**20:
                        raise ValueError("Use /api/conversations for large exports")
                    body = json.loads(self.rfile.read(length))
                    op, params = body["op"], body.get("params", {})
                    if not isinstance(op, str) or not isinstance(params, dict):
                        raise ValueError("Expected an operation name and parameters")
                    message = worker.submit(execute, op, params).result()
            except Exception as error:
                return self.send(400, {"error": f"{type(error).__name__}: {error}"})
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
                        if data is None:
                            return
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
    data = p.add_mutually_exclusive_group()
    data.add_argument("--empty", action="store_true", help="Start with an empty in-memory archive")
    data.add_argument("--seed", action="store_true", help="Start with synthetic facts, focus and feedback")
    data.add_argument("--conversations", type=Path, help="Import a Claude conversations.json export in memory")
    data.add_argument("--corpus", type=Path, help="Load a JSONL corpus (benchmark fixture format)")
    data.add_argument("--db", type=Path, help="Inspect an existing archive file. Writes are real.")
    model = p.add_mutually_exclusive_group()
    model.add_argument("--model-dir", type=Path, help="Opt in to MiniLM with a local model folder")
    model.add_argument("--lexical", action="store_true", help="Use keyword search (default)")
    args = p.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")
    if args.db and not args.db.is_file():
        p.error("--db expects an existing archive")

    lab = Lab(args)
    worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="archive")
    mode = "seed" if args.seed else "corpus" if args.corpus else "demo"
    if args.empty or args.db or args.conversations:
        mode = "empty"

    def setup():
        lab.load_encoder()
        lab.open(mode)
        if args.conversations:
            with args.conversations.open(encoding="utf-8-sig") as stream:
                entry, _ = lab.run("conversations", {}, stream=stream)
            if not entry["ok"]:
                raise ValueError(entry["error"])
        if lab.import_report:
            print(json.dumps(lab.import_report))

    try:
        with LocalServer(args.port, lab, worker) as server:
            worker.submit(setup).result()
            print(f"Adenosine live inspector: http://127.0.0.1:{server.server_port}  ({lab.mode}; {lab.encoder_note})")
            print("Press Ctrl+C to stop.")
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, ImportError) as error:
        p.error(str(error))
    finally:
        if lab.store is not None:
            worker.submit(lab.store.close).result()
        worker.shutdown()


if __name__ == "__main__":
    main()
