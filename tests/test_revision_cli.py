"""Check edit guards and revision paging through the command line."""
import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from adenosine.cli import main


class RevisionCliTests(unittest.TestCase):
    def test_shared_revision_commands(self):
        with TemporaryDirectory() as tmp:
            def run(*args):
                out = StringIO()
                with redirect_stdout(out):
                    main(["--lexical", "--db", str(Path(tmp)/"history.db"),
                          "--l1-token-budget", "1600", "--l1-character-budget", "4800", *args])
                return json.loads(out.getvalue())

            original = "## Evolving Mental Model\n" + "Note " * 850 + "\n## Active Topics\n- Demo"
            run("write", "L1", original, "--expected-revision", "0")
            run("write", "L1", "Revised", "--expected-revision", "1")
            with self.assertRaises(SystemExit):
                run("write", "L1", "Lost update", "--expected-revision", "1")
            page = run("read", "L1", "--revision", "1")
            tail = run("read", "L1", "--revision", "1", "--offset", str(page["next_offset"]))
            self.assertEqual(page["record"]["content"] + tail["record"]["content"], original)
            run("restore-revision", "L1", "1", "--expected-revision", "2")
            self.assertEqual(run("read", "L1")["record"]["revision"], 3)
            ref = "ideas/portable-memory.md"
            run("write-concept", ref, "Portable memory", "First draft")
            with self.assertRaises(SystemExit):
                run("write-concept", ref, "Portable memory", "Unintended replacement")
            run("write-concept", ref, "Portable memory", "Updated", "--expected-revision", "1")
            run("retire-concept", ref, "--expected-revision", "2")
            history = run("revision-history", ref, "--offset", "1", "--limit", "1")
            self.assertEqual(history["revisions"][0]["revision"], 2)
            self.assertEqual(history["next_offset"], 2)
            run("restore-revision", ref, "1", "--expected-revision", "3")
            self.assertEqual(run("read", ref)["record"]["content"], "First draft")
