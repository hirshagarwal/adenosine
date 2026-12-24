"""Conversation-based L2 learning from ranked results, independent of feedback."""
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest

from adenosine import InMemoryStore, Memory, SQLiteStore
from adenosine.associations import Associations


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

    def retrieval_pairs(self, target=None, *, include_weak=False):
        snapshot = Associations(self.store, self.now, self.memory._policy)
        return {frozenset(pair): (support, proofs)
                for pair, support, proofs in snapshot.retrieval_pairs(target, include_weak=include_weak)}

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
        # A top-ranked result can still form a link at distance three.
        self.assertEqual(set(self.links(self.d)), {self.a, self.b, self.c})

    def test_rank_weights_and_threshold_keep_all_direct_refs_in_log(self):
        earlier = [self.a, self.b, self.c, self.d]
        later = [self.capture(f"Later memo {rank}") for rank in range(1, 5)]
        record = self.memory.record_retrieval
        first = record("career", "1", "One", earlier)
        second = record("career", "2", "Two", later)
        events = list(self.store.retrievals())
        self.assertEqual([event["direct"] for _, event in events], [earlier, later])

        qualifying = self.retrieval_pairs()
        observed = self.retrieval_pairs(include_weak=True)
        weights = ((1, .7, .4), (.7, .49, .28), (.4, .28, .16))
        self.assertEqual(len(observed), 9)
        self.assertEqual(len(qualifying), 6)
        for row, scores in enumerate(weights):
            for column, expected in enumerate(scores):
                pair = frozenset((earlier[row], later[column]))
                support, proofs = observed[pair]
                self.assertAlmostEqual(support, expected)
                self.assertEqual(proofs, [second, first])
                self.assertEqual(pair in qualifying, expected >= .4)
        self.assertFalse(self.links(self.d))
        self.assertFalse(self.links(later[-1]))

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ranked.db"
            self.store.backup(path)
            with SQLiteStore(path) as restored:
                restored.rebuild()
                self.assertEqual(list(restored.retrievals()), events)
                snapshot = Associations(restored, self.now, self.memory._policy)
                self.assertEqual({frozenset(pair): (support, proofs) for pair, support, proofs
                                  in snapshot.retrieval_pairs(include_weak=True)}, observed)

    def test_turn_distance_and_later_turn_decay_multiply_rank_weights(self):
        others = [self.capture(f"Follow-up memo {turn}") for turn in range(2, 6)]
        record = self.memory.record_retrieval
        record("career", "1", "One", [self.a, self.b])
        self.now = "2026-01-02"
        for turn, ref in enumerate(others, 2):
            record("career", str(turn), f"Turn {turn}", [ref])
        self.now = "2026-04-02"
        for ref, rank_weight in ((self.a, 1), (self.b, .7)):
            observed = self.retrieval_pairs(ref, include_weak=True)
            self.assertEqual(len(observed), 3)
            for other, distance_weight in zip(others, (1, .7, .4)):
                support, _ = observed[frozenset((ref, other))]
                self.assertAlmostEqual(support, rank_weight * distance_weight * .5)
        self.assertEqual(self.links(self.b), {})
        self.assertEqual(set(self.links(self.a)), {others[0]})

    def test_weak_rank_observations_accumulate_across_turn_pairs(self):
        record = self.memory.record_retrieval
        first = record("career", "1", "One", [self.c, self.a])
        second = record("career", "2", "Two", [self.c, self.d, self.b])
        pair = frozenset((self.a, self.b))
        self.assertAlmostEqual(self.retrieval_pairs(include_weak=True)[pair][0], .28)
        self.assertNotIn(self.b, self.links(self.a))
        third = record("career", "3", "Three", [self.c, self.a])
        support, proofs = self.retrieval_pairs()[pair]
        self.assertAlmostEqual(support, .56)
        self.assertEqual(proofs, [third, second, first])
        self.assertEqual(self.links(self.a)[self.b], proofs)

    def test_both_directions_use_the_strongest_observation(self):
        record = self.memory.record_retrieval
        first = record("career", "1", "One", [self.c, self.b, self.a])
        second = record("career", "2", "Two", [self.b, self.a])
        pair = frozenset((self.a, self.b))
        support, proofs = self.retrieval_pairs()[pair]
        self.assertAlmostEqual(support, .49)
        self.assertEqual(proofs, [second, first])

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
