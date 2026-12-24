"""Exercise opt-in fetch logging across separate CLI invocations."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from adenosine import SQLiteStore
from adenosine.cli import main


class FetchCliTests(unittest.TestCase):
    def test_cross_process_archive_and_retry(self):
        with TemporaryDirectory() as folder:
            db = Path(folder) / "test.db"
            with SQLiteStore(db) as store:
                for text in ("Anima called", "Salary floor is $200k"):
                    store.ingest(text, title="Test", date="2025-01-01", media="note",
                                 author="fixture", fidelity="verbatim")

            def fetch(*args):
                out = StringIO()
                with redirect_stdout(out):
                    main(["--lexical", "--db", str(db), "fetch", *args])
                return json.loads(out.getvalue())

            first = ("Anima", "--conversation-id", "a", "--turn-id", "1",
                     "--prompt", "Where are we with Anima?", "--fetch-id", "lookup-1")
            self.assertEqual(fetch(*first)["fetch_id"], "lookup-1")
            fetch(*first)
            fetch("salary", "--conversation-id", "a", "--turn-id", "2")
            plain = fetch("Anima", "--no-intent", "--no-associations")
            linked = fetch("Anima", "--no-intent", "--token-budget", "200")
            self.assertEqual(len(plain["hits"]), 1)
            self.assertEqual(len(linked["hits"]), 2)
            self.assertLessEqual(linked["tokens"], 200)
            with SQLiteStore(db) as store:
                calls = dict(store.fetches())
                self.assertEqual(len(calls), 2)
                self.assertEqual(calls["lookup-1"]["prompt"], first[6])
                self.assertEqual(calls["lookup-1"]["query"], "Anima")
