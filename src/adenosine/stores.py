"""Local archive. Rebuild indexes without touching memory, usage or consolidation progress."""
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from heapq import nlargest
import json
from pathlib import Path
import sqlite3
from string import Template
from uuid import uuid4

from .records import (ExternalReference, ExternalSource, ExternalUnit, Record, day, identifier,
                      label, metadata, passages, strings)
from .semantics import MiniLM

SCHEMA = """
CREATE TABLE IF NOT EXISTS main.$memory(ref TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS main.$usage(ref TEXT PRIMARY KEY, day TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS main.$retrievals(
    seq INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, conversation_id TEXT NOT NULL,
    turn_id TEXT NOT NULL, position INTEGER NOT NULL, timestamp TEXT NOT NULL,
    prompt TEXT NOT NULL, direct TEXT NOT NULL,
    UNIQUE(conversation_id, turn_id), UNIQUE(conversation_id, position));
CREATE TABLE IF NOT EXISTS main.$fetches(
    seq INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, retrieval TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS main.$by_turn ON $fetches(retrieval);
CREATE TABLE IF NOT EXISTS main.$consolidated(ref TEXT PRIMARY KEY);
CREATE INDEX IF NOT EXISTS main.$by_day ON $usage(day DESC);
CREATE TABLE IF NOT EXISTS main.$catalog(
    ref TEXT PRIMARY KEY, kind TEXT, day TEXT, privacy TEXT, identity TEXT,
    parent TEXT, replaces TEXT, topic TEXT);
CREATE INDEX IF NOT EXISTS main.$facts ON $catalog(identity,day);
CREATE INDEX IF NOT EXISTS main.$children ON $catalog(parent);
CREATE INDEX IF NOT EXISTS main.$versions ON $catalog(replaces);
CREATE INDEX IF NOT EXISTS main.$topics ON $catalog(kind,topic,day);
CREATE TABLE IF NOT EXISTS main.$dependencies(owner TEXT, target TEXT, PRIMARY KEY(owner,target));
CREATE INDEX IF NOT EXISTS main.$reverse_links ON $dependencies(target);
CREATE VIRTUAL TABLE IF NOT EXISTS main.$words USING fts5(
    ref UNINDEXED, metadata, body, tokenize='unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS main.$word_rows(ref TEXT PRIMARY KEY, word_rowid INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS main.$vectors(ref TEXT PRIMARY KEY, model TEXT, value BLOB);
CREATE TABLE IF NOT EXISTS main.$external_sources(
    ref TEXT PRIMARY KEY, provider TEXT NOT NULL, source_type TEXT NOT NULL,
    source_id TEXT NOT NULL, scope TEXT NOT NULL, revision TEXT NOT NULL,
    UNIQUE(provider, source_type, source_id, scope));
CREATE TABLE IF NOT EXISTS main.$external_units(
    source TEXT NOT NULL, unit_key TEXT NOT NULL, ref TEXT NOT NULL UNIQUE, position INTEGER NOT NULL,
    PRIMARY KEY(source, unit_key));
CREATE INDEX IF NOT EXISTS main.$external_order ON $external_units(source, position);
CREATE TABLE IF NOT EXISTS main.$retired_external(ref TEXT PRIMARY KEY, source TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS main.$retired_source ON $retired_external(source);
CREATE TABLE IF NOT EXISTS main.$revisions(
    ref TEXT NOT NULL, revision INTEGER NOT NULL, day TEXT NOT NULL, privacy TEXT,
    kind TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(ref, revision));
CREATE INDEX IF NOT EXISTS main.$revision_days ON $revisions(kind, day);
CREATE TABLE IF NOT EXISTS main.$revision_links(
    ref TEXT NOT NULL, revision INTEGER NOT NULL, target TEXT NOT NULL,
    PRIMARY KEY(ref, revision, target));
CREATE TABLE IF NOT EXISTS main.$distillation_marks(digest TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS main.$pruned_links(
    a TEXT NOT NULL, b TEXT NOT NULL, observation TEXT NOT NULL, day TEXT NOT NULL,
    PRIMARY KEY(a,b,observation));
CREATE INDEX IF NOT EXISTS main.$revision_targets ON $revision_links(target);
"""

_SCHEMA_NAMES = (
    "distillation_marks", "pruned_links",
    "memory", "usage", "retrievals", "fetches", "consolidated", "catalog", "dependencies",
    "words", "word_rows", "vectors", "external_sources", "external_units", "retired_external",
    "by_turn", "by_day", "facts", "children", "versions", "topics", "reverse_links",
    "external_order", "retired_source", "revisions", "revision_days", "revision_links", "revision_targets",
)


def decode(data):
    return Record(**json.loads(data))


