"""Exercise real client/server framing across two separate server lifetimes."""
import asyncio
from importlib.util import find_spec
import json
from pathlib import Path
import sys
import tempfile
import unittest

from adenosine import SQLiteStore


@unittest.skipUnless(find_spec("mcp"), "optional MCP SDK needed")
class StdioTests(unittest.TestCase):
    def test_tools_and_two_clients(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def run(path, writer, citation):
            params = StdioServerParameters(command=sys.executable, args=[
                "-B", "-m", "adenosine",
                "--db", str(path), "--lexical", "--agent", writer, "serve"])
            async with stdio_client(params) as (reader, sender):
                async with ClientSession(reader, sender) as client:
                    await client.initialize()
                    tools = await client.list_tools()
                    self.assertEqual({t.name for t in tools.tools}, {
                        "read", "write", "search", "fetch", "revision_history", "write_concept",
                        "restore_revision", "retire_concept",
                    })

                    async def call(tool, **kwargs):
                        response = await client.call_tool(tool, kwargs)
                        self.assertFalse(response.isError, str(response.content))
                        return response.structuredContent or json.loads(response.content[0].text)

                    if writer == "alpha":
                        await call("write", ref="L1", content="Prepare the brief")
                        await call("write", ref="state", content="Friday", topic="work",
                                   item="brief", fact="deadline", evidence=[citation])
                        created = await call("write_concept", ref="projects/job.md", title="Job",
                                             content="First interview", evidence=[citation])
                        self.assertEqual(created["revision"], 1)
                        denied = await client.call_tool("write", {"ref": "note", "content": "test"})
                        self.assertTrue(denied.isError)
                    else:
                        current = await call("read")
                        self.assertEqual(current["record"]["author"], "alpha")
                        self.assertEqual(current["record"]["content"], "Prepare the brief")
                        self.assertIn("Friday", " ".join(current["directory"]))
                        found = await call("search", query="Friday", kind="passage")
                        self.assertEqual(found["direct"][0]["record"]["ref"], citation)
                        self.assertIsNone(found["suggestion"])
                        recall = await call("fetch", query="Friday", token_budget=200)
                        self.assertTrue(any("Friday" in h["record"]["content"] for h in recall["hits"]))
                        self.assertIsNone(recall["fetch_id"])
                        self.assertLessEqual(recall["tokens"], 200)
                        original = await call("read", ref=citation)
                        self.assertTrue(original["record"]["quotable"])
                        await call("write", ref="use", content="Which deadline?",
                                   looked_up=[citation], helpful=[citation])
                        await call("write", ref="L1", content="Ready to review", expected_revision=1)
                        original = await call("read", ref="L1", revision=1)
                        self.assertEqual(original["record"]["content"], "Prepare the brief")
                        ref = "projects/job.md"
                        changed = await call("write_concept", ref=ref, title="Job", content="Second interview",
                                             expected_revision=1)
                        self.assertEqual(changed["revision"], 2)
                        stale = await client.call_tool("write_concept", dict(ref=ref, title="Job",
                                                       content="Overwritten", expected_revision=1))
                        self.assertTrue(stale.isError)
                        await call("retire_concept", ref=ref, expected_revision=2)
                        await call("restore_revision", ref=ref, revision=1, expected_revision=3)
                        history = await call("revision_history", ref=ref, limit=2)
                        self.assertEqual(history["next_offset"], 2)
                        self.assertEqual([v["revision"] for v in history["revisions"]], [4, 3])
                        self.assertTrue(history["revisions"][1]["retired"])
                        self.assertEqual((await call("read", ref=ref))["record"]["content"], "First interview")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mcp.db"
            store = SQLiteStore(path)
            source = store.ingest("Due Friday", title="brief", date="2026-01-01",
                                  media="note", fidelity="verbatim", author="fixture")
            citation = store.evidence(source)[0]
            store.close()
            for name in ("alpha", "beta"):
                asyncio.run(asyncio.wait_for(run(path, name, citation), timeout=45))
            check = SQLiteStore(path)
            try:
                self.assertEqual(list(check.retrievals()), [])
                self.assertEqual(check.get("L1").author, "beta")
                self.assertEqual(next(check.uses())[1]["helpful"], [citation])
            finally:
                check.close()
