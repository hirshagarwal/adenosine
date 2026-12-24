"""L2 emergence without an encoder, LLM, or prewritten states."""
import json
from pathlib import Path
import tempfile
import unittest

from adenosine import AssociationPolicy, InMemoryStore, Memory, SQLiteStore, estimate_tokens


class AssociationTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore()
        self.addCleanup(self.store.close)
        self.now = "2026-01-01"
        self.agent = Memory(self.store, clock=lambda: self.now)
        self.a = self.capture("Northstar interview on Friday", topics=["Jobs"])
        self.b = self.capture("Train to Boston at noon")
        self.c = self.capture("Client lunch at the harbor")

    def capture(self, text, **options):
        source = self.store.ingest(text, title=text, date=self.now, media="chat",
                                   author="test", fidelity="verbatim", **options)
        return self.store.evidence(source)[0]

    def reinforce(self, *refs, times=2):
        return [self.agent.write("use", "Unpublished question", looked_up=refs, helpful=refs)
                for _ in range(times)]

    def test_explicit_feedback_promotes_without_state_or_llm(self):
        a, b, c = self.a, self.b, self.c
        self.agent.write("L1", "My current focus")
        self.agent.search("Boston")
        self.agent.read(a)
        self.agent.write("use", "Looked only", looked_up=[a, b, c], helpful=[a])
        self.reinforce(a, b, times=1)
        self.assertEqual(self.agent.read("L2").record.content, "")
        self.assertEqual(self.agent.read().directory, ())
        second = self.agent.write("use", "Second", looked_up=[a, b, c], helpful=[b, a, b])
        group, = self.agent.clusters()
        self.assertEqual(set(group.members), {a, b})
        self.assertEqual(group.strength, 2.0)
        self.assertEqual(group.uses[0], second)
        self.assertEqual(group.last_activated, self.now)
        self.assertFalse(list(self.store.states(None)))
        self.assertEqual(self.agent.read().record.content, "My current focus")
        self.assertIn(group.ref, self.agent.read().directory[0])
        self.assertIn(group.ref, self.agent.read("L2").record.content)
        self.assertIn(group.ref, self.agent.read("topic:jobs").record.content)
        record = self.agent.read(group.ref).record
        self.assertEqual(record.kind, "cluster")
        self.assertEqual(record.evidence, group.members)
        self.assertFalse(record.quotable)
        self.assertIn(second, record.content)
        self.assertNotIn("Unpublished", record.content)
        self.assertNotIn(c, record.content)
        self.assertEqual(self.agent.search("Boston", kind="cluster")[0].record.ref, group.ref)
        self.assertEqual(self.agent.search(group.ref)[0].record.ref, group.ref)
        self.assertEqual(self.agent.search("Unpublished", kind="cluster"), [])
        self.assertEqual(self.agent.search("Boston", kind="passage")[0].record.ref, b)

    def test_bridge_merges_and_splits_without_inventing_direct_links(self):
        a, b, c = self.a, self.b, self.c
        d = self.capture("Accounting")
        self.reinforce(b, c)
        self.now = "2026-03-01"
        self.reinforce(a, b)
        self.reinforce(c, d)
        joined, = self.agent.clusters()
        self.assertEqual(set(joined.members), {a, b, c, d})
        self.assertEqual(len(joined.uses), 6)
        self.assertEqual([p[0] for p in json.loads(self.agent.read("links:" + a).record.content)], [b])
        self.now = "2026-04-01"
        split = self.agent.clusters()
        self.assertEqual({frozenset(g.members) for g in split}, {frozenset([a, b]), frozenset([c, d])})
        with self.assertRaises(KeyError):
            self.agent.read(joined.ref)
        self.assertEqual(self.agent.read(joined.ref, as_of="2026-03-01").record.evidence, joined.members)

    def test_each_request_counts_once_reinforcement_ranks_and_decay_demotes(self):
        self.reinforce(self.a, self.b, self.c)
        group, = self.agent.clusters()
        self.assertEqual(group.strength, 2)
        self.now = "2026-04-01"
        self.assertFalse(self.agent.clusters())
        self.assertFalse(self.agent.read().directory)
        self.reinforce(self.a, self.b, self.c, times=1)
        again, = self.agent.clusters()
        self.assertEqual(again.ref, group.ref)
        self.assertEqual(again.strength, 2)
        self.assertEqual(self.agent.clusters(as_of="2026-01-01"), [group])
        self.assertFalse(self.agent.clusters(as_of="2025-12-31"))
        self.reinforce(self.capture("One"), self.capture("Two"), times=3)
        self.assertEqual([g.strength for g in self.agent.clusters()], [3, 2])
        self.assertIn(self.agent.clusters()[0].ref, self.agent.read().directory[0])

    def test_replacement_and_forgetting_remove_bridges_and_derived_content(self):
        self.reinforce(self.a, self.b)
        original = self.store.get(self.a).source
        self.now = "2026-01-03"
        replacement = self.capture("New time", replaces=original)
        self.assertFalse(self.agent.clusters())
        self.assertFalse(self.agent.search("Friday", kind="cluster"))
        self.assertTrue(self.agent.clusters(as_of="2026-01-02"))
        self.reinforce(replacement, self.b)
        self.assertTrue(self.agent.clusters())
        self.store.forget(original, confirm=True)
        self.assertFalse(self.agent.clusters())
        self.assertFalse(self.agent.clusters(as_of="2026-01-02"))
        self.assertFalse(self.agent.read().directory)

    def test_private_and_nonpassage_refs_cannot_form_clusters(self):
        private = self.capture("Sensitive", private_topic="family")
        with self.assertRaises(KeyError):
            self.reinforce(private, self.a)
        with self.assertRaises(PermissionError):
            Memory(self.store, private_topic="family").write(
                "use", "Question", looked_up=[private, self.a], helpful=[private, self.a])
        self.reinforce(self.a, self.store.get(self.b).source)
        self.assertFalse(self.agent.clusters())
        self.reinforce(self.a, self.b)
        self.assertNotIn("Sensitive", str(self.agent.read("L2").public()))
        self.assertFalse(self.agent.search("Sensitive", kind="cluster"))

    def test_state_topics_and_groups_share_budget_and_keep_independent_evidence(self):
        self.reinforce(self.a, self.b)
        state = self.agent.write("state", "At noon", topic="Trip", item="Train",
                                 fact="Departure", evidence=[self.b])
        group, = self.agent.clusters()
        for ref in ("L2", "topic:Trip"):
            content = self.agent.read(ref).record.content
            self.assertIn(group.ref, content)
            self.assertIn(state, content)
        self.assertEqual(self.agent.read(state).record.evidence, (self.b,))
        for i in range(12):
            self.reinforce(self.capture(f"Trip {i}"), self.capture(f"Plan {i}"))
        context = self.agent.read()
        self.assertIn(state, context.directory[1])
        self.assertLessEqual(len(context.directory), 10)
        self.assertLessEqual(estimate_tokens("\n".join(context.directory)), 500)
        self.agent.write("L1", "x" * 2000)
        self.assertEqual(self.agent.read().directory, ())
        self.assertIn(group.ref, self.agent.read("L2").record.content)

    def test_persistent_feedback_and_configurable_threshold(self):
        self.reinforce(self.a, self.b)
        strict = Memory(self.store, clock=lambda: self.now,
                        association_policy=AssociationPolicy(min_support=2.5))
        self.assertFalse(strict.clusters())
        self.reinforce(self.a, self.b, times=1)
        expected = self.agent.clusters()
        self.assertEqual(strict.clusters(), expected)
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "archive.db"
            self.store.backup(db)
            with SQLiteStore(db) as restored:
                restored.rebuild()
                self.assertEqual(Memory(restored, clock=lambda: self.now).clusters(), expected)
        for ref in ("L2", expected[0].ref):
            with self.assertRaises(PermissionError):
                Memory(self.store, approved_note=ref).write(ref, "Fake group")
