"""The live inspector traces real calls and reports weight changes in plain terms."""
import argparse
import json
import threading
from unittest.mock import patch
from urllib.request import Request, urlopen
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import unittest

PATH = Path(__file__).resolve().parents[1] / "visualization" / "live.py"
spec = spec_from_file_location("live_inspector", PATH)
live = module_from_spec(spec)
spec.loader.exec_module(live)


class LiveInspectorTests(unittest.TestCase):
    def setUp(self):
        args = argparse.Namespace(lexical=True, model_dir=None, db=None, corpus=None)
        self.lab = live.Lab(args)
        self.lab.open("seed")
        self.addCleanup(lambda: self.lab.store.close())

    def test_search_trace_and_ranking(self):
        entry, _ = self.lab.run("search", {"query": "how do guests reach the launch?"})
        self.assertTrue(entry["ok"], entry.get("error"))
        names = set()

        def walk(span):
            names.add(span["name"])
            for child in span["children"]:
                walk(child)
        walk(entry["trace"])
        self.assertTrue({"memory.search", "store.candidates", "memory._score_parts"} <= names)
        self.assertGreater(entry["trace"]["sqlCount"], 0)
        returned = [h["record"]["ref"] for h in entry["result"]["direct"]]
        ranked = [r["ref"] for r in entry["scores"] if r["returned"]]
        self.assertEqual(set(ranked), set(returned))
        self.assertEqual(entry["changes"], [])

    def test_feedback_promotes_then_decays(self):
        hiring = next(s for s in self.lab.snapshot()["sources"] if s["title"] == "Hiring sync")
        passages = [p["ref"] for p in hiring["passages"][:2]]  # no seeded feedback here
        first = self.lab.run("use", {"question": "unload", "looked_up": passages, "helpful": passages})[0]
        self.assertIn("weight", {c["kind"] for c in first["changes"]})
        second = self.lab.run("use", {"question": "unload", "looked_up": passages, "helpful": passages})[0]
        self.assertTrue(any("promoted" in c["text"] for c in second["changes"]), second["changes"])
        later = self.lab.run("clock", {"days": 120})[0]
        self.assertTrue(any("fell below" in c["text"] for c in later["changes"]), later["changes"])

    def test_rejected_calls_are_reported(self):
        entry, _ = self.lab.run("use", {"question": "x", "looked_up": ["L2"], "helpful": []})
        self.assertFalse(entry["ok"])
        self.assertIn("individual passages", entry["error"])

    def test_conversation_to_group_and_context(self):
        self.lab.open("demo")
        snap = self.lab.snapshot()
        self.assertEqual(snap["imported"]["imported"], 2)
        self.assertEqual(snap["counts"]["passage"], 4)
        self.assertEqual(snap["clusters"], [])
        self.assertFalse(snap["l1"]["directory"])
        questions = ("What time does the morning ferry leave Pier 9 and are bikes welcome?",
                     "Do I need a bike reservation and when does boarding close?")
        for i, question in enumerate(questions, 1):
            e, _ = self.lab.run("search", {"query": question, "kind": "passage"})
            self.assertEqual(e["changes"], [])
            helpful = [p["record"]["ref"] for p in e["result"]["direct"][:2]
                       if p["record"]["speaker"] == "Assistant"]
            self.assertEqual(len(helpful), 2)
            e, snap = self.lab.run("use", dict(question=question, looked_up=helpful, helpful=helpful))
            self.assertTrue(e["ok"], e.get("error"))
            self.assertEqual(snap["edges"][0]["support"], i)
            self.assertEqual(len(snap["clusters"]), i - 1)
        group, = self.lab.memory.clusters()
        self.assertEqual(snap["l1"]["directory"], (group.summary(),))
        self.assertEqual(self.lab.memory.read("L2").record.content, group.summary())
        _, snap = self.lab.run("clock", {"days": 90})
        self.assertEqual(snap["clusters"], [])
        self.assertFalse(snap["l1"]["directory"])
        self.assertEqual(snap["counts"]["passage"], 4)

        args = dict(content="Reserve a bike space", topic="Travel", item="Ferry",
                    fact="Reservation", evidence=helpful)
        entry, snap = self.lab.run("state", args)
        self.assertTrue(entry["ok"], entry.get("error"))
        self.assertIn("unconfirmed", snap["states"][0]["flags"])
        self.assertIn("topic:Travel", snap["l1"]["directory"][0])
        _, snap = self.lab.run("focus", dict(content="Book tickets", evidence=[entry["result"]["ref"]]))
        self.assertEqual(snap["l1"]["content"], "Book tickets")
        self.assertEqual(snap["l1"]["directory"], self.lab.memory.read().directory)

    def test_unsupported_groups_and_revision(self):
        self.lab.open("demo")
        s, t = self.lab.sources()
        pair = [src["passages"][0]["ref"] for src in (s, t)]
        for _ in range(2):
            self.lab.run("use", dict(question="Ferry", helpful=pair, looked_up=pair))
        _, snap = self.lab.run("ingest", dict(title="Revision", content="Changed", replaces=s["ref"]))
        self.assertTrue(snap["edges"][0]["strong"])
        self.assertFalse(snap["edges"][0]["promoted"])
        self.assertFalse(snap["clusters"])

    def test_snapshot_and_browsing_are_bounded_and_public(self):
        self.lab.open("empty")
        store = self.lab.store
        for i in range(live.SOURCE_PAGE + 1):
            self.lab.op_ingest("A: First\n" * 34, f"Chat {i}")
        hidden = store.ingest("Off limits", title="Hidden", date="2026-01-01", media="chat",
                              fidelity="model", author="host", private_topic="secret")
        with patch.object(store, "records", side_effect=AssertionError("full archive scan")):
            snap = self.lab.snapshot()
            self.assertTrue(self.lab.run("search", dict(query="First"))[0]["ok"])
        self.assertNotIn(hidden, json.dumps(snap))
        self.assertEqual(snap["counts"]["passage"], 34 * (live.SOURCE_PAGE + 1))
        self.assertEqual(len(snap["sources"]), live.SOURCE_PAGE)
        last, = self.lab.sources(live.SOURCE_PAGE)
        self.assertEqual(last["size"], 34)
        self.assertEqual(len(last["passages"]), 3)
        self.assertEqual(self.lab.passages(last["ref"], 3)[0]["ref"], store.evidence(last["ref"])[3])
        self.assertEqual(self.lab.passages(hidden), [])
        self.assertFalse(self.lab.run("read", dict(ref=hidden))[0]["ok"])

    def test_http_upload_uses_streaming_importer_without_logging_export(self):
        with live.ThreadPoolExecutor(max_workers=1) as worker:
            lab = live.Lab(self.lab.args)
            worker.submit(lab.open, "empty").result()
            with live.LocalServer(0, lab, worker) as server:
                with self.assertRaises(OSError):
                    with live.LocalServer(server.server_port, lab, worker):
                        pass
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    url = f"http://127.0.0.1:{server.server_port}/api/"

                    def post(data):
                        request = Request(url + "conversations", data=data.encode("utf-8-sig"),
                                          headers={"Content-Type": "application/json"})
                        with urlopen(request, timeout=5) as response:
                            return json.load(response)

                    rows = json.loads(live.DEMO.read_text("utf-8"))
                    rows[0]["chat_messages"][0]["content"].append(
                        {"type": "tool_result", "text": "SECRET" * 20000})
                    upload = json.dumps(rows)
                    first = post(upload)
                    self.assertTrue(first["entry"]["ok"])
                    self.assertEqual(first["snapshot"]["counts"]["passage"], 4)
                    self.assertNotIn("SECRET", json.dumps(first))
                    self.assertEqual(post(upload)["entry"]["result"]["unchanged"], 2)
                    rows[0]["name"] = "Edited"
                    self.assertEqual(post(json.dumps(rows))["entry"]["result"]["changed"], 1)
                    rows[0]["uuid"] = "another"
                    partial = post("[" + json.dumps(rows[0]) + ",]")
                    self.assertFalse(partial["entry"]["ok"])
                    self.assertEqual(partial["snapshot"]["counts"]["source"], 3)
                    with urlopen(url + "state", timeout=5) as response:
                        state = json.load(response)
                    self.assertNotIn("SECRET", json.dumps(state))
                    self.assertEqual(len(state["log"]), 4)
                    base = f"http://127.0.0.1:{server.server_port}/"
                    for asset in ("adenosine-mark.svg", "adenosine-icon.svg"):
                        with urlopen(base + asset, timeout=5) as response:
                            self.assertEqual(response.status, 200)
                            self.assertTrue(response.headers["Content-Type"].startswith("image/svg+xml"))
                            self.assertIn(b"<svg", response.read())
                finally:
                    server.shutdown()
                    thread.join()
                    worker.submit(lab.store.close).result()


if __name__ == "__main__":
    unittest.main()
