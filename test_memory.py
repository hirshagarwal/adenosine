import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from memory import Memory, Record
from stores import InMemoryStore, SQLiteStore


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore()
        self.seed()

    def seed(self):
        self.store.put(Record("invite", "Northstar interview Tuesday", "source",
                              source="Recruiter", date="2026-01-01"))
        self.store.put(Record("school", "Tuesday pickup", "source", private_topic="family"))
        self.agent = Memory(self.store)

    def test_context(self):
        self.assertEqual(self.agent.read().record.content, "")
        self.agent.write("L1", "Tuesday [invite]")
        self.agent.write("L1", "Wednesday preferred. Reply status unknown.")
        fresh = Memory(self.store)
        self.assertEqual(fresh.read().record.content, "Wednesday preferred. Reply status unknown.")
        fresh.write("L1", "Other project")
        self.assertFalse(fresh.search("Wednesday"))
        hit = fresh.search("Northstar interview", 1)[0]
        self.assertEqual(fresh.read(hit.record.ref).record.date, "2026-01-01")

    def test_budget(self):
        self.agent.write("L1", "saved")
        for agent, text in [(self.agent, "x" * 2001), (Memory(self.store, count_tokens=len), "x" * 501)]:
            with self.assertRaises(ValueError):
                agent.write("L1", text)
            self.assertEqual(agent.read().record.content, "saved")

    def test_privacy(self):
        with self.assertRaises(KeyError):
            self.agent.read("school")
        self.assertFalse(self.agent.search("school"))
        self.assertFalse(Memory(self.store, private_topic="health").search("pickup"))
        private = Memory(self.store, private_topic="family", approved_note="schedule")
        self.assertEqual(private.search("pickup")[0].record.ref, "school")
        with self.assertRaises(PermissionError):
            private.write("L1", "pickup")
        private.write("schedule", "pickup")
        self.assertFalse(self.agent.search("pickup"))
        with self.assertRaises(PermissionError):
            Memory(self.store, approved_note="schedule").write("schedule", "replace")

    def test_authorization(self):
        with self.assertRaises(PermissionError):
            self.agent.write("note", "temporary")
        approved = Memory(self.store, approved_note="note")
        approved.write("note", "first")
        with self.assertRaises(PermissionError):
            approved.write("note", "again")
        self.assertEqual(self.agent.read("note").record.content, "first")
        with self.assertRaises(PermissionError):
            Memory(self.store, approved_note="invite").write("invite", "changed")

    def test_evidence(self):
        self.store.put(Record("later", "Northstar interview Friday", "summary", source="update"))
        self.store.put(Record("another", "Northstar conference", "source"))
        results = self.agent.search("Northstar interview", 2)
        self.assertEqual([r.record.kind for r in results], ["source", "summary"])
        self.assertEqual(results[1].record.source, "update")
        with self.assertRaises(KeyError):
            self.agent.read("update")

    def test_paging(self):
        text = "abc " * 1300 + "needle"
        self.store.put(Record("long", text, "passage"))
        hit = self.agent.search("needle")[0]
        self.assertIn("needle", hit.record.content)
        self.assertLessEqual(len(hit.record.content), 320)
        self.assertTrue(self.agent.read("long", offset=hit.offset).record.content.startswith(hit.record.content))
        first = self.agent.read("long")
        self.assertEqual(first.record.content + self.agent.read("long", offset=first.next_offset).record.content, text)


class SQLiteTests(MemoryTests):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "pilot.db"
        self.store = SQLiteStore(self.path)
        self.addCleanup(self.store.close)
        self.seed()

    def test_reopen(self):
        self.agent.write("L1", "Wednesday [invite]")
        self.store.close()
        other = SQLiteStore(self.path)
        self.addCleanup(other.close)
        self.assertEqual(Memory(other).read().record.content, "Wednesday [invite]")
        self.assertEqual(Memory(other).search("Northstar")[0].record.ref, "invite")
