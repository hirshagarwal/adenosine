import io
import json
import unittest

from adenosine import InMemoryStore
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
            self.assertEqual([store.get(r).speaker for r in store.evidence(source.ref)],
                             ["Human", "Assistant"])
            self.assertEqual(load(store, chat())["unchanged"], 1)
            self.assertEqual(load(store, dict(chat(), name="Edited"))["changed"], 1)
            self.assertEqual(load(store, chat(), private_topic="test")["imported"], 1)
            self.assertEqual(load(store, chat(), private_topic="test")["unchanged"], 1)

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
