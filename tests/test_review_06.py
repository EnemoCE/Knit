# SPDX-License-Identifier: AGPL-3.0-only
import unittest
import tempfile
from pathlib import Path
from knit.memory import Memory
from knit.facts import Facts
try:
    from knit.server import make_server
except ModuleNotFoundError as ex:
    if ex.name != "mcp":
        raise
    make_server = None

@unittest.skipUnless(make_server, "Install MCP")
class Tool(unittest.IsolatedAsyncioTestCase):
    async def lookup(self, recorded):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "store.sqlite"
            m = Memory(db, "A")
            m.put("doc", "Курс север")
            if recorded:
                Facts(m).record("Курс", "значение", "север", "doc", 1, 1)
            m.close()
            before = db.read_bytes()
            server = make_server(db, "A")
            args = {"subject": "Курс", "key": "значение"}
            result = await server.call_tool("inspect_fact", args)
            self.assertEqual(before, db.read_bytes())
            return result[1]["status"]

    async def test_empty(self):
        self.assertEqual(await self.lookup(False), "unknown")

    async def test_supported(self):
        self.assertEqual(await self.lookup(True), "supported")
