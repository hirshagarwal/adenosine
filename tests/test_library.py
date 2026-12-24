"""Public package, standalone launchers and Lighthouse transcript capture."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from adenosine import InMemoryStore, Memory, SQLiteStore
from adenosine.lighthouse import ingest_transcript


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


class LibraryTests(unittest.TestCase):
    def test_import_isolated_from_checkout_module_names_and_optional_packages(self):
        script = """
import sys
sys.path.insert(0, sys.argv[1])
import adenosine
from adenosine.lighthouse import ingest_transcript
assert not set(sys.modules).intersection({
    'memory', 'records', 'stores', 'semantics', 'lighthouse', 'transcript_store',
    'numpy', 'mcp', 'onnxruntime', 'tokenizers',
})
with adenosine.InMemoryStore() as store:
    assert adenosine.Memory(store).read().record.ref == 'L1'
"""
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run([sys.executable, "-I", "-S", "-c", script, str(SRC)],
                                    cwd=tmp, check=True, capture_output=True)
            self.assertEqual(result.stdout, b"")
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_module_and_script_share_library_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "host.db"
            with SQLiteStore(path) as store:
                Memory(store, author="host").write("L1", "Shared context")
            with self.assertRaises(sqlite3.ProgrammingError):
                store.get("L1")
            env = os.environ | {"PYTHONPATH": str(SRC)}
            out = subprocess.check_output([sys.executable, "-S", "-m", "adenosine",
                                           "--db", str(path), "--lexical", "read"],
                                          cwd=ROOT, env=env)
            record = json.loads(out)["record"]
            self.assertEqual(record["content"], "Shared context")
            self.assertEqual(record["author"], "host")


class TranscriptReader:
    """Small pages with the same offsets and revision fields as Lighthouse."""
    text = "Kai: Tuesday\r\nZoë: Bring the compass 🧭"
    tags = ["maps", "travel"]

    def __init__(self):
        self.calls = []

    def read(self, transcript_id, offset=0, revision=None):
        self.calls.append((offset, revision))
        end = min(offset + 12, len(self.text))
        return dict(id=transcript_id, title="Map room", tags=self.tags,
                    updated_at="2026-01-07T16:30:00+00:00", revision=3, chars=len(self.text),
                    content=self.text[offset:end], offset=offset,
                    next_offset=end if end < len(self.text) else None)


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.reader = TranscriptReader()
        self.store = InMemoryStore()
        self.addCleanup(self.store.close)

    def capture(self, **kwargs):
        return ingest_transcript(self.store, self.reader, "example", author="host",
                                 fidelity="summary", private_topic="club", **kwargs)

    def test_capture_and_revision(self):
        source = self.capture()
        self.assertEqual(self.reader.calls, [(0, None), (12, 3), (24, 3), (36, 3)])
        agent = Memory(self.store, private_topic="club")
        record = agent.read(source).record
        self.assertEqual(record.origin, "transcript:example")
        self.assertEqual(record.date, "2026-01-07")
        self.assertEqual(record.content, self.reader.text)
        self.assertEqual(record.topics, ("maps", "travel"))
        self.assertFalse(record.quotable)
        self.assertFalse(Memory(self.store).search("compass"))
        self.reader.text = "Kai: Wednesday"
        new = self.capture(replaces=source, date="2026-01-08")
        self.assertEqual(agent.read(new).record.replaces, source)
        self.assertFalse(agent.search("compass"))
        self.assertEqual(agent.search("compass", history=True)[0].record.source, source)

    def test_bad_pages_fail_before_ingestion(self):
        read = self.reader.read
        for bad in (dict(revision=4), dict(next_offset=None), dict(next_offset=12),
                    dict(id="other"), dict(offset=0)):
            def changed(transcript_id, offset, revision):
                page = read(transcript_id, offset, revision)
                return page | bad if offset else page

            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.reader.read = changed
                self.capture()
            self.assertEqual(list(self.store.records()), [])

    def test_capture_skips_excluded_tags_before_reading_additional_pages(self):
        self.reader.tags = ["maps"] * 16 + [" MEDITATION "]
        self.assertIsNone(self.capture())
        self.assertEqual(self.reader.calls, [(0, None)])
        self.assertEqual(list(self.store.records()), [])
