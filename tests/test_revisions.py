import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from adenosine import ExternalSource, ExternalUnit, InMemoryStore, LighthouseStore, Memory, SQLiteStore


class RevisionTests(TestCase):
    def setUp(self):
        self.now = "2026-01-01"
        self.store = InMemoryStore()
        self.addCleanup(self.store.close)
        self.memory = self.session()

    def session(self, **kwargs):
        return Memory(self.store, clock=lambda: self.now, **kwargs)

    def test_l1_keeps_paginated_revisions_separate_from_directory(self):
        self.memory.write_concept("work/atlas.md", "Atlas", "Planning")
        spacious = self.session(l1_token_budget=1800, l1_character_budget=7000)
        body = "x" * 6400
        self.assertEqual(spacious.write("L1", body, expected_revision=0), "L1")
        first = spacious.read()
        self.assertEqual(first.record.content, body[:4000])
        self.assertEqual(spacious.read(offset=first.next_offset).record.content, body[4000:])
        self.assertIn("[work/atlas.md] Atlas", first.directory[0])
        with self.assertRaises(ValueError):
            self.memory.read()
        spacious.write("L1", "Edited", expected_revision=1)
        restored = spacious.restore_revision("L1", 1, expected_revision=2)
        self.assertEqual((restored.revision, restored.content), (3, body))
        self.assertEqual([r.revision for r in spacious.revision_history("L1")], [3, 2, 1])
        self.assertEqual(self.memory.read_revision("L1", 1, offset=4000).record.content, body[4000:])

    def test_concept_retirement_dated_reads_and_capture(self):
        ref = "projects/atlas.md"
        body = "Initial zircon plan\n\n" + "Details. " * 10500
        created = self.memory.write_concept(ref, "Atlas", body, expected_revision=0)
        self.assertEqual((created.revision, created.flags), (1, ("unconfirmed",)))
        page = self.memory.search("zircon", kind="concept")[0]
        self.assertEqual(len(page.record.content), 4000)
        self.assertEqual(page.next_offset, 4000)
        self.now = "2026-01-02"
        self.memory.write_concept(ref, "Atlas", "Updated sapphire plan", expected_revision=1)
        with self.assertRaises(ValueError):
            self.memory.write_concept(ref, "Atlas", "Lost update", expected_revision=1)
        hit, = self.memory.search("zircon", as_of="2026-01-01", kind="concept")
        self.assertEqual(hit.record.revision, 1)
        self.assertEqual(self.memory.read(ref, as_of="2026-01-01", offset=4000).record.content, body[4000:8000])
        result = self.memory.fetch("sapphire", conversation_id="thread", turn_id="1")
        hit, = result.hits
        event = dict(self.store.fetches())[result.fetch_id]
        self.assertEqual((hit.record.ref, hit.record.revision), (ref, 2))
        self.assertIn("unconfirmed", hit.record.flags)
        self.assertEqual(event["states"][0]["revision"], 2)
        self.assertEqual(event["delivered"][0]["revision"], 2)
        retired = self.memory.retire_concept(ref, expected_revision=2)
        self.assertEqual(retired.revision, 3)
        self.assertIn("retired", retired.flags)
        self.store.rebuild()
        self.assertFalse(self.memory.search("sapphire", kind="concept"))
        self.assertNotIn(ref, self.memory.read("L2").record.content)
        self.assertIn(ref, self.memory.read("L2", history=True).record.content)
        self.assertFalse(self.memory.fetch(ref).hits)
        restored = self.memory.restore_revision(ref, 2, expected_revision=3)
        self.assertEqual((restored.revision, restored.content), (4, "Updated sapphire plan"))

    def test_private_history_and_historical_evidence_are_scoped(self):
        private = self.session(private_topic="private")
        ref = "projects/private.md"
        private.write_concept(ref, "Private", "Confidential merger")
        self.assertFalse(self.memory.search("merger", kind="concept"))
        self.assertFalse(self.memory.fetch(ref).hits)
        self.assertNotIn(ref, self.memory.read("L2").record.content)
        self.assertNotIn(ref, " ".join(private.read("L1").directory))
        for action in (lambda: self.memory.revision_history(ref),
                       lambda: self.memory.read_revision(ref, 1),
                       lambda: self.memory.restore_revision(ref, 1),
                       lambda: self.memory.write_concept(ref, "Colliding", "Overwrite"),
                       lambda: self.memory.write("L1", "Overview", evidence=[ref])):
            with self.assertRaises(KeyError):
                action()
        for reserved in ("L1", "L2", "topic:projects", "state:123", "ev:fake", "fetch:early"):
            with self.assertRaises(ValueError):
                private.write_concept(reserved, "Collision", "Text")

    def test_external_evidence_can_go_stale_and_forget_reaches_old_revisions(self):
        external = ExternalSource("test", "document", "atlas.md")
        attrs = dict(title="Zircon", date=self.now, author="host", fidelity="verbatim")
        source = self.store.index_external(external, "one", [ExternalUnit("a", "a", "Zircon")], **attrs)
        passage, = self.store.evidence(source)
        ref = "atlas.md"
        self.memory.write_concept(ref, "Zircon", "Zircon synthesis", evidence=[passage])
        self.assertEqual([hit.record.ref for hit in self.memory.fetch("Zircon").hits], [ref])
        self.store.index_external(external, "two", [ExternalUnit("a", "a", "Sapphire")], **attrs)
        self.assertIn("stale", self.memory.read(ref).record.flags)
        self.assertFalse(self.memory.fetch(ref).hits)
        self.memory.write_concept(ref, "Sapphire", "Unrelated update", expected_revision=1)
        self.memory.write("L1", "Focus", evidence=[ref])
        preview = self.store.forget(source)
        self.assertTrue({ref, "L1", passage}.issubset(preview["records"]))
        self.store.forget(source, confirm=True)
        for forgotten in ("L1", ref):
            with self.assertRaises(KeyError):
                self.memory.revision_history(forgotten)

    def test_legacy_l1_adoption_and_revision_guard_after_restart(self):
        with TemporaryDirectory() as folder:
            path = Path(folder, "memory.sqlite")
            with SQLiteStore(path) as store:
                with store.db:
                    store.db.execute("INSERT INTO memory VALUES(?,?)", ("L1", '{"ref":"L1",'
                                     '"content":"Legacy focus","kind":"context","date":"2020-01-01"}'))
            with SQLiteStore(path) as first, SQLiteStore(path) as second:
                memory = Memory(first, clock=lambda: self.now)
                other = Memory(second, clock=lambda: self.now)
                self.assertEqual(memory.read().record.revision, 1)
                self.assertEqual(memory.read_revision("L1", 1).record.content, "Legacy focus")
                memory.write("L1", "New focus", expected_revision=1)
                with self.assertRaises(ValueError):
                    other.write("L1", "Stale edit", expected_revision=1)
                self.assertEqual(other.read().record.content, "New focus")

    def test_lighthouse_revisions_stay_within_host_transaction(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        store = LighthouseStore(db)
        store.initialize_schema()
        db.commit()
        memory = Memory(store, clock=lambda: self.now)
        memory.write_concept("atlas.md", "Atlas", "Committed")
        db.commit()
        memory.write_concept("atlas.md", "Atlas", "Pending", expected_revision=1)
        db.rollback()
        fresh = Memory(LighthouseStore(db), clock=lambda: self.now)
        self.assertEqual(fresh.read("atlas.md").record.content, "Committed")
        self.assertEqual([r.revision for r in fresh.revision_history("atlas.md")], [1])
        self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='revisions'").fetchone())
