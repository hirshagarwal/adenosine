"""Host-driven review over the same database and evidence as fetch."""
import json
import sqlite3
import unittest

from adenosine import LighthouseStore, Memory
from adenosine.distillation import apply_distillation, get_distillation_context


class DistillationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.store = LighthouseStore(self.db)
        self.day = "2026-01-01"
        self.memory = Memory(self.store, clock=lambda: self.day)
        with self.db:
            self.store.initialize_schema()
            self.a, self.b, self.c = [self.capture(text) for text in
                                      ("Anima in January", "Base floor $200k", "Build Strata")]
            self.learn("career")

    def capture(self, text):
        source = self.store.ingest(text, title="Chat", date=self.day, author="test",
                                   fidelity="verbatim", media="chat")
        return self.store.evidence(source)[0]

    def learn(self, conversation):
        self.memory.record_retrieval(conversation, "1", "Which roles?", [self.a])
        self.memory.record_retrieval(conversation, "2", "What salary?", [self.b])

    def context(self, **kwargs):
        return json.loads(json.dumps(get_distillation_context(self.memory, **kwargs)))

    def concept(self, rev=0):
        return dict(ref="career", title="Role criteria", content="Ask Anima about $200k.",
                    expected_revision=rev, evidence=[self.a, self.b])

    def test_review_and_retry_after_reopen_and_new_evidence(self):
        batch = self.context()
        group, = batch["groups"]
        self.assertEqual({p["prompt"] for p in group["prompts"]}, {"Which roles?", "What salary?"})
        self.assertEqual({r["ref"] for r in group["evidence"]}, {self.a, self.b})
        plan = dict(reviewed=[group["ref"]], concepts=[self.concept()],
                    core=dict(content="Job search [career]", expected_revision=0))
        with self.db:
            result = apply_distillation(self.memory, batch["batch_token"], plan)
        self.assertEqual(result["revisions"], {"career": 1, "L1": 1})
        self.memory = Memory(LighthouseStore(self.db), clock=lambda: self.day)
        self.assertEqual(result, apply_distillation(self.memory, batch["batch_token"], plan))
        self.day = "2026-01-02"
        self.assertEqual(self.context()["status"], "empty")
        self.learn("another")
        updated = self.context()
        self.assertEqual(updated["status"], "ready")
        self.assertEqual(updated["core"]["revision"], 1)
        self.assertEqual(updated["concepts"][0]["ref"], "career")
        self.assertEqual(len(updated["groups"][0]["prompts"]), 4)

    def test_pruning_suppresses_both_signals_and_preserves_raw_events(self):
        self.memory.record_retrieval("career", "3", "Hardware?", [self.c])
        for text in ("One", "Two"):
            self.memory.write("use", text, looked_up=[self.a, self.b], helpful=[self.a, self.b])
        raw = list(self.store.uses()), list(self.store.retrievals())
        batch = self.context()
        self.assertEqual(len(batch["groups"][0]["prompts"]), 5)
        apply_distillation(self.memory, batch["batch_token"],
                           dict(prune=[[self.b, self.a], [self.a, self.c]],
                                reviewed=[batch["groups"][0]["ref"]]))
        self.assertEqual(raw, (list(self.store.uses()), list(self.store.retrievals())))
        self.assertEqual(set(self.memory.clusters()[0].members), {self.b, self.c})
        self.assertEqual(self.context()["status"], "empty")
        self.learn("new")
        self.assertEqual(len(self.context()["groups"][0]["links"]), 2)

    def test_stale_or_invalid_batch_is_atomic_even_inside_host_transaction(self):
        batch = self.context()
        self.learn("second")
        with self.assertRaisesRegex(ValueError, "Stale"):
            apply_distillation(self.memory, batch["batch_token"], dict(concepts=[self.concept()]))
        token = self.context()["batch_token"]
        for invalid in (dict(prune=[[self.a, self.c]]), dict(reviewed=["unrelated"]),
                        dict(core=dict(content="old", expected_revision=2))):
            with self.assertRaises(ValueError):
                apply_distillation(self.memory, token, dict(concepts=[self.concept()], **invalid))
            self.assertIsNone(self.store.get("career"))
        self.assertEqual(len(list(self.store.retrievals())), 4)
        apply_distillation(self.memory, token, dict(concepts=[self.concept()]))
        self.db.rollback()
        self.assertIsNone(self.store.get("career"))
        self.assertEqual(len(list(self.store.retrievals())), 2)

    def test_no_groups_and_explicit_concept_edit_split_retirement(self):
        batch = self.context()
        apply_distillation(self.memory, batch["batch_token"],
                           dict(concepts=[self.concept()], reviewed=[batch["groups"][0]["ref"]]))
        token = self.context(include_empty=True)["batch_token"]
        with self.assertRaisesRegex(ValueError, "outside batch"):
            apply_distillation(self.memory, token, dict(concepts=[self.concept(1)]))
        token = self.context(include_empty=True, concept_refs=["career"])["batch_token"]
        apply_distillation(self.memory, token, dict(concepts=[self.concept(1)]))
        token = self.context(include_empty=True, concept_refs=["career"])["batch_token"]
        apply_distillation(self.memory, token, dict(retire=[dict(ref="career", expected_revision=2)],
                           concepts=[dict(self.concept(), ref="offer"), dict(self.concept(), ref="floor")]))
        self.assertTrue(self.store.get("career").retired)
        self.assertEqual(self.store.get("career").revision, 3)

    def test_private_scope_and_foreign_evidence_rejected(self):
        private = Memory(self.store, private_topic="secret", clock=lambda: self.day)
        private.write_concept("hidden", "secret", "Private")
        with self.assertRaises(PermissionError):
            get_distillation_context(private)
        with self.assertRaises(ValueError):
            self.context(concept_refs=["hidden"])
        token = self.context()["batch_token"]
        with self.assertRaises(PermissionError):
            apply_distillation(private, token, dict(concepts=[self.concept()]))
        with self.assertRaises(KeyError):
            apply_distillation(self.memory, token, dict(core=dict(content="x", evidence=["hidden"],
                                                                 expected_revision=0)))
