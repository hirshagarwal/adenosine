import json
from pathlib import Path
import tempfile
import unittest

from adenosine import InMemoryStore, Memory, SQLiteStore
from adenosine.consolidation import consolidate, get_pending_passages


GOAL = dict(topic="Career", item="Mia", fact="Goal", content="Mia wants a new job.")


def capture(store, text="Mia: I want a new job.", **kwargs):
    return store.ingest(text, title="Chat", author="test", media="chat", fidelity="verbatim",
                        date=kwargs.pop("date", "2026-02-01"), **kwargs)


class ConsolidationTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore()
        self.addCleanup(self.store.close)
        self.memory = Memory(self.store)

    def test_bottom_up_with_an_existing_focus(self):
        self.memory.write("L1", "Prepare for investor meeting")
        source = capture(self.store)

        def complete(prompt):
            self.assertIn("Mia: I want a new job.", prompt)
            self.assertNotIn("Prepare for investor meeting", prompt)
            self.assertFalse(self.store.db.in_transaction)
            return json.dumps([GOAL])

        ref, = consolidate(self.store, complete, author="test-model")
        fact = self.memory.read(ref).record
        self.assertEqual(fact.content, GOAL["content"])
        self.assertEqual(fact.evidence, tuple(self.store.evidence(source)))
        self.assertEqual(fact.author, "test-model")
        self.assertEqual(fact.date, "2026-02-01")
        self.assertEqual(self.memory.read(fact.evidence[0]).record.source, source)
        self.assertIn(ref, self.memory.read("topic:Career").record.content)
        self.assertEqual(self.memory.read().record.content, "Prepare for investor meeting")
        self.assertIn("Career", self.memory.read().directory[0])
        self.assertEqual(self.memory.search("job", kind="state")[0].record.ref, ref)
        self.assertFalse(consolidate(self.store, self.fail))

    def test_empty_result_and_batch_progress_survive_rebuild_and_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.db"
            with SQLiteStore(path) as store:
                source = capture(store, "Mia: Hello!\nJoe: Hi!")
                self.assertEqual(consolidate(store, lambda _: "[]", limit=1), [])
                store.rebuild()
            with SQLiteStore(path) as store:
                passage, = get_pending_passages(store)
                self.assertEqual(passage.speaker, "Joe")
                consolidate(store, lambda _: "[]")
                self.assertFalse(get_pending_passages(store))
                store.forget(source, confirm=True)
                self.assertEqual(store.db.execute("SELECT * FROM consolidated").fetchall(), [])

    def test_private_scope_requires_explicit_selection(self):
        capture(self.store, "Mia: Secret plan", private_topic="work")
        capture(self.store, "Mia: Another secret", private_topic="family")
        capture(self.store)
        prompts = []

        def model(prompt):
            prompts.append(prompt)
            return json.dumps([GOAL])

        public, = consolidate(self.store, model)
        private, = consolidate(self.store, model, private_topic="work")
        self.assertEqual(len(prompts), 2)
        self.assertNotIn("Secret plan", prompts[0])
        self.assertIn("Secret plan", prompts[1])
        self.assertNotIn("Another secret", "".join(prompts))
        self.assertEqual(self.store.get(private).private_topic, "work")
        self.assertNotEqual(public, private)
        with self.assertRaises(KeyError):
            self.memory.read(private)

    def test_reject_invalid_output_and_retry(self):
        capture(self.store)
        for reply in ("invalid", "{}", json.dumps([GOAL] * 9),
                      json.dumps([GOAL, dict(GOAL, evidence=["other"])]),
                      json.dumps([dict(GOAL, content=" ")])):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                consolidate(self.store, lambda _: reply)
            self.assertFalse(list(self.store.states(None)))
            self.assertEqual(len(get_pending_passages(self.store)), 1)
        self.assertEqual(len(consolidate(self.store, lambda _: json.dumps([GOAL]))), 1)

    def test_partial_failure_rolls_back_even_the_first_fact(self):
        class BrokenEncoder:
            calls = 0
            name = "broken"

            def encode(self, texts):
                self.calls += 1
                if self.calls == 2:
                    raise RuntimeError("encoder failed")
                return [b"vector"]

        capture(self.store)
        self.store.encoder = BrokenEncoder()
        with self.assertRaises(RuntimeError):
            consolidate(self.store, lambda _: json.dumps([GOAL, dict(GOAL, fact="Plan")]))
        self.assertEqual(len(get_pending_passages(self.store)), 1)
        self.assertFalse(list(self.store.states(None)))
        self.assertFalse(self.memory.search("job", kind="state", semantic=False))

    def test_reconcile_existing_duplicates_changes_and_conflicts(self):
        src = capture(self.store)
        original = self.memory.write("state", **GOAL, date="2026-02-01",
                                     evidence=self.store.evidence(src))
        capture(self.store)
        self.assertEqual(consolidate(self.store, lambda _: json.dumps([dict(GOAL, item="mia")])), [])
        capture(self.store, "Mia: I want to stay.")
        change = dict(GOAL, content="Mia wants to stay.")
        alternate, = consolidate(self.store, lambda _: json.dumps([change, change]))
        self.assertIn("conflict", self.memory.read(original).record.flags)
        capture(self.store, date="2026-03-01")
        latest, = consolidate(self.store, lambda _: json.dumps([GOAL]))
        self.assertIn("historical", self.memory.read(alternate).record.flags)
        self.assertEqual([r.ref for r in self.store.states(None)], [latest])

    def test_same_day_revision_refreshes_evidence_without_false_conflict(self):
        first = capture(self.store)
        old, = consolidate(self.store, lambda _: json.dumps([GOAL]))
        revision = capture(self.store, "Mia: I still want a new job.", replaces=first)
        new, = consolidate(self.store, lambda _: json.dumps([GOAL]))
        self.assertIn("stale", self.memory.read(old).record.flags)
        self.assertEqual(self.memory.read(new).record.evidence, tuple(self.store.evidence(revision)))
        self.assertFalse(self.memory.read(new).record.flags)

    def test_replacement_during_inference_cannot_commit_stale_output(self):
        first = capture(self.store)

        def replace_source(_):
            capture(self.store, "Mia: New version", replaces=first)
            return json.dumps([GOAL])

        with self.assertRaises(ValueError):
            consolidate(self.store, replace_source)
        self.assertFalse(list(self.store.states(None)))
        pending, = get_pending_passages(self.store)
        self.assertEqual(pending.content, "Mia: New version")
