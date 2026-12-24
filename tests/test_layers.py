import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from adenosine import InMemoryStore, Memory, Record, SQLiteStore, estimate_tokens

MODEL = Path(__file__).resolve().parents[1] / "local" / "models"


class LayerTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore()
        self.addCleanup(self.store.close)
        self.now = "2026-05-01"
        self.agent = Memory(self.store, author="one", clock=lambda: self.now)

    def capture(self, content, **kw):
        params = dict(title="Northstar", media="chat", author="capture",
                      date="2026-01-01", fidelity="verbatim",
                      people=["Ada"], topics=["search", "calendar"])
        key = self.store.ingest(content, **(params | kw))
        return key, self.store.evidence(key)

    def state(self, content, evidence, **kw):
        defaults = dict(topic="jobs", item="Northstar", fact="slot")
        return self.agent.write("state", content, evidence=evidence, **(defaults | kw))

    def test_offsets_speaker_neighbors_and_metadata(self):
        text = "# Agenda\r\nAda: Good morning 🧭\r\nBen: Yes, let's do that.\r\n\r\n" + "π word " * 600
        key, refs = self.capture(text)
        self.assertGreater(len(refs), 4)
        for i, ref in enumerate(refs):
            rec = self.agent.read(ref).record
            self.assertEqual(text[rec.start:rec.end], rec.content)
            self.assertEqual(rec.source, key)
            self.assertEqual(rec.previous, refs[i-1] if i else None)
            self.assertEqual(rec.following, refs[i+1] if i+1 < len(refs) else None)
            self.assertEqual(rec.topics, ("search", "calendar"))
            self.assertLessEqual(len(rec.content), 1000)
            self.assertTrue(rec.quotable)
        match = self.agent.search("Ben January", 1)[0].record
        self.assertEqual(match.speaker, "Ben")
        self.assertIn("Yes", match.content)
        self.assertNotIn("Northstar", match.content)
        self.assertEqual(self.agent.search(key)[0].record.ref, key)
        self.assertFalse(self.store.audit()["broken"])

    def test_immutable_versions_and_historical_search(self):
        key, refs = self.capture("Oldword Tuesday")
        with self.assertRaises(ValueError):
            self.store.put(Record(key, "edited", "source"))
        new, later = self.capture("Newword Wednesday", date="2026-02-01", replaces=key)
        self.assertFalse(self.agent.search("Oldword"))
        self.assertEqual(self.agent.search("Oldword", history=True)[0].record.ref, refs[0])
        self.assertEqual(self.agent.search("Oldword", as_of="2026-01-15")[0].record.ref, refs[0])
        self.assertFalse(self.agent.search("Newword", as_of="2026-01-15"))
        self.assertIn("historical", self.agent.read(key).record.flags)
        self.assertEqual(self.agent.read(new).record.replaces, key)
        self.assertEqual(self.agent.read(later[0]).record.author, "capture")

    def test_summaries_and_model_text_never_confirm_or_quote(self):
        for fidelity in ("model", "summary"):
            key, refs = self.capture("Tuesday", fidelity=fidelity)
            self.assertFalse(self.agent.read(key).record.quotable)
            self.assertFalse(self.agent.read(refs[0]).public()["record"]["quotable"])
            line = self.state("Tuesday", refs, fact=fidelity)
            self.assertIn("unconfirmed", self.agent.read(line).record.flags)
        with self.assertRaises(PermissionError):
            self.state("Unsupported", [])
        uncited = Memory(self.store, approved_note="state").write(
            "state", "Maybe", topic="a", item="b", fact="c")
        self.assertIn("unconfirmed", self.agent.read(uncited).record.flags)

    def test_same_fact_only_and_conflicting_reports(self):
        _, refs = self.capture("Tuesday or Wednesday")
        first = self.state("Tuesday", refs, date="2026-01-02")
        self.state("offer open", refs, fact="progress", date="2026-01-02")
        self.state("elsewhere", refs, item="Other", date="2026-01-02")
        next_ref = self.state("Wednesday", refs, date="2026-01-03")
        topic = self.agent.read("topic:jobs").record.content
        self.assertNotIn("Tuesday", topic)
        self.assertIn("offer open", topic)
        self.assertIn("elsewhere", topic)
        self.assertIn("Tuesday", self.agent.read("topic:jobs", as_of="2026-01-02").record.content)
        self.assertIn("historical", self.agent.read(first).record.flags)
        self.assertFalse(self.agent.search("Tuesday", kind="state"))
        self.assertEqual(self.agent.search("Tuesday", kind="state", history=True)[0].record.ref, first)
        self.state("Tuesday", refs, date="2026-01-03")
        self.assertIn("conflict", self.agent.read(next_ref).record.flags)
        self.assertIn("conflict", self.agent.read("topic:jobs").record.content)

    def test_stale_propagation_and_disagreement(self):
        key, refs = self.capture("Tuesday")
        status = self.state("Tuesday", refs)
        self.agent.write("L1", "Tuesday", evidence=[status])
        self.assertIn(status, self.agent.read().directory[0])
        self.assertIn("disputed", self.agent.read(self.state("Wednesday", refs, fact="day")).record.flags)
        self.capture("Wednesday", replaces=key, date="2026-02-05")
        self.assertIn("stale", self.agent.read(status).record.flags)
        self.assertIn("stale", self.agent.read().record.flags)
        self.assertNotIn("Tuesday", self.agent.read().record.content)

    def test_portable_focus_fades_under_budget(self):
        _, refs = self.capture("Appraisal")
        self.agent.write("L1", "Review Wednesday")
        for i in range(22):
            self.state("progress " + str(i), refs, topic=f"topic{i}")
        other = Memory(self.store, author="two")
        snapshot = other.read()
        self.assertEqual(snapshot.record.content, "Review Wednesday")
        self.assertIn("topic21", snapshot.directory[0])
        self.assertLessEqual(estimate_tokens("\n".join([snapshot.record.content, *snapshot.directory])), 500)
        self.assertNotIn("topic:topic0]", "".join(snapshot.directory))
        self.assertIn("progress 0", other.read("topic:topic0").record.content)
        self.assertTrue(other.search("topic0", kind="state"))

    def test_privacy_survives_indexing_and_derived_views(self):
        key, refs = self.capture("Sensitive meeting", private_topic="family")
        private = Memory(self.store, private_topic="family")
        line = private.write("state", "Secret", topic="jobs", item="job", fact="place", evidence=refs)
        self.store.rebuild()
        self.assertFalse(self.agent.search("Sensitive"))
        self.assertFalse(self.agent.read().directory)
        self.assertTrue(private.search("Sensitive"))
        self.assertIn("Secret", private.read("topic:jobs").record.content)
        for ref in [key, refs[0], line, "topic:jobs"]:
            with self.assertRaises(KeyError):
                self.agent.read(ref)
        with self.assertRaises(KeyError):
            self.state("leaked", refs)
        with self.assertRaises(KeyError):
            self.agent.write("L1", f"See [{line}]")
        with self.assertRaises(PermissionError):
            private.write("use", "query", looked_up=refs, helpful=refs)
        with self.assertRaises(KeyError):
            self.agent.write("use", "query", looked_up=refs, helpful=refs)
        self.assertFalse(list(self.store.uses()))

    def test_association_only_from_helpful_followups(self):
        _, a = self.capture("Accept interview")
        _, b = self.capture("School holidays", title="Timing")
        _, c = self.capture("Unrelated material", title="Other")
        question = "Accept interview"
        baseline = self.agent.search(question, 1)
        self.assertEqual(len(baseline), 1)
        self.agent.write("use", question, looked_up=a+b+c, helpful=a)
        self.assertEqual(self.agent.search(question, 1), baseline)
        with self.assertRaises(ValueError):
            self.agent.write("use", question, looked_up=a, helpful=b)
        for _ in range(2):
            use = self.agent.write("use", question, looked_up=a+b+c, helpful=a+b)
        results = self.agent.search(question, 1)
        self.assertEqual(results[:1], baseline)
        self.assertEqual(len(results), 2)
        self.assertIn("use:", results[1].reason)
        self.assertEqual(results[1].record.ref, b[0])
        self.assertEqual(self.agent.search(question, 1, suggest=False), baseline)
        self.assertFalse(self.agent.search("disjoint"))
        links = json.loads(self.agent.read("links:"+a[0]).record.content)
        self.assertEqual(links[0][0], b[0])
        self.assertIn(use, links[0][1])
        self.assertIn(question, self.agent.read(use).record.content)
        self.now = "2028-01-01"
        self.assertEqual(self.agent.search(question, 1), baseline)
        self.assertEqual(self.agent.read("links:"+a[0]).record.content, "[]")

    def test_backup_restore_and_disposable_index(self):
        source, refs = self.capture("Restore this text")
        self.state("Saved", refs)
        self.agent.write("use", "restore", looked_up=refs, helpful=refs)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"backup.db"
            self.store.backup(path)
            with self.assertRaises(FileExistsError):
                self.store.backup(path)
            restored = SQLiteStore(path)
            try:
                restored.rebuild()
                self.assertEqual(list(restored.records()), list(self.store.records()))
                self.assertEqual(list(restored.uses()), list(self.store.uses()))
                self.assertEqual(restored.audit(), self.store.audit())
                self.assertEqual(Memory(restored).search("Restore")[0].record.source, source)
            finally:
                restored.close()

    def test_erasure_preview_and_lineage(self):
        old, refs = self.capture("Eraseword")
        new, replacement = self.capture("Revised eraseword", replaces=old)
        keep, _ = self.capture("Remaining")
        status = self.state("Sensitive", refs)
        self.agent.write("L1", "Saved", evidence=[status])
        self.agent.write("use", "Eraseword", looked_up=refs, helpful=refs)
        plan = self.store.forget(refs[0])
        self.assertEqual(set(plan["records"]), {old, new, *refs, *replacement, status, "L1"})
        self.assertTrue(self.store.get(old))
        self.store.forget(old, confirm=True)
        self.assertFalse(self.agent.search("Eraseword", history=True))
        self.assertFalse(list(self.store.uses()))
        self.assertTrue(self.store.get(keep))
        self.assertEqual(self.agent.read().record.content, "")
        self.assertFalse(self.store.audit()["broken"])

    def test_rebuild_keeps_current_view_and_passage_order(self):
        src, refs = self.capture("\n\n".join(f"Section {i}" for i in range(20)))
        for i in range(4):
            self.state(f"Item {i}", refs[:1], item=str(i))
        before = self.agent.read()
        self.store.rebuild()
        self.assertEqual(self.store.evidence(src), refs)
        self.assertEqual(self.agent.read(), before)

    def test_forget_preserves_unrelated_context_and_feedback(self):
        src, refs = self.capture("Erase only this")
        _, other = self.capture("Other")
        self.agent.write("L1", "Keep", evidence=other)
        keep = self.agent.write("use", "Other", looked_up=other, helpful=other)
        drop = self.agent.write("use", "Erase", looked_up=refs, helpful=refs)
        self.assertEqual(self.store.forget(src)["usage"], [drop])
        self.store.forget(src, confirm=True)
        self.assertEqual(self.agent.read().record.content, "Keep")
        self.assertIn("Other", self.agent.read(keep).record.content)
        with self.assertRaises(KeyError):
            self.agent.read(drop)

    def test_archive_survives_missing_word_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"reindex.db"
            db = SQLiteStore(path)
            src = db.ingest("Quartz", title="Example", date="2026-01-01",
                            media="note", fidelity="verbatim", author="test")
            db.db.execute("DROP TABLE words")
            db.close()
            restored = SQLiteStore(path)
            try:
                self.assertEqual(Memory(restored).search("Quartz")[0].record.source, src)
            finally:
                restored.close()

    def test_failure_rolls_back_capture(self):
        class Broken:
            name = "broken"

            def encode(self, texts):
                raise RuntimeError("encoder offline")

        self.store.encoder = Broken()
        with self.assertRaises(RuntimeError):
            self.capture("Should roll back")
        self.assertEqual(list(self.store.records()), [])
        self.assertFalse(self.agent.search("rollback", semantic=False))

    @unittest.skipUnless((MODEL/"model.onnx").exists() and importlib.util.find_spec("onnxruntime"),
                         "optional MiniLM weights and libraries needed")
    def test_exchange_embedding_includes_the_end_of_a_long_reply(self):
        from adenosine import MiniLM
        encoder = self.store.encoder = MiniLM(MODEL)
        prefix = "Human: What happened?\n\nAssistant: " + "travel " * 300
        texts = [prefix + "salary " * 100, prefix + "ferry " * 100]
        vectors = []
        for text in texts:
            source = self.store.ingest(text, title="Update", date="2026-01-01",
                                       media="chat", author="test", fidelity="model")
            ref, = self.store.evidence(source)
            vectors.append(self.store.db.execute(
                "SELECT value FROM vectors WHERE ref=?", (ref,)).fetchone()[0])
        self.assertEqual(*encoder.encode(texts))
        self.assertNotEqual(*vectors)

    @unittest.skipUnless((MODEL/"model.onnx").exists() and importlib.util.find_spec("onnxruntime"),
                         "optional MiniLM weights and libraries needed")
    def test_real_semantics_model_swap_and_rebuild(self):
        from adenosine import MiniLM
        self.store.encoder = MiniLM(MODEL)
        _, refs = self.capture("Mia: The automobile is parked in the garage.", title="Transport",
                               topics=[], people=[])
        self.assertFalse(self.agent.search("Where is my car?", semantic=False))
        self.assertEqual(self.agent.search("Where is my car?")[0].record.ref, refs[0])
        self.agent.write("use", "car", looked_up=refs, helpful=refs)
        self.state("Parked", refs)
        before = list(self.store.records()), list(self.store.uses())

        class OtherEncoder:
            name = "fixture-alternative"

            def encode(self, texts):
                return [b"one" for _ in texts]

        self.store.encoder = OtherEncoder()
        self.store.rebuild(vectors_only=True)
        self.assertEqual(list(self.store.audit()["vectors"]), ["fixture-alternative"])
        self.assertEqual(before, (list(self.store.records()), list(self.store.uses())))
        self.assertTrue(self.agent.search("automobile", semantic=False))
