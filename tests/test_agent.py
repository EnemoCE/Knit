# SPDX-License-Identifier: Apache-2.0
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from knit.memory import Memory

try:
    import httpx
    import mcp
except ModuleNotFoundError:
    agent = None
else:
    from knit import agent


@unittest.skipIf(agent is None, "Install requirements-agent.txt")
class AgentTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.args = SimpleNamespace(question="Кто такие отки?", model="test",
                                    base="http://127.0.0.1:1234/v1", book="A")
        self.session = AsyncMock()
        self.session.call_tool.return_value = SimpleNamespace(
            isError=False, structuredContent={"citations": [{"quote": "Отки"}]})
        self.trace = []

    async def simulate(self, decisions):
        def handler(request):
            self.assertEqual(request.url.path, "/v1/chat/completions")
            content = json.dumps(decisions.pop(0))
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await agent.solve(self.session, client, self.args, self.trace)

    async def test_stdio(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.args.db = Path(tmp) / "test.sqlite"
            self.args.model = None
            memory = Memory(self.args.db, "A")
            memory.put("doc", "Отки")
            memory.close()
            status, hits = await agent.run(self.args, self.trace)
            self.assertEqual(status, "candidates")
            self.assertEqual(hits[0]["source"], "doc")
            self.assertEqual(hits[0]["quote"], "Отки")

    async def test_refine(self):
        result = await self.simulate([{"search": "ещё"}, {"ids": [1]}])
        self.assertEqual(result, ("found", [{"quote": "Отки"}]))
        self.assertEqual(self.session.call_tool.call_args.args[1]["question"], "ещё")

    async def test_budget(self):
        self.assertEqual(await self.simulate([{"search": "ещё"}]*2),
                         ("budget_exhausted", []))
        self.assertEqual(self.session.call_tool.await_count, 2)

    async def test_reject_citation(self):
        self.assertEqual(await self.simulate([{"ids": [2]}]), ("invalid_response", []))

    async def test_error(self):
        self.session.call_tool.return_value.isError = True
        self.assertEqual(await self.simulate([]), ("tool_error", []))

    def test_external(self):
        for url in ["https://example.org/v1", "http://localhost@external:80/v1"]:
            with self.assertRaises(ValueError):
                agent.endpoint(url)
