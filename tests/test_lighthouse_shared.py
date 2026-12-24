"""Opt-in integration with Lighthouse's real schema in an isolated temporary library."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from adenosine import ExternalSource, LighthouseStore, Memory
from adenosine.units import transcript_units
from adenosine.lighthouse import TranscriptAdapter, index_transcript


@unittest.skipUnless(os.environ.get("ADENOSINE_TEST_LIGHTHOUSE") == "1",
                     "Put Lighthouse on PYTHONPATH and set ADENOSINE_TEST_LIGHTHOUSE=1")
class SharedLibraryTests(unittest.TestCase):
    def test_real_transcript_store(self):
        from transcript_store import TranscriptStore

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            host = TranscriptStore(root)
            text = "Human: Anima?\nAssistant: January."
            item = host.save(dict(title="Interview", tags=["career"], content=text))
            transcript_id = item["id"]

            def sync(store, expected):
                return index_transcript(store, host, transcript_id, author="demo",
                                        fidelity="model", expected_revision=expected)

            def schema(db):
                return dict(db.execute("SELECT name, sql FROM sqlite_master"))

            with host._db() as db:
                original = schema(db)
                self.assertIs(db.row_factory, sqlite3.Row)
                db.execute("BEGIN IMMEDIATE")
                store = LighthouseStore(db)
                store.initialize_schema()
                added = schema(db).keys() - original.keys()
                self.assertTrue(added)
                self.assertFalse([k for k in added if not k.startswith(
                    ("adenosine_", "sqlite_autoindex_adenosine_"))])
                db.rollback()
                self.assertEqual(schema(db), original)
                db.execute("BEGIN IMMEDIATE")
                store.initialize_schema()
                source = sync(store, None)
                first, = store.evidence(source)
                self.assertEqual(store.get(source).content, "")

            # Lighthouse writes a new revision and updates its own FTS triggers.
            host.save(dict(revision=item["revision"],
                           content=text + "\nHuman: Salary?\nAssistant: $200k."), id=transcript_id)
            with host._db() as db:
                store = LighthouseStore(db)
                db.execute("BEGIN IMMEDIATE")
                self.assertEqual(sync(store, "1"), source)
                self.assertEqual(store.evidence(source)[0], first)
                memory = Memory(store, external_adapters={
                    ("lighthouse", "transcript"): TranscriptAdapter(host)})
                self.assertEqual(len(memory.expand(first)), 2)
                for number, query in enumerate(("Anima", "Salary")):
                    memory.fetch(query, conversation_id="career", turn_id=str(number))
                self.assertEqual(len(memory.clusters()), 1)
                memory.write("L1", "Current interview", expected_revision=0)
                memory.write_concept("projects/career.md", "Interview", "January call",
                                     evidence=[first], expected_revision=0)
                self.assertEqual(len(memory.revision_history("projects/career.md")), 1)
                db.rollback()
                for key in ("L1", "projects/career.md"):
                    self.assertIsNone(store.get(key))
                    with self.assertRaises(KeyError):
                        memory.revision_history(key)
                self.assertEqual(store.evidence(source), [first])
                self.assertFalse(list(store.fetches()))
                self.assertFalse(memory.search("salary"))

            with host._db() as db:
                db.execute("BEGIN IMMEDIATE")
                store = LighthouseStore(db)
                sync(store, "1")
                self.assertTrue(Memory(store).fetch("salary").hits)
                self.assertEqual(store.audit()["broken"], [])
                self.assertTrue(original.items() <= schema(db).items())

            # Supply a delta directly when Lighthouse has not committed its text yet.
            with host._db() as db:
                db.execute("BEGIN IMMEDIATE")
                text = host.read(transcript_id)["content"] + "\nHuman: Authority?\nAssistant: Release veto."
                db.execute("UPDATE transcripts SET content=?, chars=?, revision=3 WHERE id=?",
                           (text, len(text), transcript_id))
                store = LighthouseStore(db)
                store.index_external(ExternalSource("lighthouse", "transcript", transcript_id),
                                     "3", [list(transcript_units(text))[-1]], expected_revision="2",
                                     title=item["title"], topics=item["tags"], author="demo",
                                     date=item["updated_at"][:10], fidelity="model")
                self.assertTrue(Memory(store).fetch("veto").hits)
                self.assertTrue(db.in_transaction)
                db.rollback()
                self.assertFalse(Memory(store).fetch("veto").hits)
            # A rejected index update rolls back just the operation.
            with host._db() as db:
                db.execute("UPDATE transcripts SET title=? WHERE id=?", ("Updated title", transcript_id))
                store = LighthouseStore(db)
                with self.assertRaises(ValueError):
                    sync(store, "stale")
                self.assertTrue(db.in_transaction)
                self.assertEqual(store.get(source).external.revision, "2")
            self.assertEqual(host.read(transcript_id)["title"], "Updated title")
            self.assertFalse(host.search("veto")["transcripts"])
            self.assertEqual(host.search("salary")["transcripts"][0]["id"], transcript_id)
            self.assertEqual(host.read(transcript_id)["revision"], 2)