def _external_revision(record, revision):
    if revision is not None and record.external.revision != revision:
        return replace(record, external=replace(record.external, revision=revision))
    return record


class _SQLiteArchive:
    def __init__(self, connection, encoder, prefix):
        self.db = connection
        self.encoder = encoder
        self._names = {name: prefix + name for name in _SCHEMA_NAMES}

    def _execute(self, sql, params=()):
        return self.db.execute(Template(sql).substitute(self._names), params)

    def _executemany(self, sql, params):
        return self.db.executemany(Template(sql).substitute(self._names), params)

    def _caller_commits(self):
        return False

    @contextmanager
    def transaction(self):
        """Group writes atomically, with a savepoint inside an existing transaction."""
        if not self.db.in_transaction:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                if not self._caller_commits():
                    self.db.execute("COMMIT")
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise
            return
        savepoint = "adenosine_" + uuid4().hex
        self.db.execute(f"SAVEPOINT {savepoint}")
        try:
            yield
            self.db.execute(f"RELEASE SAVEPOINT {savepoint}")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                self.db.execute(f"RELEASE SAVEPOINT {savepoint}")
            raise

    def _initialize_schema(self):
        with self.transaction():
            indexes = {self._names[name] for name in ("words", "catalog", "dependencies")}
            word_rows = self._names["word_rows"]
            tables = {name for name, in self.db.execute("""
                SELECT name FROM main.sqlite_master WHERE type='table' AND name IN (?,?,?,?)
                """, (*indexes, word_rows))}
            for statement in SCHEMA.strip().removesuffix(";").split(";"):
                self._execute(statement)
            if not indexes <= tables:
                self._reindex(vectors_only=False)
            else:
                if word_rows not in tables:
                    self._execute("INSERT OR IGNORE INTO main.$word_rows SELECT ref, rowid FROM main.$words")
                self._embed()
            context = self.get("L1")
            if context and context.revision is None:
                self.append_revision(context, expected_revision=0)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def get(self, ref):
        row = self._execute("""
            SELECT m.data, s.revision FROM main.$memory m
            LEFT JOIN main.$external_units u ON m.ref=u.ref
            LEFT JOIN main.$external_sources s ON u.source=s.ref
            WHERE m.ref=?""", (ref,)).fetchone()
        return _external_revision(decode(row[0]), row[1]) if row else None

    def records(self):
        for data, revision in self._execute("""
                SELECT m.data, s.revision FROM main.$memory m
                LEFT JOIN main.$external_units u ON m.ref=u.ref
                LEFT JOIN main.$external_sources s ON u.source=s.ref ORDER BY m.ref"""):
            yield _external_revision(decode(data), revision)

    def _index(self, r):
        self._execute("INSERT INTO main.$catalog VALUES(?,?,?,?,?,?,?,?)",
                        (r.ref, r.kind, r.date or "", r.private_topic, r.identity,
                         r.source if r.kind == "passage" else None, r.replaces,
                         r.topics[0] if r.topics else None))
        self._executemany("INSERT OR IGNORE INTO main.$dependencies VALUES(?,?)",
                            [(r.ref, ref) for ref in r.evidence])
        if r.kind == "context" or r.retired:
            return
        # Registered sources have their text indexed exactly once, in L3.
        body = "" if r.kind == "source" and r.ref.startswith("src:") else r.content
        rowid = self._execute("INSERT INTO main.$words VALUES(?,?,?)", (r.ref, metadata(r), body)).lastrowid
        self._execute("INSERT INTO main.$word_rows VALUES(?,?)", (r.ref, rowid))

    def _embed(self, pending=None):
        if self.encoder is None:
            return
        if pending is None:
            pending = (decode(data) for data, in self._execute("""
                SELECT m.data FROM main.$memory m JOIN main.$catalog c ON m.ref=c.ref
                LEFT JOIN main.$vectors v ON v.ref=m.ref
                JOIN main.$word_rows w ON w.ref=m.ref
                WHERE (v.ref IS NULL OR v.model<>?)""", (self.encoder.name,)))
        from itertools import islice
        pending = iter(pending)
        while rows := list(islice(pending, 32)):
            # Names and dates belong in FTS. Keep random IDs out of sentence vectors.
            texts = []
            for r in rows:
                body = "" if r.kind == "source" and r.ref.startswith("src:") else r.content
                texts.append(" ".join(filter(None, [r.title, r.item, r.fact, body, *r.topics, *r.people])))
            if isinstance(self.encoder, MiniLM):
                exchanges = [i for i, record in enumerate(rows) if record.turns or record.kind == "concept"]
                vectors = self.encoder.encode(texts, exchanges=exchanges)
            else:
                vectors = self.encoder.encode(texts)
            self._executemany("INSERT OR REPLACE INTO main.$vectors VALUES(?,?,?)",
                                [(r.ref, self.encoder.name, v)
                                 for r, v in zip(rows, vectors, strict=True)])

    def rebuild(self, *, vectors_only=False):
        """The old index remains intact if the new encoder fails."""
        with self.transaction():
            self._reindex(vectors_only)

    def _reindex(self, vectors_only):
        self._execute("DELETE FROM main.$vectors")
        if not vectors_only:
            self._execute("DELETE FROM main.$catalog")
            self._execute("DELETE FROM main.$dependencies")
            self._execute("DELETE FROM main.$words")
            self._execute("DELETE FROM main.$word_rows")
            for r in self.records():
                self._index(r)
        self._embed()

    def _save(self, r):
        old = self.get(r.ref)
        if old:
            if (old.kind not in ("note", "context", "concept") or old.kind != r.kind
                    or old.private_topic != r.private_topic):
                raise ValueError("Immutable record. Register a new source version instead.")
            self._execute("DELETE FROM main.$catalog WHERE ref=?", (r.ref,))
            self._execute("DELETE FROM main.$dependencies WHERE owner=?", (r.ref,))
            if old.kind != "context":
                self._execute("DELETE FROM main.$words WHERE rowid=(SELECT word_rowid FROM main.$word_rows WHERE ref=?)",
                                (r.ref,))
                self._execute("DELETE FROM main.$word_rows WHERE ref=?", (r.ref,))
                self._execute("DELETE FROM main.$vectors WHERE ref=?", (r.ref,))
        self._execute("INSERT OR REPLACE INTO main.$memory VALUES (?,?)", (r.ref, r.dump()))
        self._index(r)

    def put(self, record):
        if record.external is not None:
            raise ValueError("Use index_external to register host-owned records")
        if record.kind == "context":
            self.append_revision(record)
            return
        if record.kind == "concept":
            raise ValueError("Use append_revision to edit a concept")
        with self.transaction():
            self._save(record)
            self._embed([record])

    def append_revision(self, record, *, expected_revision=None):
        if record.kind not in ("context", "concept"):
            raise ValueError("Only L1 and concepts have editable revisions")
        if expected_revision is not None and (type(expected_revision) is not int or expected_revision < 0):
            raise ValueError("Expected a nonnegative revision")
        with self.transaction():
            previous = self.get(record.ref)
            if previous and (previous.kind != record.kind or previous.private_topic != record.private_topic):
                raise KeyError(record.ref)
            current_revision = (previous.revision or 0) if previous else 0
            if expected_revision is not None and expected_revision != current_revision:
                raise ValueError("Revision changed before editing")
            if previous and (record.date or "") < (previous.date or ""):
                raise ValueError("A revision cannot predate the current revision")
            record = replace(record, revision=current_revision + 1)
            self._execute("INSERT INTO main.$revisions VALUES (?,?,?,?,?,?)", (
                record.ref, record.revision, record.date or "", record.private_topic, record.kind, record.dump()))
            self._executemany("INSERT INTO main.$revision_links VALUES (?,?,?)", (
                (record.ref, record.revision, ref) for ref in dict.fromkeys(record.evidence)))
            self._save(record)
            if record.kind == "concept" and not record.retired:
                self._embed([record])
        return record

    def revisions(self, ref, private, *, until="9999-12-31", revision=None):
        sql = """SELECT data FROM main.$revisions WHERE ref=? AND (privacy IS NULL OR privacy=?)
                 AND day<=?"""
        params = (ref, private, until)
        if revision is not None:
            sql += " AND revision=?"
            params += (revision,)
        for data, in self._execute(sql + " ORDER BY revision DESC", params):
            yield decode(data)

    def concepts(self, private, *, until="9999-12-31", history=False, superseded_only=False):
        if superseded_only and until == "9999-12-31":
            return
        if until == "9999-12-31":
            rows = self._execute("""SELECT m.data FROM main.$catalog c JOIN main.$memory m ON c.ref=m.ref
                WHERE c.kind='concept' AND (c.privacy IS NULL OR c.privacy=?) ORDER BY c.day DESC, c.ref""",
                (private,))
        else:
            query = """SELECT r.data FROM main.$revisions r
                WHERE r.kind='concept' AND (r.privacy IS NULL OR r.privacy=?) AND r.day<=?
                AND NOT EXISTS(SELECT 1 FROM main.$revisions n WHERE n.ref=r.ref AND n.revision>r.revision
                    AND n.day<=?)"""
            if superseded_only:
                query += " AND EXISTS(SELECT 1 FROM main.$catalog c WHERE c.ref=r.ref AND c.day>r.day)"
            rows = self._execute(query + " ORDER BY r.day DESC, r.ref", (private, until, until))
        for data, in rows:
            record = decode(data)
            if history or not record.retired:
                yield record

    def ingest(self, content, *, title, date, media, fidelity, author, origin="",
               people=(), topics=(), private_topic=None, replaces=None, turns=None):
        """Trusted capture only. Store an immutable snapshot, even for a mutable file."""
        if not isinstance(content, str) or not content.strip():
            raise ValueError("A source needs text")
        if fidelity not in ("verbatim", "summary", "model"):
            raise ValueError("Specify verbatim, summary or model")
        ref = identifier("src")
        source = Record(ref, content, "source", date=day(date), private_topic=private_topic,
                        title=label(title, 240), media=label(media), author=label(author),
                        origin=label(origin, 600) if origin else ref, fidelity=fidelity,
                        people=strings(people), topics=strings(topics), replaces=replaces)
        with self.transaction():
            if replaces is not None:
                old = self.get(replaces)
                if (not old or old.kind != "source" or old.external or old.private_topic != private_topic
                        or (old.date and source.date < old.date)):
                    raise ValueError("Expected a prior source in the same scope")
            rows = [source, *passages(source, turns=turns)]
            for row in rows:
                self._save(row)
            self._embed(rows)
        return ref

    def source_refs_by_origin(self, prefix, *, private_topic=None):
        """Find root snapshots within one exact scope, keyed by matching origin."""
        return dict(self._execute("""
            SELECT json_extract(m.data, '$$.origin') AS origin, m.ref
            FROM main.$catalog c JOIN main.$memory m ON c.ref=m.ref
            WHERE c.kind='source' AND c.privacy IS ? AND c.replaces IS NULL
              AND substr(origin, 1, length(?))=?
            """, (private_topic, prefix, prefix)))

    def _external_source(self, source, private_topic):
        if not isinstance(source, ExternalSource):
            raise TypeError("Expected an external source")
        return self._execute("""
            SELECT ref, revision FROM main.$external_sources
            WHERE provider=? AND source_type=? AND source_id=? AND scope=?""",
            (source.provider, source.source_type, source.source_id, private_topic or "")).fetchone()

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
        with self.transaction():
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
        vector_changed = old is not None and any(getattr(old, k) != getattr(source, k)
                                                 for k in ("title", "people", "topics"))
        edit_all = replace_manifest or metadata_changed
        if edit_all:
            rows = self._execute("""
                SELECT u.unit_key, u.position, m.data FROM main.$external_units u
                JOIN main.$memory m ON m.ref=u.ref WHERE u.source=?""", (ref,))
        else:
            rows = (row for key in [*(u.key for u in units), *removed] for row in self._execute("""
                SELECT u.unit_key, u.position, m.data FROM main.$external_units u
                JOIN main.$memory m ON m.ref=u.ref WHERE u.source=? AND u.unit_key=?""", (ref, key)))
        stored = {key: (position, decode(data)) for key, position, data in rows}
        position, = self._execute("SELECT coalesce(max(position), -1)+1 FROM main.$external_units WHERE source=?",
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
                self._execute("INSERT INTO main.$external_sources VALUES(?,?,?,?,?,?)", (
                    ref, identity.provider, identity.source_type, identity.source_id,
                    source.private_topic or "", reference.revision))
                self._save(source)
            else:
                self._execute("UPDATE main.$external_sources SET revision=? WHERE ref=?", (reference.revision, ref))
                self._update_external_record(source, old, vector_changed)
        pending = [source] if old is None or vector_changed else []
        for index, record, previous in upserts:
            if previous is None:
                self._save(record)
                pending.append(record)
            else:
                self._update_external_record(record, previous, vector_changed)
                if vector_changed:
                    pending.append(record)
            self._execute("INSERT OR REPLACE INTO main.$external_units VALUES(?,?,?,?)",
                            (ref, record.external.key, record.ref, index))
        self._embed(pending)

    def _update_external_record(self, record, previous, reembed):
        self._execute("UPDATE main.$memory SET data=? WHERE ref=?", (record.dump(), record.ref))
        if record.date != previous.date or record.topics != previous.topics:
            self._execute("UPDATE main.$catalog SET day=?, topic=? WHERE ref=?",
                            (record.date, record.topics[0] if record.topics else None, record.ref))
        if metadata(record) != metadata(previous):
            self._execute("UPDATE main.$words SET metadata=? WHERE rowid=(SELECT word_rowid FROM main.$word_rows WHERE ref=?)",
                            (metadata(record), record.ref))
        if reembed:
            self._execute("DELETE FROM main.$vectors WHERE ref=?", (record.ref,))

    def retire_external(self, source, *, private_topic=None, expected_revision=None):
        """Retire indexed units while keeping authored records and their citations."""
        private_topic = label(private_topic) if private_topic is not None else None
        with self.transaction():
            prior = self._external_source(source, private_topic)
            if expected_revision is not None and (prior is None or prior[1] != expected_revision):
                raise ValueError("External source revision changed before retirement")
            if prior is None or prior[1] == "deleted":
                return False
            ref, revision = prior
            previous = self.get(ref)
            retired = replace(previous, title="Retired source", topics=(), people=(),
                              external=replace(previous.external, revision="deleted"))
            self._sync_external(retired, (), (), True, revision)
        return True

    def remove_external(self, source, *, private_topic=None, expected_revision=None):
        """Remove an indexed external source and its dependent local records."""
        private_topic = label(private_topic) if private_topic is not None else None
        with self.transaction():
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
        if self._execute("SELECT 1 FROM main.$external_sources WHERE ref=?", (source,)).fetchone():
            return [ref for ref, in self._execute("""
                SELECT ref FROM main.$external_units WHERE source=? ORDER BY position""", (source,))]
        return [row[0] for row in self._execute(
            "SELECT c.ref FROM main.$catalog c JOIN main.$memory m ON c.ref=m.ref WHERE c.parent=? ORDER BY m.rowid", (source,))]

    def remember(self, data):
        ref = identifier("use")
        with self.transaction():
            self._execute("INSERT INTO main.$usage VALUES(?,?,?)",
                            (ref, data["date"], json.dumps(data, ensure_ascii=False)))
        return ref

    def pruned_links(self, until):
        yield from self._execute("SELECT a,b,observation FROM main.$pruned_links WHERE day<=?", (until,))

    def prune_link(self, a, b, observations, day):
        self._executemany("INSERT OR IGNORE INTO main.$pruned_links VALUES (?,?,?,?)",
                          ((a, b, key, day) for key in observations))

    def distillation_marked(self, digest):
        return self._execute("SELECT 1 FROM main.$distillation_marks WHERE digest=?", (digest,)).fetchone() is not None

    def mark_distillation(self, digest):
        self._execute("INSERT OR IGNORE INTO main.$distillation_marks VALUES (?)", (digest,))

    def uses(self, ref=None, *, until="9999-12-31"):
        sql = "SELECT ref, data FROM main.$usage "
        args = (until,)
        if ref is not None:
            sql += "WHERE ref=? AND day<=?"
            args = (ref, until)
        else:
            sql += "WHERE day<=? ORDER BY day DESC,rowid DESC LIMIT 1000"
        for key, data in self._execute(sql, args):
            yield key, json.loads(data)

    def remember_retrieval(self, conversation_id, turn_id, timestamp, prompt, direct):
        # Allocate positions in the same statement as the idempotent insert.
        with self.transaction():
            self._execute("""
                INSERT INTO main.$retrievals(ref, conversation_id, turn_id, position, timestamp, prompt, direct)
                SELECT ?, ?, ?, coalesce(max(position), 0)+1, ?, ?, ?
                FROM main.$retrievals WHERE conversation_id=?
                ON CONFLICT(conversation_id, turn_id) DO NOTHING""",
                (identifier("retrieval"), conversation_id, turn_id, timestamp, prompt,
                 json.dumps(direct), conversation_id))
            return self._execute(
                "SELECT ref FROM main.$retrievals WHERE conversation_id=? AND turn_id=?",
                (conversation_id, turn_id)).fetchone()[0]

    def fetches(self):
        """Replay opted-in public fetches in capture order, without duplicating passage text."""
        for key, data in self._execute("SELECT ref,data FROM main.$fetches ORDER BY seq"):
            yield key, json.loads(data)

    def remember_fetch(self, key, event):
        with self.transaction():
            prior = self._execute("SELECT data FROM main.$fetches WHERE ref=?", (key,)).fetchone()
            if prior:
                original = json.loads(prior[0])
                request = ("conversation_id", "turn_id", "prompt", "query", "limit", "token_budget", "options")
                if any(original[k] != event[k] for k in request):
                    raise ValueError("Fetch ID already used for another request")
                return
            turn = self.remember_retrieval(event["conversation_id"], event["turn_id"],
                                             event["timestamp"], event["prompt"], [])
            event["retrieval_id"] = turn
            self._execute("INSERT INTO main.$fetches(ref,retrieval,data) VALUES(?,?,?)",
                            (key, turn, json.dumps(event)))
            self._merge_fetch_ranks(turn)

    def _merge_fetch_ranks(self, turn):
        # Merge by best rank, breaking ties by capture order. Repeated queries
        # contribute no extra weight. Retain any prior manual/search capture.
        ranks = {}
        for raw, in self._execute("SELECT data FROM main.$fetches WHERE retrieval=? ORDER BY seq", (turn,)):
            logged = json.loads(raw)
            expanded = {item["anchor"] for item in logged["expansions"]}
            for rank, hit in enumerate(logged["direct"]):
                ref = hit["ref"]
                # Only promote a direct anchor. Neighbors and suggestions
                # cannot turn into new observations through expansion.
                ranks[ref] = -1 if ref in expanded else min(rank, ranks.get(ref, rank))
        existing, = self._execute("SELECT direct FROM main.$retrievals WHERE ref=?", (turn,)).fetchone()
        manual = [ref for ref in json.loads(existing) if ref not in ranks]
        direct = (manual + sorted(ranks, key=ranks.get))[:20]
        self._execute("UPDATE main.$retrievals SET direct=? WHERE ref=?", (json.dumps(direct), turn))

    def remember_expansion(self, key, expansion):
        with self.transaction():
            row = self._execute("SELECT data FROM main.$fetches WHERE ref=?", (key,)).fetchone()
            if not row:
                raise KeyError(key)
            event = json.loads(row[0])
            if not any(hit["ref"] == expansion["anchor"] for hit in event["delivered"]):
                raise ValueError("Exchange was not delivered by this fetch")
            event["expansions"].append(expansion)
            self._execute("UPDATE main.$fetches SET data=? WHERE ref=?", (json.dumps(event), key))
            self._merge_fetch_ranks(event["retrieval_id"])

    def retrievals(self, *, until="9999-12-31", include_prompt=True, recent=False):
        """Replay public turns in capture order. Prompts stay out of the association graph."""
        sql = """SELECT ref, conversation_id, turn_id, position, timestamp, direct,
                 CASE WHEN ? THEN prompt END FROM main.$retrievals WHERE substr(timestamp,1,10)<=? ORDER BY seq"""
        if recent:
            sql += " DESC LIMIT 1000"
        for key, conversation, turn, position, timestamp, direct, prompt in self._execute(
                sql, (include_prompt, until)):
            event = dict(conversation_id=conversation, turn_id=turn, position=position,
                         timestamp=timestamp, direct=json.loads(direct))
            if include_prompt:
                event["prompt"] = prompt
            yield key, event

    def is_current(self, ref, until="9999-12-31"):
        if until != "9999-12-31":
            row = self._execute("""SELECT data FROM main.$revisions WHERE ref=? AND day<=?
                ORDER BY revision DESC LIMIT 1""", (ref, until)).fetchone()
            if row:
                return not decode(row[0]).retired
        return bool(self._execute("""
            SELECT 1 FROM main.$catalog c WHERE c.ref=? AND c.day<=?
            AND (c.kind<>'concept' OR EXISTS (SELECT 1 FROM main.$word_rows w WHERE w.ref=c.ref))
            AND NOT EXISTS(SELECT 1 FROM main.$catalog v WHERE v.replaces=c.ref AND v.day<=?)
            AND NOT EXISTS(SELECT 1 FROM main.$catalog v WHERE v.replaces=c.parent AND v.day<=?)
            AND NOT EXISTS(SELECT 1 FROM main.$catalog n WHERE n.identity=c.identity
                            AND n.day>c.day AND n.day<=?)""", (ref, until, until, until, until)).fetchone())

    def states_on(self, identity, date):
        """Return all reports about one fact on the given day."""
        for data, in self._execute("""
                SELECT m.data FROM main.$catalog c JOIN main.$memory m ON m.ref=c.ref
                WHERE c.identity=? AND c.day=?""", (identity, date)):
            yield decode(data)

    def pending_passages(self, *, private_topic=None, limit=20):
        rows = self._execute("""
            SELECT m.data, s.revision FROM main.$catalog c JOIN main.$memory m ON m.ref=c.ref
            LEFT JOIN main.$external_units u ON m.ref=u.ref
            LEFT JOIN main.$external_sources s ON u.source=s.ref
            WHERE c.kind='passage' AND c.parent IS NOT NULL AND c.day<>''
              AND c.privacy IS ?
              AND NOT EXISTS (SELECT 1 FROM main.$consolidated d WHERE d.ref=c.ref)
              AND NOT EXISTS (SELECT 1 FROM main.$catalog v WHERE v.replaces=c.parent)
            ORDER BY c.day, m.rowid LIMIT ?""", (private_topic, limit))
        return [_external_revision(decode(data), revision) for data, revision in rows]

    def claim_consolidation(self, ref):
        """Try to mark a passage complete inside the caller's atomic fact write."""
        with self.transaction():
            return bool(self._execute("INSERT OR IGNORE INTO main.$consolidated VALUES (?)", (ref,)).rowcount)

    def conflict(self, r):
        # A revised source may confirm the same value with a new evidence ID.
        return any(other.content != r.content for other in self.states_on(r.identity, r.date))

    def states(self, private, topic=None, until="9999-12-31", history=False):
        params = [private, until]
        query = """SELECT m.data FROM main.$catalog c JOIN main.$memory m ON m.ref=c.ref
                   WHERE c.kind='state' AND (c.privacy IS NULL OR c.privacy=?) AND c.day<=?"""
        if topic:
            query += " AND c.topic=? COLLATE NOCASE"
            params.append(topic)
        if not history:
            query += """ AND NOT EXISTS(SELECT 1 FROM main.$catalog n WHERE n.identity=c.identity
                        AND n.day>c.day AND n.day<=?)"""
            params.append(until)
        query += " ORDER BY c.day DESC, m.rowid DESC"
        for data, in self._execute(query, params):
            yield decode(data)

    def candidates(self, query, terms, private, until, history, kind, semantic):
        """Generate lexical and vector candidates within the same visibility scope."""
        condition = """(c.privacy IS NULL OR c.privacy=?) AND c.day<=?
            AND NOT EXISTS (SELECT 1 FROM main.$external_sources s WHERE s.ref=c.ref AND s.revision='deleted')
            AND (c.kind='concept' OR NOT EXISTS (SELECT 1 FROM main.$dependencies d
                 JOIN main.$retired_external x ON d.target=x.ref WHERE d.owner=c.ref))"""
        values = [private, until]
        if isinstance(kind, tuple):
            condition += " AND c.kind IN (" + ",".join("?" for _ in kind) + ")"
            values.extend(kind)
        elif kind:
            condition += " AND c.kind=?"
            values.append(kind)
        if not history:
            condition += """
              AND NOT EXISTS(SELECT 1 FROM main.$catalog v WHERE v.replaces=c.ref AND v.day<=?)
              AND NOT EXISTS(SELECT 1 FROM main.$catalog v WHERE v.replaces=c.parent AND v.day<=?)
              AND NOT EXISTS(SELECT 1 FROM main.$catalog n WHERE n.identity=c.identity
                             AND n.day>c.day AND n.day<=?)"""
            values.extend([until]*3)
        scores = {}
        if terms:
            expression = " OR ".join(f'"{t}"' for t in sorted(terms))
            rows = self._execute(f"""
                SELECT w.ref FROM main.$words w JOIN main.$catalog c ON c.ref=w.ref
                WHERE $words MATCH ? AND {condition}
                ORDER BY bm25($words,0,1,2), c.day DESC, c.ref LIMIT 100""",
                [expression, *values])
            for rank, (ref,) in enumerate(rows):
                scores[ref] = [1/(1+rank/8), 0.0]
        if self.encoder and semantic:
            rows = self._execute(f"""
                SELECT v.ref,v.value FROM main.$vectors v JOIN main.$catalog c ON c.ref=v.ref
                WHERE v.model=? AND {condition}""", [self.encoder.name, *values])
            for value, ref in nlargest(40, self.encoder.similarities(query, rows)):
                scores.setdefault(ref, [0, 0])[1] = value
        return scores

    def has_retired_evidence(self, ref):
        return self._execute("""
            SELECT 1 FROM main.$dependencies d JOIN main.$retired_external x ON d.target=x.ref
            WHERE d.owner=? LIMIT 1""", (ref,)).fetchone() is not None

    def audit(self):
        counts = Counter((r.media or "legacy", r.fidelity) for r in self.records()
                         if r.kind == "source")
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
                        or not self._execute("""
                            SELECT 1 FROM main.$external_units WHERE source=? AND unit_key=? AND ref=?
                            """, (r.source, r.external.key, r.ref)).fetchone()):
                    broken.append(r.ref)
            if any(not self.get(ref) and not self._execute(
                    "SELECT 1 FROM main.$retired_external WHERE ref=?", (ref,)).fetchone() for ref in r.evidence):
                broken.append(r.ref)
        return {"sources": [{"media": k[0], "fidelity": k[1], "count": v} for k, v in counts.items()],
                "counts": dict(self._execute("SELECT kind,count(*) FROM main.$catalog GROUP BY kind")),
                "usage": self._execute("SELECT count(*) FROM main.$usage").fetchone()[0],
                "vectors": dict(self._execute("SELECT model,count(*) FROM main.$vectors GROUP BY model")),
                "broken": broken}

    def _affected(self, refs, *, history=True):
        affected = set(refs)
        pending = list(affected)
        while pending:
            key = pending.pop()
            query = """
                SELECT ref FROM main.$catalog WHERE parent=? OR replaces=?
                UNION SELECT replaces FROM main.$catalog WHERE ref=? AND replaces IS NOT NULL
                UNION SELECT owner FROM main.$dependencies WHERE target=?
                UNION SELECT ref FROM main.$retired_external WHERE source=?"""
            args = (key,) * 5
            if history:
                query += " UNION SELECT ref FROM main.$revision_links WHERE target=?"
                args += (key,)
            for linked, in self._execute(query, args):
                if linked not in affected:
                    pending.append(linked)
                    affected.add(linked)
        return affected

    def _delete_records(self, refs):
        rows = [(ref,) for ref in refs]
        self._executemany("DELETE FROM main.$pruned_links WHERE a=? OR b=?", [(r, r) for r, in rows])
        self._executemany("DELETE FROM main.$words WHERE rowid=(SELECT word_rowid FROM main.$word_rows WHERE ref=?)", rows)
        for table in ("consolidated", "memory", "catalog", "word_rows", "vectors", "external_units",
                      "external_sources", "revisions", "revision_links"):
            self._executemany(f"DELETE FROM main.${table} WHERE ref=?", rows)
        self._executemany("DELETE FROM main.$dependencies WHERE owner=?", rows)

    def _retire_external(self, source, refs):
        # Historical observations keep the surviving links and original ranks.
        # Authored prose can still be opened for inspection with stale evidence flags.
        dead = {ref for ref in self._affected(refs, history=False) if self._execute(
            "SELECT 1 FROM main.$catalog WHERE ref=? AND kind NOT IN ('note','context','concept')", (ref,)).fetchone()}
        self._executemany("INSERT INTO main.$retired_external VALUES(?,?)",
                            [(ref, source) for ref in dead])
        self._delete_records(dead)

    def _forget_plan(self, ref):
        affected = self._affected([ref])
        # Usage contains both the original question and structured references.
        # Only remove related rows. Unlinked free text needs separate review.
        related = [key for key, raw in self._execute("SELECT ref,data FROM main.$usage")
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
        self._executemany("DELETE FROM main.$pruned_links WHERE observation=?",
                          [(key,) for key in plan["usage"] + plan["retrievals"]])
        self._executemany("DELETE FROM main.$retired_external WHERE ref=?", [(r,) for r in plan["records"]])
        self._executemany("DELETE FROM main.$usage WHERE ref=?", [(key,) for key in plan["usage"]])
        self._executemany("DELETE FROM main.$fetches WHERE retrieval=?", [(key,) for key in plan["retrievals"]])
        self._executemany("DELETE FROM main.$retrievals WHERE ref=?", [(key,) for key in plan["retrievals"]])

    def _forget_record_plan(self, ref):
        target = self.get(ref)
        if not target:
            raise KeyError(ref)
        if target.kind == "passage" and (target.start is not None or target.external):
            ref = target.source
        # A revision can contain all the same material. Forget its entire family.
        return self._forget_plan(ref)

    def forget(self, ref, *, confirm=False):
        """Trusted host only. Preview the full lineage before approving removal."""
        if not confirm:
            return self._forget_record_plan(ref)
        with self.transaction():
            plan = self._forget_record_plan(ref)
            self._delete_plan(plan)
        return plan


class SQLiteStore(_SQLiteArchive):
    """One dedicated Adenosine database. Keep the connection on its owning thread."""

    def __init__(self, path, encoder=None):
        super().__init__(sqlite3.connect(path), encoder, prefix="")
        try:
            self.db.execute("PRAGMA secure_delete=ON")
            self._initialize_schema()
        except BaseException:
            self.close()
            raise

    def close(self):
        self.db.close()

    def audit(self):
        report = super().audit()
        report["integrity"] = self.db.execute("PRAGMA integrity_check").fetchone()[0]
        return report

    def backup(self, path):
        with Path(path).open("xb"):
            pass
        copy = sqlite3.connect(path)
        try:
            self.db.backup(copy)
        finally:
            copy.close()

    def forget(self, ref, *, confirm=False):
        if not confirm or self.db.in_transaction:
            return super().forget(ref, confirm=confirm)
        with self.transaction():
            plan = super().forget(ref, confirm=True)
            self._execute("INSERT INTO main.$words($words) VALUES('optimize')")
        self.db.execute("VACUUM")
        return plan


class LighthouseStore(_SQLiteArchive):
    """Adenosine storage inside the host connection's main SQLite database.

    Call initialize_schema from the host's schema setup. The host owns the
    connection and, outside autocommit, commits or rolls back its transactions.
    """

    def __init__(self, connection: sqlite3.Connection, encoder=None):
        super().__init__(connection, encoder, prefix="adenosine_")

    def initialize_schema(self):
        """Create or reconcile the Adenosine schema inside the current transaction."""
        self._initialize_schema()

    def _caller_commits(self):
        autocommit = getattr(self.db, "autocommit", None)
        return autocommit is False or (autocommit is not True and self.db.isolation_level is not None)

    def close(self):
        """The host retains ownership of the connection."""


class InMemoryStore(SQLiteStore):
    def __init__(self, encoder=None):
        super().__init__(":memory:", encoder)

    def __del__(self):
        if hasattr(self, "db"):
            self.close()
