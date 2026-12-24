"""Local archive. Rebuild indexes without touching memory, usage or consolidation progress."""
from collections import Counter
import calendar
from contextlib import nullcontext
from heapq import nlargest
import json
from pathlib import Path
import sqlite3

from .records import Record, day, identifier, label, passages, strings

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory(ref TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS usage(ref TEXT PRIMARY KEY, day TEXT NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS retrievals(
    seq INTEGER PRIMARY KEY, ref TEXT NOT NULL UNIQUE, conversation_id TEXT NOT NULL,
    turn_id TEXT NOT NULL, position INTEGER NOT NULL, timestamp TEXT NOT NULL,
    prompt TEXT NOT NULL, direct TEXT NOT NULL,
    UNIQUE(conversation_id, turn_id), UNIQUE(conversation_id, position));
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
CREATE TABLE IF NOT EXISTS vectors(ref TEXT PRIMARY KEY, model TEXT, value BLOB);
"""


def decode(data):
    return Record(**json.loads(data))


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
        elif encoder is not None:
            with self.db:
                self._embed()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        self.db.close()

    def get(self, ref):
        row = self.db.execute("SELECT data FROM memory WHERE ref=?", (ref,)).fetchone()
        return decode(row[0]) if row else None

    def records(self):
        for data, in self.db.execute("SELECT data FROM memory ORDER BY ref"):
            yield decode(data)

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
        self.db.execute("INSERT INTO words VALUES(?,?,?)", (r.ref, metadata(r), body))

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
                self.db.execute("DELETE FROM words WHERE ref=?", (r.ref,))
                self.db.execute("DELETE FROM vectors WHERE ref=?", (r.ref,))
        self.db.execute("INSERT OR REPLACE INTO memory VALUES (?,?)", (r.ref, r.dump()))
        self._index(r)

    def put(self, record):
        # A consolidation transaction owns all state writes for one passage.
        with nullcontext() if self.db.in_transaction else self.db:
            self._save(record)
            if record.kind != "context":
                self._embed([record])

    def ingest(self, content, *, title, date, media, fidelity, author, origin="",
               people=(), topics=(), private_topic=None, replaces=None):
        """Trusted capture only. Store an immutable snapshot, even for a mutable file."""
        if not isinstance(content, str) or not content.strip():
            raise ValueError("A source needs text")
        if fidelity not in ("verbatim", "summary", "model"):
            raise ValueError("Specify verbatim, summary or model")
        if replaces is not None:
            old = self.get(replaces)
            if (not old or old.kind != "source" or old.private_topic != private_topic
                    or (old.date and day(date) < old.date)):
                raise ValueError("Expected a prior source in the same scope")
        ref = identifier("src")
        source = Record(ref, content, "source", date=day(date), private_topic=private_topic,
                        title=label(title, 240), media=label(media), author=label(author),
                        origin=label(origin, 600) if origin else ref, fidelity=fidelity,
                        people=strings(people), topics=strings(topics), replaces=replaces)
        with self.db:
            rows = [source, *passages(source)]
            for row in rows:
                self._save(row)
            self._embed(rows)
        return ref

    def evidence(self, source):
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
        with self.db:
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

    def retrievals(self, *, until="9999-12-31", include_prompt=True):
        """Replay public turns in capture order. Prompts stay out of the association graph."""
        sql = """SELECT ref, conversation_id, turn_id, position, timestamp, direct,
                 CASE WHEN ? THEN prompt END FROM retrievals WHERE substr(timestamp,1,10)<=? ORDER BY seq"""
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
        condition = "(c.privacy IS NULL OR c.privacy=?) AND c.day<=?"
        values = [private, until]
        if kind:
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
            if any(not self.get(ref) for ref in r.evidence):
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

    def forget(self, ref, *, confirm=False):
        """Trusted host only. Preview the full lineage before approving removal."""
        target = self.get(ref)
        if not target:
            raise KeyError(ref)
        if target.kind == "passage" and target.start is not None:
            ref = target.source
        # A revision can contain all the same material. Forget its entire family.
        affected = {ref}
        pending = [ref]
        while pending:
            key = pending.pop()
            for linked, in self.db.execute("""
                SELECT ref FROM catalog WHERE parent=? OR replaces=?
                UNION SELECT replaces FROM catalog WHERE ref=? AND replaces IS NOT NULL
                UNION SELECT owner FROM dependencies WHERE target=?""", (key, key, key, key)):
                if linked not in affected:
                    pending.append(linked)
                    affected.add(linked)
        # Usage contains both the original question and structured references.
        # Only remove related rows. Unlinked free text needs separate review.
        related = [key for key, raw in self.db.execute("SELECT ref,data FROM usage")
                   if affected.intersection(json.loads(raw)["looked_up"])]
        turns = [key for key, event in self.retrievals(include_prompt=False)
                 if affected.intersection(event["direct"])]
        plan = {"records": sorted(affected), "usage": sorted(related), "retrievals": sorted(turns)}
        if not confirm:
            return plan
        with self.db:
            self.db.executemany("DELETE FROM consolidated WHERE ref=?", [(r,) for r in affected])
            self.db.executemany("DELETE FROM memory WHERE ref=?", [(r,) for r in affected])
            self.db.executemany("DELETE FROM usage WHERE ref=?", [(key,) for key in related])
            self.db.executemany("DELETE FROM retrievals WHERE ref=?", [(key,) for key in turns])
            self._reindex(False)
            self.db.execute("INSERT INTO words(words) VALUES('optimize')")
        self.db.execute("VACUUM")
        return plan


class InMemoryStore(SQLiteStore):
    def __init__(self, encoder=None):
        super().__init__(":memory:", encoder)

    def __del__(self):
        if hasattr(self, "db"):
            self.close()
