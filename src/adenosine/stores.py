"""Local archive. Rebuild indexes without touching memory, usage or consolidation progress."""
from collections import Counter
import calendar
from contextlib import nullcontext
from dataclasses import replace
from heapq import nlargest
import json
from pathlib import Path
import sqlite3

from .records import ExternalReference, ExternalSource, ExternalUnit, Record, day, identifier, label, passages, strings
from .semantics import MiniLM

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory(ref TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS usage(ref TEXT PRIMARY KEY, day TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS retrievals(
    seq INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, conversation_id TEXT NOT NULL,
    turn_id TEXT NOT NULL, position INTEGER NOT NULL, timestamp TEXT NOT NULL,
    prompt TEXT NOT NULL, direct TEXT NOT NULL,
    UNIQUE(conversation_id, turn_id), UNIQUE(conversation_id, position));
CREATE TABLE IF NOT EXISTS fetches(
    seq INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, retrieval TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS by_turn ON fetches(retrieval);
CREATE TABLE IF NOT EXISTS consolidated(ref TEXT PRIMARY KEY);
CREATE INDEX IF NOT EXISTS by_day ON usage(day DESC);
CREATE TABLE IF NOT EXISTS catalog(
    ref TEXT PRIMARY KEY, kind TEXT, day TEXT, privacy TEXT, identity TEXT,
    parent TEXT, replaces TEXT, topic TEXT);
CREATE INDEX IF NOT EXISTS facts ON catalog(identity,day);
CREATE INDEX IF NOT EXISTS children ON catalog(parent);
CREATE INDEX IF NOT EXISTS versions ON catalog(replaces);
CREATE INDEX IF NOT EXISTS topics ON catalog(kind,topic,day);
CREATE TABLE IF NOT EXISTS dependencies(owner TEXT, target TEXT, PRIMARY KEY(owner,target));
CREATE INDEX IF NOT EXISTS reverse_links ON dependencies(target);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(
    ref UNINDEXED, metadata, body, tokenize='unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS word_rows(ref TEXT PRIMARY KEY, word_rowid INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS vectors(ref TEXT PRIMARY KEY, model TEXT, value BLOB);
CREATE TABLE IF NOT EXISTS external_sources(
    ref TEXT PRIMARY KEY, provider TEXT NOT NULL, source_type TEXT NOT NULL,
    source_id TEXT NOT NULL, scope TEXT NOT NULL, revision TEXT NOT NULL,
    UNIQUE(provider, source_type, source_id, scope));
CREATE TABLE IF NOT EXISTS external_units(
    source TEXT NOT NULL, unit_key TEXT NOT NULL, ref TEXT NOT NULL UNIQUE, position INTEGER NOT NULL,
    PRIMARY KEY(source, unit_key));
CREATE INDEX IF NOT EXISTS external_order ON external_units(source, position);
CREATE TABLE IF NOT EXISTS retired_external(ref TEXT PRIMARY KEY, source TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS retired_source ON retired_external(source);
"""


def decode(data):
    return Record(**json.loads(data))


def _external_revision(record, revision):
    if revision is not None and record.external.revision != revision:
        return replace(record, external=replace(record.external, revision=revision))
    return record


def metadata(record):
    fields = [record.ref, record.title, record.item, record.fact, record.speaker,
              *record.people, *record.topics, record.date or "", record.media]
    if record.date and len(record.date) >= 7 and record.date[5:7].isdigit():
        month = int(record.date[5:7])
        if 1 <= month <= 12:
            fields.extend([calendar.month_name[month], calendar.month_abbr[month]])
    return " ".join(filter(None, fields))


class SQLiteStore:
    """One dedicated Adenosine database. Keep the connection on its owning thread."""
    def __init__(self, path, encoder=None):
        self.encoder = encoder
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA secure_delete=ON")
        tables = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        existed = {"words", "catalog", "dependencies"} <= tables
        self.db.executescript(SCHEMA)
        if not existed:
            self.rebuild()
        else:
            with self.db:
                if "word_rows" not in tables:
                    self.db.execute("INSERT OR IGNORE INTO word_rows SELECT ref, rowid FROM words")
                self._embed()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        self.db.close()

    def get(self, ref):
        row = self.db.execute("""
            SELECT m.data, s.revision FROM memory m
            LEFT JOIN external_units u ON m.ref=u.ref
            LEFT JOIN external_sources s ON u.source=s.ref
            WHERE m.ref=?""", (ref,)).fetchone()
        return _external_revision(decode(row[0]), row[1]) if row else None

    def records(self):
        for data, revision in self.db.execute("""
                SELECT m.data, s.revision FROM memory m
                LEFT JOIN external_units u ON m.ref=u.ref
                LEFT JOIN external_sources s ON u.source=s.ref ORDER BY m.ref"""):
            yield _external_revision(decode(data), revision)

    def _index(self, r):
        self.db.execute("INSERT INTO catalog VALUES(?,?,?,?,?,?,?,?)",
                        (r.ref, r.kind, r.date or "", r.private_topic, r.identity,
                         r.source if r.kind == "passage" else None, r.replaces,
                         r.topics[0] if r.topics else None))
        self.db.executemany("INSERT OR IGNORE INTO dependencies VALUES(?,?)",
                            [(r.ref, ref) for ref in r.evidence])
        if r.kind == "context":
            return
        # Registered sources have their text indexed exactly once, in L3.
        body = "" if r.kind == "source" and r.ref.startswith("src:") else r.content
        rowid = self.db.execute("INSERT INTO words VALUES(?,?,?)", (r.ref, metadata(r), body)).lastrowid
        self.db.execute("INSERT INTO word_rows VALUES(?,?)", (r.ref, rowid))

    def _embed(self, pending=None):
        if self.encoder is None:
            return
        if pending is None:
            pending = (decode(data) for data, in self.db.execute("""
                SELECT m.data FROM memory m JOIN catalog c ON m.ref=c.ref
                LEFT JOIN vectors v ON v.ref=m.ref
                WHERE c.kind<>'context' AND (v.ref IS NULL OR v.model<>?)""", (self.encoder.name,)))
        from itertools import islice
        pending = iter(pending)
        while rows := list(islice(pending, 32)):
            # Names and dates belong in FTS. Keep random IDs out of sentence vectors.
            texts = []
            for r in rows:
                body = "" if r.kind == "source" and r.ref.startswith("src:") else r.content
                texts.append(" ".join(filter(None, [r.title, r.item, r.fact, body, *r.topics, *r.people])))
            if isinstance(self.encoder, MiniLM):
                exchanges = [i for i, record in enumerate(rows) if record.turns]
                vectors = self.encoder.encode(texts, exchanges=exchanges)
            else:
                vectors = self.encoder.encode(texts)
            self.db.executemany("INSERT OR REPLACE INTO vectors VALUES(?,?,?)",
                                [(r.ref, self.encoder.name, v)
                                 for r, v in zip(rows, vectors, strict=True)])

    def rebuild(self, *, vectors_only=False):
        """The old index remains intact if the new encoder fails."""
        with self.db:
            self._reindex(vectors_only)

    def _reindex(self, vectors_only):
        self.db.execute("DELETE FROM vectors")
        if not vectors_only:
            self.db.execute("DELETE FROM catalog")
            self.db.execute("DELETE FROM dependencies")
            self.db.execute("DELETE FROM words")
            self.db.execute("DELETE FROM word_rows")
            for r in self.records():
                self._index(r)
        self._embed()

    def _save(self, r):
        old = self.get(r.ref)
        if old:
            if old.kind not in ("note", "context") or old.kind != r.kind or old.private_topic != r.private_topic:
                raise ValueError("Immutable record. Register a new source version instead.")
            self.db.execute("DELETE FROM catalog WHERE ref=?", (r.ref,))
            self.db.execute("DELETE FROM dependencies WHERE owner=?", (r.ref,))
            if old.kind != "context":
                self.db.execute("DELETE FROM words WHERE rowid=(SELECT word_rowid FROM word_rows WHERE ref=?)",
                                (r.ref,))
                self.db.execute("DELETE FROM word_rows WHERE ref=?", (r.ref,))
                self.db.execute("DELETE FROM vectors WHERE ref=?", (r.ref,))
        self.db.execute("INSERT OR REPLACE INTO memory VALUES (?,?)", (r.ref, r.dump()))
        self._index(r)

    def put(self, record):
        if record.external is not None:
            raise ValueError("Use index_external to register host-owned records")
        # A consolidation transaction owns all state writes for one passage.
        with nullcontext() if self.db.in_transaction else self.db:
            self._save(record)
            if record.kind != "context":
                self._embed([record])

    def ingest(self, content, *, title, date, media, fidelity, author, origin="",
               people=(), topics=(), private_topic=None, replaces=None, turns=None):
        """Trusted capture only. Store an immutable snapshot, even for a mutable file."""
        if not isinstance(content, str) or not content.strip():
            raise ValueError("A source needs text")
        if fidelity not in ("verbatim", "summary", "model"):
            raise ValueError("Specify verbatim, summary or model")
        if replaces is not None:
            old = self.get(replaces)
            if (not old or old.kind != "source" or old.external or old.private_topic != private_topic
                    or (old.date and day(date) < old.date)):
                raise ValueError("Expected a prior source in the same scope")
        ref = identifier("src")
        source = Record(ref, content, "source", date=day(date), private_topic=private_topic,
                        title=label(title, 240), media=label(media), author=label(author),
                        origin=label(origin, 600) if origin else ref, fidelity=fidelity,
                        people=strings(people), topics=strings(topics), replaces=replaces)
        with self.db:
            rows = [source, *passages(source, turns=turns)]
            for row in rows:
                self._save(row)
            self._embed(rows)
        return ref

    def _external_source(self, source, private_topic):
        if not isinstance(source, ExternalSource):
            raise TypeError("Expected an external source")
        return self.db.execute("""
            SELECT ref, revision FROM external_sources
            WHERE provider=? AND source_type=? AND source_id=? AND scope=?""",
            (source.provider, source.source_type, source.source_id, private_topic or "")).fetchone()

    def _external_unit(self, source, key):
        row = self.db.execute("SELECT ref FROM external_units WHERE source=? AND unit_key=?",
                              (source, key)).fetchone()
        return self.get(row[0]) if row else None

    def index_external(self, source, revision, units, *, title, date, author, fidelity,
                       private_topic=None, media=None, people=(), topics=(), replace=False,
                       removed=(), expected_revision=None):
        """Index host-owned units. A full manifest replaces missing keys and sets order."""
        reference = ExternalReference(source, revision)
        private_topic = label(private_topic) if private_topic is not None else None
        if expected_revision is not None:
            ExternalReference(source, expected_revision)
        if fidelity not in ("verbatim", "summary", "model"):
            raise ValueError("Specify verbatim, summary or model")
        units = tuple(units)
        if any(not isinstance(unit, ExternalUnit) for unit in units):
            raise TypeError("Expected external units")
        keys = {u.key for u in units}
        if len(keys) != len(units):
            raise ValueError("Duplicate external unit key")
        if isinstance(removed, (str, bytes)):
            raise TypeError("Expected an iterable of removed keys")
        removed = set(removed)
        for key in removed:
            if key is None:
                raise ValueError("Expected a removed unit key")
            ExternalReference(source, revision, key, "removed")
        if keys & removed or (replace and removed):
            raise ValueError("Removed keys must be separate from upserted keys in a delta")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            prior = self._external_source(source, private_topic)
            ref, previous_revision = prior or (identifier("src"), None)
            if expected_revision is not None and previous_revision != expected_revision:
                raise ValueError("External source revision changed before indexing")
            current = Record(ref, "", "source", date=day(date), private_topic=private_topic,
                             title=label(title, 240), media=label(media or source.source_type),
                             author=label(author), fidelity=fidelity, people=strings(people),
                             topics=strings(topics), external=reference)
            self._sync_external(current, units, removed, replace, previous_revision)
        return ref

    def _sync_external(self, source, units, removed, replace_manifest, previous_revision):
        ref = source.ref
        reference = source.external
        old = self.get(ref) if previous_revision is not None else None
        changed = old != source
        same_revision = previous_revision == reference.revision
        if old is not None and old.fidelity != source.fidelity and not replace_manifest:
            raise ValueError("Changing fidelity requires a full external manifest")
        # Revision and capture date do not alter existing L3 search representations.
        fields = ("title", "media", "author", "fidelity", "people", "topics")
        metadata_changed = old is not None and any(getattr(old, k) != getattr(source, k) for k in fields)
        edit_all = replace_manifest or metadata_changed
        if edit_all:
            rows = self.db.execute("""
                SELECT u.unit_key, u.position, m.data FROM external_units u
                JOIN memory m ON m.ref=u.ref WHERE u.source=?""", (ref,))
        else:
            rows = (row for key in [*(u.key for u in units), *removed] for row in self.db.execute("""
                SELECT u.unit_key, u.position, m.data FROM external_units u
                JOIN memory m ON m.ref=u.ref WHERE u.source=? AND u.unit_key=?""", (ref, key)))
        stored = {key: (position, decode(data)) for key, position, data in rows}
        position, = self.db.execute("SELECT coalesce(max(position), -1)+1 FROM external_units WHERE source=?",
                                   (ref,)).fetchone()
        upserts, dead = [], set()
        for order, unit in enumerate(units):
            index, previous = stored.pop(unit.key, (None, None))
            selected = order if replace_manifest else index if index is not None else position
            if index is None:
                position += 1
            locator = replace(reference, key=unit.key, locator=unit.locator)
            preserve = (previous and previous.content == unit.content and previous.turns == unit.turns
                        and previous.fidelity == source.fidelity)
            if previous and not preserve:
                dead.add(previous.ref)
            if (not preserve or previous.external.locator != unit.locator or metadata_changed
                    or index != selected):
                speakers = {turn.speaker for turn in unit.turns}
                record = replace(source, ref=previous.ref if preserve else identifier("ev"),
                                 kind="passage", source=ref, content=unit.content,
                                 date=previous.date if preserve else source.date, external=locator,
                                 speaker=next(iter(speakers)) if len(speakers) == 1 else "", turns=unit.turns)
                upserts.append((selected, record, previous if preserve else None))
        for key, (index, previous) in stored.items():
            if replace_manifest or key in removed:
                dead.add(previous.ref)
            elif metadata_changed:
                upserts.append((index, replace(previous, **{k: getattr(source, k) for k in fields}), previous))
        if same_revision and (changed or dead or upserts):
            raise ValueError("External source revision already indexed with different data")
        if dead:
            self._retire_external(ref, dead)
        if changed:
            if old is None:
                identity = reference.source
                self.db.execute("INSERT INTO external_sources VALUES(?,?,?,?,?,?)", (
                    ref, identity.provider, identity.source_type, identity.source_id,
                    source.private_topic or "", reference.revision))
                self._save(source)
            else:
                self.db.execute("UPDATE external_sources SET revision=? WHERE ref=?", (reference.revision, ref))
                self._update_external_record(source, old, metadata_changed)
        pending = [source] if old is None or metadata_changed else []
        for index, record, previous in upserts:
            if previous is None:
                self._save(record)
                pending.append(record)
            else:
                self._update_external_record(record, previous, metadata_changed)
                if metadata_changed:
                    pending.append(record)
            self.db.execute("INSERT OR REPLACE INTO external_units VALUES(?,?,?,?)",
                            (ref, record.external.key, record.ref, index))
        self._embed(pending)

    def _update_external_record(self, record, previous, reembed):
        self.db.execute("UPDATE memory SET data=? WHERE ref=?", (record.dump(), record.ref))
        if record.date != previous.date or record.topics != previous.topics:
            self.db.execute("UPDATE catalog SET day=?, topic=? WHERE ref=?",
                            (record.date, record.topics[0] if record.topics else None, record.ref))
        if metadata(record) != metadata(previous):
            self.db.execute("UPDATE words SET metadata=? WHERE rowid=(SELECT word_rowid FROM word_rows WHERE ref=?)",
                            (metadata(record), record.ref))
        if reembed:
            self.db.execute("DELETE FROM vectors WHERE ref=?", (record.ref,))

    def remove_external(self, source, *, private_topic=None, expected_revision=None):
        """Remove an indexed external source and its dependent local records."""
        private_topic = label(private_topic) if private_topic is not None else None
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            prior = self._external_source(source, private_topic)
            if prior is None:
                if expected_revision is not None:
                    raise ValueError("External source revision changed before removal")
                return None
            ref, revision = prior
            if expected_revision is not None and expected_revision != revision:
                raise ValueError("External source revision changed before removal")
            plan = self._forget_plan(ref)
            self._delete_plan(plan)
        return plan

    def evidence(self, source):
        if self.db.execute("SELECT 1 FROM external_sources WHERE ref=?", (source,)).fetchone():
            return [ref for ref, in self.db.execute("""
                SELECT ref FROM external_units WHERE source=? ORDER BY position""", (source,))]
        return [row[0] for row in self.db.execute(
            "SELECT c.ref FROM catalog c JOIN memory m ON c.ref=m.ref WHERE c.parent=? ORDER BY m.rowid", (source,))]

    def remember(self, data):
        ref = identifier("use")
        with self.db:
            self.db.execute("INSERT INTO usage VALUES(?,?,?)",
                            (ref, data["date"], json.dumps(data, ensure_ascii=False)))
        return ref

    def uses(self, ref=None, *, until="9999-12-31"):
        sql = "SELECT ref, data FROM usage "
        args = (until,)
        if ref is not None:
            sql += "WHERE ref=? AND day<=?"
            args = (ref, until)
        else:
            sql += "WHERE day<=? ORDER BY day DESC,rowid DESC LIMIT 1000"
        for key, data in self.db.execute(sql, args):
            yield key, json.loads(data)

    def _remember_retrieval(self, conversation_id, turn_id, timestamp, prompt, direct):
        # Allocate positions in the same statement as the idempotent insert.
        with nullcontext() if self.db.in_transaction else self.db:
            self.db.execute("""
                INSERT INTO retrievals(ref, conversation_id, turn_id, position, timestamp, prompt, direct)
                SELECT ?, ?, ?, coalesce(max(position), 0)+1, ?, ?, ?
                FROM retrievals WHERE conversation_id=?
                ON CONFLICT(conversation_id, turn_id) DO NOTHING""",
                (identifier("retrieval"), conversation_id, turn_id, timestamp, prompt,
                 json.dumps(direct), conversation_id))
            return self.db.execute(
                "SELECT ref FROM retrievals WHERE conversation_id=? AND turn_id=?",
                (conversation_id, turn_id)).fetchone()[0]

    def fetches(self):
        """Replay opted-in public fetches in capture order, without duplicating passage text."""
        for key, data in self.db.execute("SELECT ref,data FROM fetches ORDER BY seq"):
            yield key, json.loads(data)

    def _remember_fetch(self, key, event):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            prior = self.db.execute("SELECT data FROM fetches WHERE ref=?", (key,)).fetchone()
            if prior:
                original = json.loads(prior[0])
                request = ("conversation_id", "turn_id", "prompt", "query", "limit", "token_budget", "options")
                if any(original[k] != event[k] for k in request):
                    raise ValueError("Fetch ID already used for another request")
                return
            turn = self._remember_retrieval(event["conversation_id"], event["turn_id"],
                                             event["timestamp"], event["prompt"], [])
            event["retrieval_id"] = turn
            self.db.execute("INSERT INTO fetches(ref,retrieval,data) VALUES(?,?,?)",
                            (key, turn, json.dumps(event)))
            # Merge by best rank, breaking ties by capture order. Repeated queries
            # contribute no extra weight. Retain any prior manual/search capture.
            ranks = {}
            for raw, in self.db.execute("SELECT data FROM fetches WHERE retrieval=? ORDER BY seq", (turn,)):
                for rank, hit in enumerate(json.loads(raw)["direct"]):
                    ref = hit["ref"]
                    ranks[ref] = min(rank, ranks.get(ref, rank))
            existing, = self.db.execute("SELECT direct FROM retrievals WHERE ref=?", (turn,)).fetchone()
            manual = [ref for ref in json.loads(existing) if ref not in ranks]
            direct = (manual + sorted(ranks, key=ranks.get))[:20]
            self.db.execute("UPDATE retrievals SET direct=? WHERE ref=?", (json.dumps(direct), turn))

    def _remember_expansion(self, key, expansion):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT data FROM fetches WHERE ref=?", (key,)).fetchone()
            if not row:
                raise KeyError(key)
            event = json.loads(row[0])
            if not any(hit["ref"] == expansion["anchor"] for hit in event["delivered"]):
                raise ValueError("Exchange was not delivered by this fetch")
            event["expansions"].append(expansion)
            self.db.execute("UPDATE fetches SET data=? WHERE ref=?", (json.dumps(event), key))

    def retrievals(self, *, until="9999-12-31", include_prompt=True, recent=False):
        """Replay public turns in capture order. Prompts stay out of the association graph."""
        sql = """SELECT ref, conversation_id, turn_id, position, timestamp, direct,
                 CASE WHEN ? THEN prompt END FROM retrievals WHERE substr(timestamp,1,10)<=? ORDER BY seq"""
        if recent:
            sql += " DESC LIMIT 1000"
        for key, conversation, turn, position, timestamp, direct, prompt in self.db.execute(
                sql, (include_prompt, until)):
            event = dict(conversation_id=conversation, turn_id=turn, position=position,
                         timestamp=timestamp, direct=json.loads(direct))
            if include_prompt:
                event["prompt"] = prompt
            yield key, event

    def is_current(self, ref, until="9999-12-31"):
        return bool(self.db.execute("""
            SELECT 1 FROM catalog c WHERE c.ref=? AND c.day<=?
            AND NOT EXISTS(SELECT 1 FROM catalog v WHERE v.replaces=c.ref AND v.day<=?)
            AND NOT EXISTS(SELECT 1 FROM catalog v WHERE v.replaces=c.parent AND v.day<=?)
            AND NOT EXISTS(SELECT 1 FROM catalog n WHERE n.identity=c.identity
                            AND n.day>c.day AND n.day<=?)""", (ref, until, until, until, until)).fetchone())

    def states_on(self, identity, date):
        """Return all reports about one fact on the given day."""
        for data, in self.db.execute("""
                SELECT m.data FROM catalog c JOIN memory m ON m.ref=c.ref
                WHERE c.identity=? AND c.day=?""", (identity, date)):
            yield decode(data)

    def conflict(self, r):
        # A revised source may confirm the same value with a new evidence ID.
        return any(other.content != r.content for other in self.states_on(r.identity, r.date))

    def states(self, private, topic=None, until="9999-12-31", history=False):
        params = [private, until]
        query = """SELECT m.data FROM catalog c JOIN memory m ON m.ref=c.ref
                   WHERE c.kind='state' AND (c.privacy IS NULL OR c.privacy=?) AND c.day<=?"""
        if topic:
            query += " AND c.topic=? COLLATE NOCASE"
            params.append(topic)
        if not history:
            query += """ AND NOT EXISTS(SELECT 1 FROM catalog n WHERE n.identity=c.identity
                        AND n.day>c.day AND n.day<=?)"""
            params.append(until)
        query += " ORDER BY c.day DESC, m.rowid DESC"
        for data, in self.db.execute(query, params):
            yield decode(data)

    def candidates(self, query, terms, private, until, history, kind, semantic):
        """Generate lexical and vector candidates within the same visibility scope."""
        condition = """(c.privacy IS NULL OR c.privacy=?) AND c.day<=?
            AND NOT EXISTS (SELECT 1 FROM dependencies d JOIN retired_external x ON d.target=x.ref
                            WHERE d.owner=c.ref)"""
        values = [private, until]
        if isinstance(kind, tuple):
            condition += " AND c.kind IN (" + ",".join("?" for _ in kind) + ")"
            values.extend(kind)
        elif kind:
            condition += " AND c.kind=?"
            values.append(kind)
        if not history:
            condition += """
              AND NOT EXISTS(SELECT 1 FROM catalog v WHERE v.replaces=c.ref AND v.day<=?)
              AND NOT EXISTS(SELECT 1 FROM catalog v WHERE v.replaces=c.parent AND v.day<=?)
              AND NOT EXISTS(SELECT 1 FROM catalog n WHERE n.identity=c.identity
                             AND n.day>c.day AND n.day<=?)"""
            values.extend([until]*3)
        scores = {}
        if terms:
            expression = " OR ".join(f'"{t}"' for t in sorted(terms))
            rows = self.db.execute(f"""
                SELECT w.ref FROM words w JOIN catalog c ON c.ref=w.ref
                WHERE words MATCH ? AND {condition}
                ORDER BY bm25(words,0,1,2), c.day DESC, c.ref LIMIT 100""",
                [expression, *values])
            for rank, (ref,) in enumerate(rows):
                scores[ref] = [1/(1+rank/8), 0.0]
        if self.encoder and semantic:
            rows = self.db.execute(f"""
                SELECT v.ref,v.value FROM vectors v JOIN catalog c ON c.ref=v.ref
                WHERE v.model=? AND {condition}""", [self.encoder.name, *values])
            for value, ref in nlargest(40, self.encoder.similarities(query, rows)):
                scores.setdefault(ref, [0, 0])[1] = value
        return scores

    def has_retired_evidence(self, ref):
        return self.db.execute("""
            SELECT 1 FROM dependencies d JOIN retired_external x ON d.target=x.ref
            WHERE d.owner=? LIMIT 1""", (ref,)).fetchone() is not None

    def audit(self):
        counts = Counter((r.media or "legacy", r.fidelity) for r in self.records()
                         if r.kind == "source")
        integrity = self.db.execute("PRAGMA integrity_check").fetchone()[0]
        broken = []
        for r in self.records():
            if r.kind == "passage" and r.start is not None:
                src = self.get(r.source)
                if not src or src.content[r.start:r.end] != r.content:
                    broken.append(r.ref)
            if r.external and r.kind == "passage":
                source = self.get(r.source)
                if (not source or not source.external or source.external.source != r.external.source
                        or source.external.revision != r.external.revision
                        or source.private_topic != r.private_topic
                        or self.db.execute("SELECT ref FROM external_units WHERE source=? AND unit_key=?",
                                           (r.source, r.external.key)).fetchone() != (r.ref,)):
                    broken.append(r.ref)
            if any(not self.get(ref) and not self.db.execute(
                    "SELECT 1 FROM retired_external WHERE ref=?", (ref,)).fetchone() for ref in r.evidence):
                broken.append(r.ref)
        return {"sources": [{"media": k[0], "fidelity": k[1], "count": v} for k, v in counts.items()],
                "counts": dict(self.db.execute("SELECT kind,count(*) FROM catalog GROUP BY kind")),
                "usage": self.db.execute("SELECT count(*) FROM usage").fetchone()[0],
                "vectors": dict(self.db.execute("SELECT model,count(*) FROM vectors GROUP BY model")),
                "integrity": integrity, "broken": broken}

    def backup(self, path):
        with Path(path).open("xb"):
            pass
        copy = sqlite3.connect(path)
        try:
            self.db.backup(copy)
        finally:
            copy.close()

    def _affected(self, refs):
        affected = set(refs)
        pending = list(affected)
        while pending:
            key = pending.pop()
            for linked, in self.db.execute("""
                SELECT ref FROM catalog WHERE parent=? OR replaces=?
                UNION SELECT replaces FROM catalog WHERE ref=? AND replaces IS NOT NULL
                UNION SELECT owner FROM dependencies WHERE target=?
                UNION SELECT ref FROM retired_external WHERE source=?""", (key, key, key, key, key)):
                if linked not in affected:
                    pending.append(linked)
                    affected.add(linked)
        return affected

    def _delete_records(self, refs):
        rows = [(ref,) for ref in refs]
        self.db.executemany("DELETE FROM words WHERE rowid=(SELECT word_rowid FROM word_rows WHERE ref=?)", rows)
        for table in ("consolidated", "memory", "catalog", "word_rows", "vectors", "external_units",
                      "external_sources"):
            self.db.executemany(f"DELETE FROM {table} WHERE ref=?", rows)
        self.db.executemany("DELETE FROM dependencies WHERE owner=?", rows)

    def _retire_external(self, source, refs):
        # Historical observations keep the surviving links and original ranks.
        # Authored prose can still be opened for inspection with stale evidence flags.
        dead = {ref for ref in self._affected(refs) if self.get(ref).kind not in ("note", "context")}
        self.db.executemany("INSERT INTO retired_external VALUES(?,?)",
                            [(ref, source) for ref in dead])
        self._delete_records(dead)

    def _forget_plan(self, ref):
        affected = self._affected([ref])
        # Usage contains both the original question and structured references.
        # Only remove related rows. Unlinked free text needs separate review.
        related = [key for key, raw in self.db.execute("SELECT ref,data FROM usage")
                   if affected.intersection(json.loads(raw)["looked_up"])]
        turns = [key for key, event in self.retrievals(include_prompt=False)
                 if affected.intersection(event["direct"])]
        # A prompt may be copied across queries, so remove the whole affected
        # turn even if the forgotten result was only a candidate or expansion.
        turns = set(turns)
        owners = {}
        for key, event in self.fetches():
            owners[key] = event["retrieval_id"]
            refs = {hit["ref"] for lane in ("direct", "states", "associations", "intent", "delivered")
                    for hit in event[lane]}
            refs.update(ref for expansion in event["expansions"] for ref in expansion["refs"])
            if refs.intersection(affected):
                turns.add(owners[key])
        plan = {"records": sorted(affected), "usage": sorted(related), "retrievals": sorted(turns)}
        plan["fetches"] = sorted(key for key, owner in owners.items() if owner in turns)
        return plan

    def _delete_plan(self, plan):
        self._delete_records(plan["records"])
        self.db.executemany("DELETE FROM retired_external WHERE ref=?", [(r,) for r in plan["records"]])
        self.db.executemany("DELETE FROM usage WHERE ref=?", [(key,) for key in plan["usage"]])
        self.db.executemany("DELETE FROM fetches WHERE retrieval=?", [(key,) for key in plan["retrievals"]])
        self.db.executemany("DELETE FROM retrievals WHERE ref=?", [(key,) for key in plan["retrievals"]])

    def forget(self, ref, *, confirm=False):
        """Trusted host only. Preview the full lineage before approving removal."""
        target = self.get(ref)
        if not target:
            raise KeyError(ref)
        if target.kind == "passage" and (target.start is not None or target.external):
            ref = target.source
        # A revision can contain all the same material. Forget its entire family.
        plan = self._forget_plan(ref)
        if not confirm:
            return plan
        with self.db:
            self._delete_plan(plan)
            self.db.execute("INSERT INTO words(words) VALUES('optimize')")
        self.db.execute("VACUUM")
        return plan


class InMemoryStore(SQLiteStore):
    def __init__(self, encoder=None):
        super().__init__(":memory:", encoder)

    def __del__(self):
        if hasattr(self, "db"):
            self.close()
