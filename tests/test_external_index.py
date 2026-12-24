import json
from pathlib import Path
import tempfile
import unittest

from adenosine import InMemoryStore, Memory, SQLiteStore
from adenosine.consolidation import consolidate, get_pending_passages
from adenosine.records import ExternalSource, ExternalUnit, Turn


class ExternalIndexTest(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore()
        self.memory = Memory(self.store, clock=lambda: "2026-01-10")
        self.source = ExternalSource("host", "chat", "thread-1")
        self.units = [
            ExternalUnit("a", "span:0", "alpha quartz"),
            ExternalUnit("b", "span:12", "beta amber"),
            ExternalUnit("c", "span:22", "gamma jade"),
        ]

    def tearDown(self):
        self.store.close()

    def index(self, revision, units, **kwargs):
        return self.store.index_external(
            self.source, revision, units, title="Original", author="Host",
            date="2026-01-10", fidelity=kwargs.pop("fidelity", "verbatim"), **kwargs)

    def links(self, ref):
        return json.loads(self.memory.read("links:" + ref).record.content)

    def test_append_does_not_encode_unchanged_units_or_clear_links(self):
        class Encoder:
            name = "tracking"

            def __init__(self):
                self.texts = []

            def encode(self, texts):
                self.texts.extend(texts)
                return [b"example"] * len(texts)

        encoder = self.store.encoder = Encoder()
        source = self.index("1", self.units[:2], replace=True)
        a, b = self.store.evidence(source)
        for _ in range(2):
            self.memory.write("use", "Relevant", looked_up=[a, b], helpful=[a, b])
        self.assertEqual(self.links(a)[0][0], b)
        encoder.texts.clear()
        self.assertEqual(self.index("2", [self.units[2]], expected_revision="1"), source)
        self.assertEqual(self.store.evidence(source)[:2], [a, b])
        self.assertEqual(encoder.texts, ["Original gamma jade"])
        self.assertEqual(self.links(a)[0][0], b)
        self.assertEqual(self.store.get(a).external.revision, "2")
        self.assertEqual(self.store.get(source).content, "")
        self.assertFalse(self.memory.read(source).record.quotable)
        self.assertEqual(self.memory.search("quartz", semantic=False)[0].record.ref, a)
        self.assertFalse(self.store.audit()["broken"])

    def test_full_sync_moves_unchanged_units_and_removes_stale_evidence(self):
        source = self.index("1", self.units, replace=True)
        a, b, c = self.store.evidence(source)
        claim = self.memory.write("state", "Quartz", topic="Minerals", item="Alpha",
                                  fact="Class", evidence=[a])
        self.memory.write("L1", "Focus", evidence=[claim])
        note_memory = Memory(self.store, approved_note="note")
        note_memory.write("note", "Authored sample", evidence=[a])
        for _ in range(2):
            self.memory.write("use", "Minerals", looked_up=[a, b, c], helpful=[a, b, c])
        self.index("2", [ExternalUnit("c", "span:0", "gamma jade"),
                         ExternalUnit("a", "span:10", "alpha onyx"), self.units[1]], replace=True)
        cc, aa, bb = self.store.evidence(source)
        self.assertEqual((cc, bb), (c, b))
        self.assertNotEqual(aa, a)
        self.assertEqual(self.store.get(c).external.locator, "span:0")
        for retired in (a, claim):
            with self.assertRaises(KeyError):
                self.memory.read(retired)
            self.assertNotIn(retired, [hit.record.ref for hit in
                                      self.memory.search(retired, history=True, semantic=False)])
        self.assertFalse(self.memory.search("quartz", history=True, semantic=False))
        self.assertFalse(self.memory.search("Authored sample", semantic=False))
        self.assertIn("stale", self.memory.read("note").record.flags)
        self.assertIn("stale", self.memory.read("L1").record.flags)
        self.assertEqual([ref for ref, _ in self.links(b)], [c])
        self.index("3", [], removed=["b"])
        self.assertEqual(self.store.evidence(source), [c, aa])
        self.index("4", [], replace=True)
        self.assertEqual(self.store.evidence(source), [])
        self.assertEqual(self.store.get(source).external.revision, "4")
        self.assertFalse(self.store.audit()["broken"])
        self.assertEqual(self.store.audit()["integrity"], "ok")

    def test_revision_guard_and_transaction_rollback(self):
        source = self.index("1", self.units[:1], replace=True)
        original, = self.store.evidence(source)
        self.assertEqual(self.index("1", self.units[:1], replace=True), source)
        for args in (
            dict(revision="2", units=self.units[1:], expected_revision="wrong"),
            dict(revision="1", units=[ExternalUnit("a", "span:0", "edited")]),
            dict(revision="1", units=self.units[1:]),
            dict(revision="1", units=[], removed=["a"]),
            dict(revision="2", units=[], removed="a"),
            dict(revision="2", units=self.units[1:], fidelity="model"),
        ):
            with self.assertRaises((ValueError, TypeError)):
                self.index(**args)
        self.assertEqual(self.store.evidence(source), [original])
        self.assertEqual(self.store.get(original).external.revision, "1")

        class Broken:
            name = "broken"

            def encode(self, texts):
                raise RuntimeError("Embedding failed")

        self.store.encoder = Broken()
        with self.assertRaises(RuntimeError):
            self.index("2", [ExternalUnit("a", "span:0", "edited")])
        self.assertEqual(self.store.evidence(source), [original])
        self.assertEqual(self.store.get(source).external.revision, "1")
        self.assertEqual(self.store.get(original).content, "alpha quartz")

    def test_remove_external_is_scoped_and_removes_prior_observations(self):
        public = self.index("1", self.units[:1])
        private = self.index("1", self.units[1:], private_topic="Work")
        p, = self.store.evidence(public)
        x, y = self.store.evidence(private)
        use = self.memory.write("use", "Recall", looked_up=[p], helpful=[p])
        self.assertFalse(self.memory.search("amber", semantic=False))
        with self.assertRaises(KeyError):
            self.memory.read(x)
        self.assertEqual(Memory(self.store, private_topic="Work").read(x).record.ref, x)
        self.index("2", [], removed=["a"])
        with self.assertRaises(ValueError):
            self.store.remove_external(self.source, expected_revision="1")
        removed = self.store.remove_external(self.source, expected_revision="2")
        self.assertEqual(set(removed["records"]), {public, p})
        self.assertEqual(removed["usage"], [use])
        self.assertFalse(list(self.store.uses()))
        self.assertIsNone(self.store.get(public))
        self.assertIsNone(self.store.remove_external(self.source))
        self.assertEqual(self.store.evidence(private), [x, y])
        self.assertEqual(Memory(self.store, private_topic="Work").read(x).record.ref, x)

    def test_consolidation_survives_append_and_backup_rebuild(self):
        source = self.index("1", self.units[:1])
        old, = self.store.evidence(source)

        def complete(_):
            self.index("2", self.units[1:])
            return '[{"topic":"Minerals","item":"Alpha","fact":"Class","content":"Quartz"}]'

        state, = consolidate(self.store, complete)
        self.assertEqual(self.store.get(state).evidence, (old,))
        self.assertEqual([r.external.revision for r in get_pending_passages(self.store)], ["2", "2"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "external.db"
            self.store.backup(path)
            with SQLiteStore(path) as rebuilt:
                rebuilt.rebuild()
                self.assertEqual(rebuilt.evidence(source), self.store.evidence(source))
                self.assertEqual(rebuilt.get(old), self.store.get(old))
                self.assertFalse(rebuilt.audit()["broken"])

    def test_unit_turn_offsets_are_local(self):
        self.assertEqual(ExternalUnit("a", "m1", "abc", [Turn("Human", 0, 3)]).turns,
                         (Turn("Human", 0, 3),))
        with self.assertRaises(ValueError):
            ExternalUnit("a", "m1", "abc", [Turn("Human", 1, 4)])
        with self.assertRaises(ValueError):
            ExternalUnit("a", "m1", "abc", [Turn("Human", 0, 2), Turn("Assistant", 1, 3)])

    def test_existing_fts_rows_are_mapped_on_open(self):
        source = self.store.ingest("Managed quartz", title="Managed", date="2026-01-10",
                                   media="note", fidelity="verbatim", author="Host")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "legacy.db"
            self.store.backup(path)
            with SQLiteStore(path) as before:
                before.db.execute("DROP TABLE word_rows")
            with SQLiteStore(path) as after:
                self.assertEqual(Memory(after).search("quartz", semantic=False)[0].record.source, source)
                after.forget(source, confirm=True)
                self.assertEqual(after.db.execute("SELECT count(*) FROM words").fetchone(), (0,))
