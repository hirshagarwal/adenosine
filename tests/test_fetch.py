"""Current, budgeted recall and per-query logs, independent of MCP."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from adenosine import InMemoryStore, Memory, SQLiteStore, estimate_tokens


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore()
        self.addCleanup(self.store.close)
        self.now = "2026-01-01"
        self.m = Memory(self.store, clock=lambda: self.now)
        self.a = self.add("Anima wants to reconnect in January")
        self.b = self.add("Minimum base salary is $200k")
        self.c = self.add("I want decision-making authority to block a release")
        self.d = self.add("Strata needs enclosure CAD")

    def add(self, text, **kwargs):
        source = self.store.ingest(text, date=self.now, media="chat", author="test",
                                   fidelity="verbatim", title="Notes", **kwargs)
        return self.store.evidence(source)[0]

    def refs(self, query, **kwargs):
        return [p.record.ref for p in self.m.fetch(query, **kwargs).hits]

    def test_precision_and_concept_body(self):
        good = self.add("Strata enclosure tolerances need revision.")
        self.add("Ingest run finished without revision.")
        self.add("Personality test tolerances vary.")
        self.assertEqual(self.refs("Strata enclosure tolerances revision"), [good])
        self.m.write_concept("projects/lighthouse.md", "Adenosine", "MCP migration.")
        self.assertEqual(self.refs("Adenosine"), [])

    def test_fetch_keeps_matching_sentences_and_offsets(self):
        body = "Old migration notes. " * 250 + "Adenosine supports recall. " + "Next step. " * 100
        self.m.write_concept("projects/lighthouse.md", "Lighthouse", body)
        result = self.m.fetch("Adenosine", token_budget=81)
        hit, = result.hits
        self.assertTrue(hit.record.content.startswith("Adenosine supports recall."))
        self.assertTrue(hit.record.content.endswith("."))
        self.assertEqual(body[hit.offset:hit.next_offset], hit.record.content)
        self.assertLessEqual(result.tokens, 81)

    def test_expansion_promotes_lower_direct_across_conversations(self):
        for expand in (False, True):
            with self.subTest(expand=expand), InMemoryStore() as store:
                memory = Memory(store, clock=lambda: self.now)
                for text in ("Strata prototype", "Design", "Design options", "Design options reviewed",
                             "Design enclosure tolerances require two millimeters of clearance"):
                    store.ingest("Human: " + text + "\nAssistant: Recorded.", date=self.now,
                                 media="chat", author="test", fidelity="verbatim", title="Notes")
                memory.fetch("Strata", conversation_id="learn", turn_id="1")
                initial = memory.fetch("Design", conversation_id="learn", turn_id="2")
                target = initial.hits[3].record
                self.assertIn("clearance", target.content)
                if expand:
                    memory.expand(target.ref, fetch_id=initial.fetch_id)
                followup = memory.fetch("Strata prototype", conversation_id="new", turn_id="1",
                                        intent=False)
                promoted = [hit for hit in followup.hits if hit.record.ref == target.ref]
                self.assertEqual(bool(promoted), expand)
                if expand:
                    self.assertTrue(promoted[0].reason.startswith("association via "))

    def test_anima_one_hop_without_reinforcement(self):
        for n, query in enumerate(("Anima", "salary", "authority")):
            self.m.fetch(query, conversation_id="learn", turn_id=str(n))
        self.m.record_retrieval("unrelated", "1", "release", [self.c])
        self.m.record_retrieval("unrelated", "2", "CAD", [self.d])
        self.now = "2026-01-08"
        query = "Help me prepare for my January call with Anima"
        self.assertEqual(self.refs(query, associations=False, intent=False), [self.a])
        self.assertEqual(set(self.refs("January", associations=False)), {self.a, self.b, self.c, self.d})
        before = self.m.clusters()
        result = self.m.fetch(query, conversation_id="new", turn_id="1")
        self.assertEqual([p.record.ref for p in result.hits], [self.a, self.b, self.c])
        self.assertEqual(self.m.clusters(), before)
        log = dict(self.store.fetches())[result.fetch_id]
        self.assertEqual([d["ref"] for d in log["direct"]], [self.a])
        self.assertEqual([d["via"] for d in log["associations"]], [self.a, self.a])
        self.assertTrue(all(d["proofs"] for d in log["associations"]))
        self.assertEqual([d["ref"] for d in log["delivered"]], [self.a, self.b, self.c])
        self.assertEqual(log["delivered"][1]["source"], self.store.get(self.b).source)
        self.assertGreater(log["direct"][0]["score"], log["associations"][0]["score"])
        self.assertEqual(list(self.store.retrievals())[-1][1]["direct"], [self.a])
        self.assertFalse(list(self.store.uses()))

    def test_retries_turn_merge_and_current_turn_exclusion(self):
        ids = dict(conversation_id="thread", turn_id="1", prompt="Original question?\n")
        self.m.fetch("Anima", fetch_id="one", **ids)
        self.m.fetch("Anima", fetch_id="one", **ids)
        with self.assertRaises(ValueError):
            self.m.fetch("salary", fetch_id="one", **ids)
        with self.assertRaises(ValueError):
            self.m.fetch("Anima", fetch_id="one", intent=False, **ids)
        self.assertEqual(self.refs("salary", **ids), [self.b])
        self.assertFalse(self.m.clusters())
        self.assertEqual(len(list(self.store.fetches())), 2)
        (_, event), = self.store.retrievals()
        self.assertEqual(event["direct"], [self.a, self.b])
        self.assertEqual(event["prompt"], ids["prompt"])
        self.assertEqual(self.refs("unmatched", prompt=ids["prompt"]), [self.a, self.b])
        self.assertEqual(self.refs("unmatched", prompt=ids["prompt"], intent=False), [])
        second = dict(conversation_id="thread", turn_id="2", intent=False)
        self.m.fetch("authority", **second)
        self.assertEqual(self.refs("Anima", **second), [self.a])
        group, = self.m.clusters()
        self.assertEqual(len(group.retrievals), 2)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "copy.db"
            self.store.backup(path)
            with SQLiteStore(path) as reopened:
                reopened.rebuild()
                self.assertEqual(list(reopened.fetches()), list(self.store.fetches()))
                self.assertEqual(list(reopened.retrievals()), list(self.store.retrievals()))

    def test_clipped_exchange_and_linked_expansion(self):
        anchor = self.add("Human: Alpha\nAssistant: " + "🌍" * 5000 + "\nHuman: Beta\nAssistant: Two")
        result = self.m.fetch("Alpha", conversation_id="c", turn_id="t", token_budget=37)
        hit, = result.hits
        self.assertEqual(hit.record.ref, anchor)
        self.assertEqual(estimate_tokens(hit.record.content), result.tokens)
        self.assertLessEqual(result.tokens, 37)
        self.assertEqual(hit.next_offset, hit.offset + len(hit.record.content))
        self.assertEqual(self.refs("Alpha", token_budget=0), [])
        expanded = self.m.expand(anchor, fetch_id=result.fetch_id)
        log = dict(self.store.fetches())[result.fetch_id]
        self.assertEqual(log["expansions"][0]["refs"], [p.record.ref for p in expanded])
        self.assertEqual(log["delivered"][0]["tokens"], result.tokens)
        self.assertEqual(log["tokens"], result.tokens)
        with self.assertRaises(ValueError):
            self.m.expand(expanded[1].record.ref, fetch_id=result.fetch_id)
        self.assertEqual(list(self.store.retrievals())[0][1]["direct"], [anchor])

    def test_state_dedup_and_replacement(self):
        state = self.m.write("state", "Anima plans to reconnect", topic="Career",
                             item="Role", fact="status", evidence=[self.a])
        self.assertEqual(self.refs("Anima"), [state])
        self.assertEqual(self.m.fetch("Anima").hits[0].record.evidence, (self.a,))
        self.now = "2026-01-02"
        new = self.add("Anima hired another candidate", replaces=self.store.get(self.a).source)
        self.assertEqual(self.refs("Anima"), [new])

    def test_scope_and_forgetting_indirect_records(self):
        secret = self.add("Hidden", private_topic="family")
        private = Memory(self.store, private_topic="family", clock=lambda: self.now)
        ids = dict(conversation_id="thread", turn_id="1")
        self.assertEqual(private.fetch("Hidden", **ids).hits[0].record.ref, secret)
        self.assertFalse(self.refs("Hidden"))
        self.assertFalse(list(self.store.fetches()))
        self.assertFalse(list(self.store.retrievals()))
        self.m.record_retrieval("other", "1", "Company", [self.a])
        self.m.record_retrieval("other", "2", "Terms", [self.b])
        self.m.fetch("Anima", fetch_id="linked", **ids)
        self.m.fetch("Strata", fetch_id="same", **ids)
        self.assertEqual(self.store.forget(self.b)["fetches"], ["linked", "same"])
        self.store.forget(self.b, confirm=True)
        self.assertFalse(list(self.store.fetches()))
        self.assertEqual(len(list(self.store.retrievals())), 1)

    def test_invalid_inputs(self):
        for params in (dict(conversation_id="c"), dict(turn_id="t"), dict(fetch_id="f"),
                       dict(token_budget=-1), dict(token_budget=True), dict(limit=0)):
            with self.assertRaises(ValueError):
                self.m.fetch("Anima", **params)

    def test_long_direct_matches_leave_room_for_strong_neighbor(self):
        for i in range(5):
            self.add(f"Human: Mountain {i}\nAssistant: " + "long " * 1000)
        seed = self.refs("Mountain")[0]
        self.m.record_retrieval("other", "1", "Mountain", [seed])
        self.m.record_retrieval("other", "2", "Terms", [self.b])
        result = self.m.fetch("Mountain", intent=False)
        self.assertEqual(result.hits[2].record.ref, self.b)
        self.assertLessEqual(result.tokens, 2000)
