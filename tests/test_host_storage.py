import json
import sqlite3
import unittest

from adenosine import ExternalSource, ExternalUnit, LighthouseStore, Memory
from adenosine.consolidation import consolidate, get_pending_passages


DAY = "2026-01-15"


class HostStorageTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE memory(body TEXT)")
        self.db.execute("CREATE TABLE words(body TEXT)")
        self.db.execute("CREATE INDEX topics ON memory(body)")
        self.store = LighthouseStore(self.db)
        self.memory = Memory(self.store, clock=lambda: DAY)

    def ingest(self, content):
        return self.store.ingest(content, date=DAY, title="Meeting", media="chat",
                                 fidelity="verbatim", author="host")

    def test_schema_setup_is_explicit_and_follows_host_rollback(self):
        self.assertIsNone(self.db.execute("""
            SELECT name FROM sqlite_master WHERE name='adenosine_memory'
            """).fetchone())
        with self.assertRaisesRegex(RuntimeError, "abort"), self.db:
            self.store.initialize_schema()
            self.assertTrue(self.db.in_transaction)
            self.db.execute("INSERT INTO memory VALUES ('also rolled back')")
            self.ingest("Dated meeting")
            raise RuntimeError("abort")

        self.assertEqual(self.db.execute("SELECT count(*) FROM memory").fetchone()[0], 0)
        self.assertIsNone(self.db.execute("""
            SELECT name FROM sqlite_master WHERE name='adenosine_memory'
            """).fetchone())
        with self.db, self.store:
            self.store.initialize_schema()
            ref = self.ingest("Dated meeting")
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.store.get(ref).content, "Dated meeting")
        self.assertIs(self.db.row_factory, sqlite3.Row)

    def test_nested_consolidation_failure_leaves_host_and_prior_writes_intact(self):
        with self.db:
            self.store.initialize_schema()

        class BrokenEncoder:
            name = "broken"
            calls = 0

            def encode(self, texts):
                self.calls += 1
                if self.calls == 2:
                    raise RuntimeError("embedding failed")
                return [b"vector" for _ in texts]

        with self.db:
            self.db.execute("INSERT INTO memory VALUES ('host entry')")
            source = self.ingest("Mia: Bring the map.")
            self.store.encoder = BrokenEncoder()
            facts = [
                dict(topic="Meeting", item="Mia", fact="Equipment", content="Bring the map."),
                dict(topic="Meeting", item="Mia", fact="Task", content="Review the map."),
            ]
            with self.assertRaisesRegex(RuntimeError, "embedding failed"):
                consolidate(self.store, lambda _: json.dumps(facts))
            self.assertTrue(self.db.in_transaction)
            self.assertFalse(list(self.store.states(None)))
            self.assertEqual([r.ref for r in get_pending_passages(self.store)], self.store.evidence(source))
            self.store.encoder = None
            self.assertEqual(len(consolidate(self.store, lambda _: json.dumps(facts))), 2)

        self.assertEqual(self.db.execute("SELECT body FROM memory").fetchone()[0], "host entry")
        self.assertEqual(len(list(self.store.states(None))), 2)

    def test_namespaced_search_and_maintenance_leave_host_objects_alone(self):
        self.db.execute("PRAGMA secure_delete=OFF")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("CREATE TEMP TABLE adenosine_memory(body TEXT)")
        statements = []
        self.db.set_trace_callback(statements.append)
        with self.db:
            self.db.execute("INSERT INTO words VALUES ('host text')")
            self.store.initialize_schema()
            self.store.initialize_schema()
            identity = ExternalSource("lighthouse", "transcript", "example")
            unit = ExternalUnit("exchange", "span:0", "Mia: Bring the compass.")
            ref = self.store.index_external(identity, "1", [unit], title="Meeting",
                                            author="host", date=DAY, fidelity="verbatim")
            evidence, = self.store.evidence(ref)
            self.store.rebuild()
            self.assertFalse(self.store.audit()["broken"])
            self.assertEqual(self.memory.search("compass", kind="passage")[0].record.ref, evidence)
            self.store.forget(ref, confirm=True)
            self.assertFalse(self.memory.search("compass", kind="passage"))

        self.db.set_trace_callback(None)
        self.assertFalse(any(sql.lstrip().upper().startswith(("PRAGMA ", "VACUUM", "ATTACH"))
                             for sql in statements))
        self.assertEqual(self.db.execute("SELECT body FROM words").fetchone()[0], "host text")
        self.assertEqual(self.db.execute("PRAGMA secure_delete").fetchone()[0], 0)
        self.assertEqual(self.db.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_autocommit_connection_respects_an_explicit_transaction(self):
        db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(db.close)
        store = LighthouseStore(db)
        store.initialize_schema()
        self.assertFalse(db.in_transaction)
        memory = Memory(store)
        memory.write("L1", "Committed")
        self.assertFalse(db.in_transaction)
        db.execute("BEGIN")
        memory.write("L1", "Temporary")
        self.assertTrue(db.in_transaction)
        db.rollback()
        self.assertEqual(memory.read().record.content, "Committed")
