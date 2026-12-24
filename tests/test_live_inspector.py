"""The live inspector traces real calls and reports weight changes in plain terms."""
import argparse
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
        self.addCleanup(self.lab.store.close)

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


if __name__ == "__main__":
    unittest.main()
