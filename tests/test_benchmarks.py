import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmarks import evaluate
from benchmarks.corpus import DECISIONS, EXAMPLES, generate, generated_corpus, load
from benchmarks.report import compare, failures, summarize
from benchmarks.retrieval import measure


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / EXAMPLES.name).write_bytes(EXAMPLES.read_bytes())

    def test_seed_and_repeatability(self):
        first = generated_corpus(20, 123, self.root)
        self.assertEqual(first, generated_corpus(20, 123, self.root))
        self.assertNotEqual(first.read_bytes(), generated_corpus(20, 456, self.root).read_bytes())
        rows, _ = load(first)
        self.assertEqual(len(rows), 23)
        self.assertEqual(rows[3:], list(generate(20, 123)))
        self.assertTrue(any(len(r["content"]) > 6000 for r in rows))
        self.assertTrue(any(not r["questions"] for r in rows))
        a = measure(rows, ["keyword"])
        b = measure(rows, ["keyword"])
        self.assertEqual(a["questions"], 24)
        self.assertEqual(a["broken"], 0)
        self.assertEqual(a["integrity"], "ok")
        checks = set()
        for x, y in zip(a["modes"]["keyword"], b["modes"]["keyword"], strict=True):
            self.assertEqual(x["found"], y["found"])
            self.assertTrue(all(x["checks"].values()))
            checks.update(x["checks"])
        self.assertEqual(checks, {"privacy", "visibility", "supersession"})

    def test_invalid_labels_fail_loudly(self):
        rows, _ = load(EXAMPLES)
        for bad in ["absent", "Inés:"]:
            rows[0]["questions"][0]["answers"] = [bad]
            with self.assertRaisesRegex(ValueError, "line 1.*exactly one passage"):
                measure(rows, ["keyword"])
        path = self.root / "bad.jsonl"
        path.write_bytes(EXAMPLES.read_bytes() * 2)
        with self.assertRaisesRegex(ValueError, "line 4.*unique"):
            load(path)
        path.write_text("", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no questions"):
            load(path)

    def test_generated_decisions_are_unambiguous_even_with_distractors(self):
        facts = set()
        queries = set()
        for row in generate(3500, 42):
            matches = [decision for decision, *_ in DECISIONS if decision in row["content"]]
            self.assertEqual(len(matches), 1)
            fact = (row["title"], matches[0])
            self.assertNotIn(fact, facts)
            facts.add(fact)
            for question in row["questions"]:
                self.assertNotIn(question["query"], queries)
                queries.add(question["query"])

    def test_metrics_and_change_detection(self):
        cases = [dict(case="1.1", rank=1, complete=True, ms=1, tokens=50),
                 dict(case="1.2", rank=2, complete=False, ms=3, tokens=100),
                 dict(case="2.1", rank=0, complete=False, ms=20, tokens=0)]
        s = summarize(cases)
        self.assertEqual(s["top1"], 1/3)
        self.assertEqual(s["top5"], 2/3)
        self.assertEqual(s["complete"], 1/3)
        self.assertEqual(s["mrr"], .5)
        self.assertEqual((s["p50"], s["p95"], s["tokens"]), (3, 20, 50))
        old = dict(corpus_sha256="a", modes={"keyword": cases})
        new = dict(corpus_sha256="a", modes={"keyword": [cases[0], cases[1] | {"rank": 0},
                                                        cases[2] | {"rank": 1}]})
        diff = compare(new, old)["keyword"]
        self.assertEqual(diff["lost"], ["1.2"])
        self.assertEqual(diff["gained"], ["2.1"])
        with self.assertRaisesRegex(ValueError, "corpus differs"):
            compare(old, new | {"corpus_sha256": "b"})

    def test_reports_gates_and_comparison(self):
        first = self.root / "first.md"
        second = self.root / "second.md"
        # Make a deliberate miss independent of future improvements on the examples.
        path = self.root / "miss.jsonl"
        rows, _ = load(EXAMPLES)
        rows[0]["questions"][0]["query"] = "unindexedword"
        path.write_text(json.dumps(rows[0]) + "\n", encoding="utf-8")
        common = ["--corpus", str(path), "--mode", "keyword"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(evaluate.main(common + ["--report", str(first)]), 0)
            self.assertEqual(evaluate.main(common + ["--report", str(second), "--baseline",
                                                      str(first), "--min-hit5", "1"]), 1)
        report = second.read_text(encoding="utf-8")
        raw = second.with_suffix(".json").read_text(encoding="utf-8")
        for title in ["## Retrieval", "## By question type", "## Checks",
                      "## Cases to inspect", "## Change from baseline", "**FAIL**"]:
            self.assertIn(title, report)
        for private in ["unindexedword", "next to the ferry terminal"]:
            self.assertNotIn(private, raw + report)
        result = json.loads(raw)
        self.assertEqual(result["changes"]["keyword"]["top1"], 0)
        result["min_hit5"] = 0
        result["modes"]["keyword"][0]["checks"]["privacy"] = False
        self.assertTrue(failures(result))

    @patch("benchmarks.evaluate.MiniLM", side_effect=ImportError)
    def test_optional_model(self, model):
        self.assertEqual(evaluate.select_modes("keyword", self.root), (["keyword"], None, None))
        model.assert_not_called()
        modes, encoder, reason = evaluate.select_modes("auto", self.root)
        self.assertEqual(modes, ["keyword"])
        self.assertIsNone(encoder)
        self.assertIn("skipped", reason)
        with self.assertRaisesRegex(ValueError, "Hybrid search needs"):
            evaluate.select_modes("both", self.root)
