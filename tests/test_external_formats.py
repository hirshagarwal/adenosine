"""External source helpers, including the existing Lighthouse reader contract."""
from dataclasses import replace
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from adenosine import ExternalSource, InMemoryStore, Memory
from adenosine.lighthouse import TranscriptAdapter, index_transcript
from adenosine.units import claude_units, exchange_unit, markdown_units


class Reader:
    revision = 1
    text = "Human: Anima?\nAssistant: January."
    tags = ("career",)

    def read(self, transcript_id, *, offset, revision):
        end = min(len(self.text), offset + 23)
        return dict(id=transcript_id, revision=self.revision, offset=offset, chars=len(self.text),
                    next_offset=end if end < len(self.text) else None, content=self.text[offset:end],
                    updated_at="2026-01-10", tags=self.tags, title="Job search")


class ExternalFormatTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore()
        self.addCleanup(self.store.close)

    def test_lighthouse_append_expand_and_stale_reader(self):
        reader = Reader()

        def sync(**kwargs):
            return index_transcript(self.store, reader, "career", author="test",
                                    fidelity="model", **kwargs)

        source = sync()
        first, = self.store.evidence(source)
        with self.assertRaisesRegex(ValueError, "indexed passage"):
            Memory(self.store).write("state", "Interview", topic="Career", item="Anima",
                                     fact="status", evidence=[source], date="2026-01-10")
        reader.text += "\n\nHuman: Salary?\nAssistant: $200k."
        reader.revision = 2
        source = sync(expected_revision="1")
        old, new = self.store.evidence(source)
        self.assertEqual(old, first)
        self.assertEqual(self.store.get(first).external.revision, "2")
        memory = Memory(self.store, external_adapters={
            ("lighthouse", "transcript"): TranscriptAdapter(reader)})
        self.assertEqual([p.record.ref for p in memory.expand(first)], [first, new])
        self.assertEqual(memory.fetch("salary").hits[0].record.ref, new)
        reader.revision = 3
        with self.assertRaises(ValueError):
            memory.expand(first)
        with self.assertRaises(ValueError):
            sync(revision=2)
        self.assertEqual(self.store.evidence(source), [first, new])

    def test_adapter_must_return_the_pinned_scoped_window(self):
        reader = Reader()
        reader.text += "\nHuman: Next?\nAssistant: February."
        source = index_transcript(self.store, reader, "chat", author="host",
                                  fidelity="model", private_topic="career")
        anchor, _ = self.store.evidence(source)
        pointer = self.store.get(anchor).external
        adapter = Mock()
        adapters = {("lighthouse", "transcript"): adapter}
        with self.assertRaises(KeyError):
            Memory(self.store, external_adapters=adapters).expand(anchor)
        adapter.expand.assert_not_called()
        memory = Memory(self.store, private_topic="career", external_adapters=adapters)
        window = TranscriptAdapter(reader, private_topic="career").expand(
            pointer, private_topic="career", before=2, after=2)
        for bad in (replace(window, private_topic=None),
                    replace(window, reference=replace(pointer, revision="2")),
                    replace(window, units=window.units[::-1]),
                    replace(window, units=window.units[:1]),
                    replace(window, units=(window.units[0], replace(window.units[1], content=window.units[1].content.upper())))):
            adapter.expand.return_value = bad
            with self.assertRaises(ValueError):
                memory.expand(anchor)

    def test_excluded_revision_retires_passages_and_retains_authored_concepts(self):
        reader = Reader()
        memory = Memory(self.store)

        def sync():
            return index_transcript(self.store, reader, "chat", author="host", fidelity="model")

        source = sync()
        passage, = self.store.evidence(source)
        self.assertEqual(memory.read(passage).public()["record"]["provenance"], "ingested_transcript")
        memory.write_concept("concept:jobs", "Jobs", "Career decisions", evidence=[passage])
        reader.revision += 1
        reader.tags = (" Reflection ",)
        self.assertIsNone(sync())
        self.assertIsNone(sync())
        self.assertEqual(self.store.evidence(source), [])
        self.assertFalse(memory.search("Anima"))
        self.assertFalse(memory.search("transcript", kind="source"))
        self.assertEqual(memory.read("concept:jobs").record.evidence, (passage,))
        reader.revision += 1
        reader.tags = ("career",)
        self.assertEqual(sync(), source)
        self.assertTrue(memory.search("Anima"))

    def test_known_message_boundaries(self):
        unit = exchange_unit("q1", "Example?", "Quoted dialogue:\nHuman: hello")
        self.assertEqual(len(unit.turns), 2)
        self.assertEqual(unit.content[unit.turns[-1].start:], "Assistant: Quoted dialogue:\nHuman: hello")

    def test_claude_message_keys(self):
        path = Path(__file__).resolve().parents[1] / "visualization/sample-conversations.json"
        chat = json.loads(path.read_text())[0]
        unit, = claude_units(chat)
        self.assertEqual(unit.key, chat["chat_messages"][0]["uuid"])
        self.assertEqual([t.speaker for t in unit.turns], ["Human", "Assistant"])
        self.assertEqual(unit.content[unit.turns[1].start:unit.turns[1].end],
                         unit.content.split("\n\n")[1])

    def test_markdown_changes_offsets_without_losing_identity(self):
        source = ExternalSource("library", "markdown", "notes.md")

        def sync(revision, text):
            units = list(markdown_units(text))
            for u in units:
                _, start, end = u.locator.split(":")
                self.assertEqual(text[int(start):int(end)], u.content)
            ref = self.store.index_external(source, revision, units, replace=True,
                                            title="Notes", date="2026-01-01",
                                            author="test", fidelity="verbatim")
            return self.store.evidence(ref)

        text = "# Travel\nboat\n\n# Plans\n```\n# code\n```\nGo north"
        old, plans = sync("1", text)
        new, same = sync("2", text.replace("boat", "ferry 🛳"))
        self.assertNotEqual(old, new)
        self.assertEqual(plans, same)
        self.assertFalse(Memory(self.store).search("boat"))
