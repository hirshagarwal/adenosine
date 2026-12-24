"""Conversation-based L2 learning, independent of ranking and feedback."""
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest

from adenosine import InMemoryStore, Memory, SQLiteStore


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore()
        self.addCleanup(self.store.close)
        self.now = "2026-01-01"
        self.memory = Memory(self.store, clock=lambda: self.now)
        self.a = self.capture("Anima wants to reconnect in January")
        self.b = self.capture("My minimum base salary is $200k")
        self.c = self.capture("I want decision-making authority to block a release")
        self.d = self.capture("Strata needs enclosure CAD")

    def capture(self, text, **kwargs):
        source = self.store.ingest(text, title="Chat", date=self.now, media="chat",
                                   author="test", fidelity="verbatim", **kwargs)
        return self.store.evidence(source)[0]

    def links(self, ref):
        return dict(json.loads(self.memory.read("links:" + ref).record.content))

    def test_anima_buildup_retry_and_persistent_replay(self):
        record = self.memory.record_retrieval
        first = record("career", "1", "Where did I leave things with Anima?", [self.a])
        self.assertFalse(self.memory.clusters())
        second = record("career", "2", "Remind me what my salary floor was?", [self.b])
        pair, = self.memory.clusters()
        self.assertEqual(set(pair.members), {self.a, self.b})
        self.assertEqual(pair.uses, ())
        self.assertEqual(self.links(self.a), {self.b: [second, first]})
        self.assertEqual(record("career", "2", "Retry", [self.d]), second)
        self.assertEqual(self.memory.clusters(), [pair])
        third = record("career", "3", "What did I say about decision-making authority?", [self.c])
        group, = self.memory.clusters()
        self.assertEqual(group.retrievals, (third, second, first))
        self.assertEqual(set(group.members), {self.a, self.b, self.c})
        self.assertEqual(set(self.links(self.c)), {self.a, self.b})
        self.assertFalse(list(self.store.uses()))
        self.assertNotIn("Remind me", self.memory.read(group.ref).record.content)
        events = list(self.store.retrievals())
        self.assertEqual([key for key, _ in events], [first, second, third])
        self.assertEqual(events[1][1]["prompt"], "Remind me what my salary floor was?")
        self.assertEqual(datetime.fromisoformat(events[0][1]["timestamp"]).date().isoformat(), self.now)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "archive.db"
            self.store.backup(path)
            with SQLiteStore(path) as restored:
                restored.rebuild()
                self.assertEqual(list(restored.retrievals()), events)
                self.assertEqual(Memory(restored, clock=lambda: self.now).clusters(), [group])
        record("career", "4", "What's next on Strata?", [self.d])
        # The naive three-turn window includes this known topic switch.
        self.assertEqual(set(self.links(self.d)), {self.a, self.b, self.c})

    def test_no_same_turn_self_or_cross_thread_links(self):
        for thread, ref in enumerate((self.a, self.b, self.c)):
            self.memory.record_retrieval(str(thread), "1", "Separate", [ref])
        self.memory.record_retrieval("all", "1", "Together", [self.a, self.b, self.c])
        self.memory.record_retrieval("0", "2", "Repeat", [self.a, self.a])
        self.assertFalse(self.memory.clusters())

    def test_feedback_and_retrieval_support_qualify_independently(self):
        refs = [self.a, self.b]
        first = self.memory.write("use", "Helpful", looked_up=refs, helpful=refs)
        self.memory.record_retrieval("career", "1", "One", [self.a])
        self.memory.record_retrieval("career", "2", "Two", [self.b])
        weak, = self.memory.clusters()
        self.assertEqual((weak.uses, weak.strength), ((), .5))
        second = self.memory.write("use", "Helpful again", looked_up=refs, helpful=refs)
        confirmed, = self.memory.clusters()
        self.assertEqual(confirmed.uses, (second, first))
        self.assertEqual((confirmed.retrievals, confirmed.strength), ((), 2))

    def test_capture_preserves_original_prompt_and_excludes_suggestions(self):
        self.memory.write("use", "Anima", looked_up=[self.b], helpful=[self.b])
        original = "  Prepare for my call.\nWhat should I ask? "
        hits = self.memory.search("Anima", conversation_id="call", turn_id="1", prompt=original)
        self.assertEqual([h.record.ref for h in hits], [self.a, self.b])
        self.assertTrue(hits[1].reason)
        self.memory.search(self.c, conversation_id="call", turn_id="2")
        (_, first), (_, second) = self.store.retrievals()
        self.assertEqual(first["direct"], [self.a])
        self.assertEqual(first["prompt"], original)
        self.assertEqual(second["direct"], [self.c])
        self.assertFalse(self.links(self.b))
        self.assertEqual(set(self.links(self.a)), {self.c})

    def test_public_current_search_only(self):
        private = self.capture("Sensitive", private_topic="family")
        scoped = Memory(self.store, private_topic="family")
        ids = dict(conversation_id="career", turn_id="1")
        scoped.search("Sensitive", **ids)
        self.memory.search("Anima", history=True, **ids)
        self.memory.search("Anima", as_of=self.now, **ids)
        self.memory.search("Anima", kind="cluster", **ids)
        self.memory.search("Anima", turn_id="1")
        self.memory.search("Anima", conversation_id="career")
        with self.assertRaises(PermissionError):
            scoped.record_retrieval("career", "1", "Secret", [self.a])
        with self.assertRaises(KeyError):
            self.memory.record_retrieval("career", "1", "Secret", [private])
        with self.assertRaises(ValueError):
            self.memory.record_retrieval("career", "1", "Source", [self.store.get(self.a).source])
        self.assertFalse(list(self.store.retrievals()))

    def test_decay_history_and_replacement(self):
        self.memory.record_retrieval("career", "1", "One", [self.a])
        self.now = "2026-01-02"
        self.memory.record_retrieval("career", "2", "Two", [self.b])
        group, = self.memory.clusters()
        self.assertFalse(self.memory.clusters(as_of="2026-01-01"))
        self.now = "2026-01-09"
        self.assertLess(self.memory.clusters()[0].strength, group.strength)
        self.now = "2026-05-01"
        self.assertFalse(self.memory.clusters())
        self.now = "2026-01-10"
        self.capture("New terms", replaces=self.store.get(self.b).source)
        self.assertFalse(self.memory.clusters())
        self.assertFalse(self.links(self.b))
        self.assertEqual(self.memory.clusters(as_of="2026-01-02"), [group])

    def test_empty_turns_and_forgetting_do_not_close_gaps(self):
        record = self.memory.record_retrieval
        record("career", "1", "One", [self.a])
        drop = record("career", "2", "Sensitive prompt", [self.b])
        for turn in ("3", "4"):
            self.memory.search("unmatched", conversation_id="career", turn_id=turn)
        record("career", "5", "Five", [self.c])
        self.assertEqual(set(self.links(self.c)), {self.b})
        self.assertEqual(self.store.forget(self.b)["retrievals"], [drop])
        self.store.forget(self.b, confirm=True)
        self.assertNotIn("Sensitive prompt", str(list(self.store.retrievals())))
        self.assertFalse(self.memory.clusters())
