from contextlib import closing, redirect_stdout
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from adenosine import InMemoryStore, LighthouseStore, Memory
from adenosine.cli import main
from adenosine.conversations import conversations, import_conversations


def chat():
    return dict(uuid="abc", updated_at="2026-03-01T12:00:00Z", name="Demo\n chat",
                summary="excluded", chat_messages=[
                    dict(uuid="a", parent_message_uuid=None, sender="human",
                         content=[dict(type="text", text="Hello")]),
                    dict(uuid="b", parent_message_uuid="a", sender="assistant", text="excluded",
                         content=[dict(type="thinking", thinking="excluded"),
                                  dict(type="text", text="Hi"),
                                  dict(type="tool_result", text="excluded"),
                                  dict(type="text", text="there")])])


def load(store, *rows, **kwargs):
    return import_conversations(store, io.StringIO(json.dumps(rows)), **kwargs)


class ConversationTests(unittest.TestCase):
    def test_snapshot(self):
        with InMemoryStore() as store:
            self.assertEqual(load(store, chat(), chat())["unchanged"], 1)
            source, = (r for r in store.records() if r.kind == "source")
            self.assertEqual(source.content, "Human: Hello\n\nAssistant: Hi\nthere")
            self.assertEqual(source.title, "Demo chat")
            self.assertEqual(source.origin, "claude:abc")
            self.assertEqual(source.fidelity, "model")
            ref, = store.evidence(source.ref)
            exchange = store.get(ref)
            self.assertEqual(exchange.content, source.content)
            self.assertEqual([turn.speaker for turn in exchange.turns], ["Human", "Assistant"])
            self.assertEqual([source.content[turn.start:turn.end] for turn in exchange.turns],
                             ["Human: Hello", "Assistant: Hi\nthere"])
            self.assertEqual(load(store, chat())["unchanged"], 1)
            self.assertEqual(load(store, dict(chat(), name="Edited"))["changed"], 1)
            self.assertEqual(load(store, chat(), private_topic="test")["imported"], 1)
            self.assertEqual(load(store, chat(), private_topic="test")["unchanged"], 1)

    def test_message_spans_and_orphans(self):
        row = chat()
        turns = [("assistant", "Initial 🪁"), ("human", "次は？\nHuman: a quoted line"),
                 ("assistant", "Answer\n\n# Heading\nAssistant: still one message"),
                 ("assistant", "Continuation"), ("human", None), ("assistant", "After hidden turn"),
                 ("human", "Unanswered")]
        row["chat_messages"] = [
            dict(uuid=str(i), parent_message_uuid=str(i - 1) if i else None, sender=speaker,
                 content=[dict(type="text", text=body)] if body else [])
            for i, (speaker, body) in enumerate(turns)]
        with InMemoryStore() as store:
            load(store, row)
            source, = (r for r in store.records() if r.kind == "source")
            refs = store.evidence(source.ref)
            records = [store.get(ref) for ref in refs]
            self.assertEqual(len(records), 4)
            self.assertEqual("".join(r.content for r in records), source.content)
            self.assertEqual([len(r.turns) for r in records], [1, 3, 1, 1])
            self.assertEqual([r.speaker for r in records], ["Assistant", "", "Assistant", "Human"])
            for i, record in enumerate(records):
                self.assertEqual(record.content, source.content[record.start:record.end])
                self.assertEqual(record.previous, refs[i - 1] if i else None)
                self.assertEqual(record.following, refs[i + 1] if i + 1 < len(refs) else None)
            visible = [source.content[t.start:t.end] for r in records for t in r.turns]
            self.assertEqual(visible, [f"{speaker.capitalize()}: {body}" for speaker, body in turns if body])
            self.assertFalse(store.audit()["broken"])

    def test_legacy_import_stays_unchanged(self):
        with InMemoryStore() as store:
            source = store.ingest("Human: Hello\n\nAssistant: Hi\nthere", title="Demo chat",
                                  date="2026-03-01", origin="claude:abc", media="chat",
                                  author="claude-export", fidelity="model", turns=())
            refs = store.evidence(source)
            self.assertEqual(len(refs), 2)
            self.assertEqual(load(store, chat())["unchanged"], 1)
            store.rebuild()
            self.assertEqual(store.evidence(source), refs)
            self.assertTrue(all(not store.get(ref).turns for ref in refs))

    def test_skip_and_continue(self):
        branch = chat()
        branch["chat_messages"].append(dict(branch["chat_messages"][1], uuid="c"))
        blank = chat()
        for m in blank["chat_messages"]:
            m["content"] = []
        with InMemoryStore() as store:
            report = load(store, branch, blank, {}, chat())
            self.assertEqual(report, dict(total=4, nonlinear=1, empty=1, invalid=1,
                                          imported=1, unchanged=0, changed=0))

    def test_streaming(self):
        large = dict(chat(), name="雪" * 150000)
        stream = io.StringIO(json.dumps([large, chat()], ensure_ascii=False))
        self.assertEqual(list(conversations(stream)), [large, chat()])
        for bad in ["{}", "[{},]", "[{} {}]", "[{", "[] []"]:
            with self.assertRaises(ValueError):
                list(conversations(io.StringIO(bad)))


