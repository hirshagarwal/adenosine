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

    def test_fetch_returns_budgeted_context_and_learns_from_direct_matches(self):
        self.lab.open("demo")
        ids = dict(archive_id=self.lab.archive_id, conversation_id="tab-chat")
        for turn, query in enumerate(("boarding", "bikes"), 1):
            params = dict(ids, query=query, turn_id=str(turn), fetch_id=f"lookup-{turn}")
            entry, snap = self.lab.run("fetch", params)
            self.assertTrue(entry["ok"], entry.get("error"))
            self.assertEqual(entry["result"]["fetch_id"], params["fetch_id"])
            self.assertEqual(snap["counts"]["retrieval"], turn)
            self.assertEqual(len(snap["clusters"]), turn - 1)
        replay, snap = self.lab.run("fetch", params)
        self.assertTrue(replay["ok"], replay.get("error"))
        self.assertEqual(replay["changes"], [])
        self.assertEqual(len(list(self.lab.store.fetches())), 2)
        self.assertEqual(snap["counts"]["retrieval"], 2)

        entry, snap = self.lab.run("fetch", {"query": "boarding", "token_budget": 30})
        self.assertTrue(entry["ok"], entry.get("error"))
        result = entry["result"]
        self.assertEqual(result["token_budget"], 30)
        self.assertLessEqual(result["tokens"], 30)
        self.assertIsNone(result["fetch_id"])
        direct, related = result["hits"]
        self.assertEqual(direct["reason"], "direct")
        self.assertEqual(related["reason"], "association via " + direct["record"]["ref"])
        self.assertTrue(any(row["returned"] for row in entry["scores"]))
        self.assertTrue(any(span["name"] == "memory.fetch" for span in entry["trace"]["children"]))
        self.assertEqual(entry["changes"], [])
        self.assertEqual(snap["counts"]["retrieval"], 2)

        self.lab.run("reset", {"mode": "demo"})
        stale, snap = self.lab.run("fetch", params)
        self.assertFalse(stale["ok"])
        self.assertEqual(snap["counts"]["retrieval"], 0)

    def test_expand_can_record_context_on_the_fetch_that_delivered_it(self):
        self.lab.open("empty")
        source = self.lab.op_ingest("Human: Alpha\nAssistant: One\nHuman: Beta\nAssistant: Two", "Chat")
        anchor, following = source["passages"]
        fetch, _ = self.lab.run("fetch", dict(query=anchor, conversation_id="tab", turn_id="1"))
        self.assertTrue(fetch["ok"], fetch.get("error"))
        fetch_id = fetch["result"]["fetch_id"]
        expanded, snap = self.lab.run("expand", dict(exchange_id=anchor, fetch_id=fetch_id))
        self.assertTrue(expanded["ok"], expanded.get("error"))
        self.assertEqual([p["record"]["ref"] for p in expanded["result"]], [anchor, following])
        event = dict(self.lab.store.fetches())[fetch_id]
        self.assertEqual(event["expansions"][0]["refs"], [anchor, following])
        self.assertEqual(snap["counts"]["retrieval"], 1)
        self.assertFalse(snap["edges"])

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
        self.assertEqual(snap["counts"]["passage"], 2)
        self.assertEqual(snap["clusters"], [])
        self.assertFalse(snap["l1"]["directory"])
        questions = ("What time does the morning ferry leave Pier 9 and are bikes welcome?",
                     "Do I need a bike reservation and when does boarding close?")
        for i, question in enumerate(questions, 1):
            e, _ = self.lab.run("search", {"query": question, "kind": "passage"})
            self.assertEqual(e["changes"], [])
            helpful = [p["record"]["ref"] for p in e["result"]["direct"][:2]
                       if [t["speaker"] for t in p["record"]["turns"]] == ["Human", "Assistant"]]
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
        self.assertEqual(snap["counts"]["passage"], 2)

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

    def test_search_turns_update_l2_without_explicit_feedback(self):
        self.lab.open("demo")
        ids = {"archive_id": self.lab.archive_id, "conversation_id": "tab-chat"}
        first, second = [s["passages"][0]["ref"] for s in self.lab.sources()]
        start, snap = self.lab.run("search", dict(ids, query=first, turn_id="1"))
        self.assertTrue(start["ok"], start.get("error"))
        self.assertEqual(snap["counts"]["retrieval"], 1)
        self.assertEqual(snap["clusters"], [])
        finish, snap = self.lab.run("search", dict(ids, query=second, turn_id="2"))
        self.assertTrue(finish["ok"], finish.get("error"))
        self.assertEqual(snap["counts"]["retrieval"], 2)
        self.assertFalse(snap["uses"])
        edge, = snap["edges"]
        self.assertEqual({edge["a"], edge["b"]}, {first, second})
        self.assertEqual(edge["automatic"]["support"], 1)
        self.assertTrue(edge["automatic"]["grouped"])
        group, = snap["clusters"]
        self.assertEqual(set(group["retrievals"]), set(edge["automatic"]["turns"]))
        self.assertTrue(snap["l1"]["directory"])
        self.assertTrue(any("Automatic link" in c["text"] for c in finish["changes"]))
        l2, _ = self.lab.run("read", {"ref": "L2"})
        self.assertIn(group["ref"], l2["result"]["record"]["content"])
        replay, snap = self.lab.run("search", dict(ids, query=second, turn_id="2"))
        self.assertEqual(replay["changes"], [])
        self.assertEqual(snap["counts"]["retrieval"], 2)
        _, snap = self.lab.run("use", dict(question="Ferry", helpful=[first, second], looked_up=[first, second]))
        self.assertEqual(len(snap["uses"]), 1)
        self.assertEqual(snap["edges"][0]["support"], 1)
        self.assertEqual(snap["edges"][0]["automatic"], edge["automatic"])

    def test_ranked_links_distinguish_weak_pairs_inside_a_group(self):
        self.lab.open("empty")
        def hits(term):
            source = self.lab.store.ingest(
                "\n\n".join(f"{term} {i}" for i in range(20)), title=term,
                date=self.lab.now, media="document", author="test", fidelity="verbatim")
            return self.lab.store.evidence(source)

        left, right = hits("boarding"), hits("salary")
        for turn, direct in enumerate((left, right)):
            self.lab.memory.record_retrieval("demo", str(turn), "query", direct)
        snap = self.lab.snapshot()
        group, = snap["clusters"]
        self.assertEqual(set(group["members"]), set(left[:3] + right[:3]))
        self.assertEqual(len(snap["edges"]), 9)
        self.assertEqual(sum(e["automatic"]["grouped"] for e in snap["edges"]), 6)
        self.assertEqual(snap["policy"]["retrieval_min_support"], .4)

    def test_search_turns_respect_conversation_history_and_reset(self):
        self.lab.open("demo")
        first, second = [s["passages"][0]["ref"] for s in self.lab.sources()]
        archive = self.lab.archive_id
        for query, conversation in [(first, "first-chat"), (second, "new-chat")]:
            entry, snap = self.lab.run("search", dict(query=query, archive_id=archive,
                                                     conversation_id=conversation, turn_id="1"))
            self.assertTrue(entry["ok"], entry.get("error"))
        self.assertEqual(snap["counts"]["retrieval"], 2)
        self.assertFalse(snap["edges"])
        for options in [{"history": True}, {"as_of": self.lab.now}]:
            entry, snap = self.lab.run("search", dict(query=second, archive_id=archive,
                                                     conversation_id="first-chat", turn_id="2", **options))
            self.assertTrue(entry["ok"], entry.get("error"))
            self.assertEqual(entry["changes"], [])
            self.assertEqual(snap["counts"]["retrieval"], 2)
        self.lab.run("reset", {"mode": "demo"})
        entry, snap = self.lab.run("search", dict(query=second, archive_id=archive,
                                                 conversation_id="first-chat", turn_id="2"))
        self.assertFalse(entry["ok"])
        self.assertEqual(snap["counts"]["retrieval"], 0)

    def test_inspector_expands_and_pages_long_exchanges(self):
        self.lab.open("empty")
        text = "Human: First\nAssistant: " + "🧭" * 4200 + "\nHuman: Second\nAssistant: Done"
        source = self.lab.op_ingest(text, "Chat")
        first, second = source["passages"]
        entry, _ = self.lab.run("expand", {"exchange_id": second})
        self.assertTrue(entry["ok"], entry.get("error"))
        early, late = entry["result"]
        self.assertEqual([early["record"]["ref"], late["record"]["ref"]], [first, second])
        self.assertEqual(early["next_offset"], 4000)
        tail = self.lab.op_read(first, offset=early["next_offset"])
        self.assertEqual(early["record"]["content"] + tail["record"]["content"], text[:late["record"]["start"]])
        self.assertEqual(entry["changes"], [])
        self.assertEqual(list(self.lab.store.uses()), [])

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
                    self.assertEqual(first["snapshot"]["counts"]["passage"], 2)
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