class LighthouseImportCliTests(unittest.TestCase):
    def test_import_into_backfilled_index_and_resume(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            export = folder / "conversations.json"
            export.write_text(json.dumps([chat()]), encoding="utf-8")
            db = folder / "library.sqlite3"
            args = ["--lexical", "import-conversations", "--lighthouse", str(export)]

            with patch.dict("os.environ", LIGHTHOUSE_TRANSCRIPTS_DIR=str(folder)):
                with self.assertRaisesRegex(SystemExit, "No Lighthouse library"):
                    main(args)
                self.assertFalse(db.exists())

                with closing(sqlite3.connect(db)) as conn:
                    conn.execute("CREATE TABLE transcripts(id TEXT PRIMARY KEY)")
                    conn.execute("INSERT INTO transcripts VALUES ('host-original')")
                    conn.commit()
                    with self.assertRaisesRegex(SystemExit, "Run Lighthouse backfill first"):
                        main(args)
                    LighthouseStore(conn).initialize_schema()
                    conn.commit()

                for count in ("imported", "unchanged"):
                    with redirect_stdout(io.StringIO()) as output:
                        main(args)
                    self.assertEqual(json.loads(output.getvalue())[count], 1)

                with closing(sqlite3.connect(db)) as conn:
                    store = LighthouseStore(conn)
                    hit, = Memory(store).search("Hello", kind="passage")
                    self.assertEqual(hit.record.origin, "claude:abc")
                    self.assertEqual(hit.record.provenance, "ingested_transcript")
                    self.assertEqual(conn.execute("SELECT id FROM transcripts").fetchall(), [("host-original",)])
                    self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_schema WHERE name='memory'").fetchone())


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.store = InMemoryStore()
        self.addCleanup(self.store.close)
        self.memory = Memory(self.store)

    def capture(self, text, **changes):
        meta = dict(title="Conversation", date="2026-01-01", media="transcript",
                    fidelity="verbatim", author="host")
        source = self.store.ingest(text, **(meta | changes))
        return source, self.store.evidence(source)

    def test_plain_transcripts_and_passage_fallback(self):
        text = "\r\nHuman: Ask 🧭\r\nAssistant: First reply\r\n```\nHuman: Example\n```\r\n" \
               "Assistant: Second reply\r\nHuman: Still waiting\r\n"
        _, refs = self.capture(text)
        first, last = (self.memory.read(ref).record for ref in refs)
        self.assertEqual([turn.speaker for turn in first.turns], ["Human", "Assistant", "Assistant"])
        self.assertEqual(last.speaker, "Human")
        self.assertEqual(first.content + last.content, text)
        for body, media in ((text, "document"), ("Alice: One\nBob: Two", "chat")):
            _, refs = self.capture(body, media=media)
            self.assertTrue(all(not self.store.get(ref).turns for ref in refs))

    def test_long_result_exact_paging_and_single_index_id(self):
        text = "Human: What happened?\n\nAssistant: " + "ongoing detail. " * 640 + "Final answer, starfruit."
        source, (ref,) = self.capture(text)
        result, = self.memory.search("starfruit", kind="passage")
        self.assertEqual(result.record.ref, ref)
        self.assertIn("starfruit", result.record.content)
        self.assertTrue(result.opening.startswith("Human: What happened?"))
        self.assertEqual(result.record.content, text[result.offset:result.offset + 4000])
        self.assertEqual(result.record.source, source)
        self.assertEqual(result.public()["record"]["turns"][1]["speaker"], "Assistant")
        pages = [self.memory.read(ref)]
        while pages[-1].next_offset is not None:
            pages.append(self.memory.read(ref, offset=pages[-1].next_offset))
        self.assertEqual("".join(p.record.content for p in pages), text)
        self.assertEqual(self.memory.search("happened", kind="passage")[0].record.ref, ref)

    def test_expand_is_scoped_to_one_revision_and_does_not_reinforce(self):
        text = "\n".join(f"Human: Topic {i}\nAssistant: Reply {i}" for i in range(6))
        source, refs = self.capture(text)
        _, newer = self.capture(text, replaces=source)
        _, private = self.capture(text, private_topic="private")
        found = self.memory.search(newer[2], conversation_id="test", turn_id="1")
        self.assertEqual([p.record.ref for p in found], [newer[2]])
        window = self.memory.expand(newer[2])
        self.assertEqual([p.record.ref for p in window], newer[:5])
        window = self.memory.expand(refs[4], 1, 8)
        self.assertEqual([p.record.ref for p in window], refs[3:])
        self.assertTrue(all("historical" in p.record.flags for p in window))
        self.assertEqual([p.record.ref for p in self.memory.expand(refs[0], 0, 0)], refs[:1])
        with self.assertRaises(KeyError):
            self.memory.expand(private[2])
        scoped = Memory(self.store, private_topic="private")
        self.assertEqual([p.record.ref for p in scoped.expand(private[2])], private[:5])
        with self.assertRaises(ValueError):
            self.memory.expand(source)
        with self.assertRaises(ValueError):
            self.memory.expand(refs[0], -1)
        (_, retrieval), = self.store.retrievals()
        self.assertEqual(retrieval["direct"], [newer[2]])
        self.assertEqual(list(self.store.uses()), [])

    def test_exchange_ids_are_l2_members(self):
        _, refs = self.capture("Human: Ask about the harbor\nAssistant: Sail at 8\n"
                               "Human: Ask about luggage\nAssistant: Bring one bag")
        for question in ("When is the ferry?", "When can I sail with luggage?"):
            self.memory.write("use", question, looked_up=refs, helpful=refs)
        cluster, = self.memory.clusters()
        self.assertEqual(set(cluster.members), set(refs))
