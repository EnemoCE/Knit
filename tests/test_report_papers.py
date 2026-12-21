# SPDX-License-Identifier: AGPL-3.0-only
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import httpx

from knit.report.papers import CardPapers, EuropePMC


class Sources(unittest.IsolatedAsyncioTestCase):
    async def test_real_format_without_network(self):
        backend = EuropePMC()
        row = dict(id="42", source="MED", title="Rat", abstractText="<i>Paper</i>",
                   pmcid="PMC42", isOpenAccess="Y")
        backend._get = AsyncMock(side_effect=[
            httpx.Response(200, json={"resultList": {"result": [row]}}),
            httpx.Response(200, text="<article><body><p>Full <i>text</i></p></body></article>")])
        hit, = await backend.search_papers("D2 rat")
        self.assertEqual(hit["abstract"], "Paper")
        self.assertEqual((await backend.open_paper(hit["id"]))["body"], "Full text")
        with self.assertRaises(ValueError):
            await backend.search_papers("s1.2 d5")
        self.assertEqual(backend._get.await_count, 2)

    async def test_card(self):
        path = Path(__file__).resolve().parents[1] / "eval/dialogs/cards/reward-flip-01.json"
        backend = CardPapers(json.loads(path.read_text(encoding="utf-8"))["sources"])
        hit, = await backend.search_papers("Имамура", limit=1)
        self.assertEqual(hit["id"], "A3")
        self.assertIn("33 %", (await backend.open_paper("A3"))["abstract"])


class ToolLoop(unittest.IsolatedAsyncioTestCase):
    async def test_history_and_trace(self):
        from contextlib import closing
        from hashlib import sha256
        from unittest.mock import patch
        from langchain_core.messages import AIMessageChunk
        from knit.report.chat import answer, request, PROMPT
        from knit.report.store import Store

        class Model:
            model_name = "fake"
            temperature = 1
            extra_body = {"max_tokens": 131072}
            steps = 0

            async def astream(self, messages, **params):
                self.steps += 1
                names = ["search_papers", "open_paper", "open_paper"]
                if self.steps <= 3:
                    args = {"query": "Вальдес"} if self.steps == 1 else {"id": "A1"}
                    yield AIMessageChunk(content="", tool_call_chunks=[
                        {"index": 0, "name": names[self.steps-1], "id": str(self.steps),
                         "args": json.dumps(args)}], response_metadata={"finish_reason": "tool_calls"})
                else:
                    yield AIMessageChunk(content="Результат (d1)", response_metadata={
                        "finish_reason": "stop", "raw_usage": {"cost": 0.1, "balance": "not logged"}})

        with closing(Store(":memory:")) as s, patch.dict("os.environ", {"KNIT_API_KEY": "dummy_secret"}):
            ref = s.ask(s.new_session(), "Что известно?")
            source = CardPapers({"A1": {"cite": "Вальдес, 2021", "says": "Результат 41 %"}})
            show = AsyncMock()
            result = await answer(s, 1, ref, Model(), AsyncMock(), papers=source, show=show)
            self.assertEqual(result, ("s1.2", None))
            self.assertEqual(show.await_count, 3)
            self.assertEqual(s.db.execute("SELECT COUNT(*) FROM chat_documents").fetchone()[0], 1)
            self.assertIn("41 %", s.source("d1")[0])
            self.assertNotIn("41 %", str(request(s, 1)))
            self.assertEqual(len(s.history(1)), 2)
            spans = s.db.execute("SELECT trace_id,span_id,kind,prompt_sha,outcome FROM model_calls").fetchall()
            self.assertEqual(len(spans), 4)
            self.assertEqual(len({s[0] for s in spans}), 1)
            self.assertEqual(spans[0][3], sha256(PROMPT.encode()).hexdigest())
            tools = s.db.execute("SELECT trace_id,parent_id,state_written FROM tool_calls").fetchall()
            self.assertEqual([x[:2] for x in tools], [x[:2] for x in spans[:-1]])
            self.assertIn("d1", tools[1][2])
            self.assertEqual(tools[2][2], "{}")
            dump = "\n".join(s.db.iterdump())
            for secret in ("dummy_secret", "Authorization", "not logged"):
                self.assertNotIn(secret, dump)

    async def test_limit_and_tool_error(self):
        from contextlib import closing
        from langchain_core.messages import AIMessageChunk
        from knit.report.chat import answer
        from knit.report.store import Store

        class Model:
            model_name = "fake"

            async def astream(self, messages, **params):
                if params.get("tool_choice") != "none":
                    yield AIMessageChunk(content="", tool_call_chunks=[
                        {"index": i, "id": str(i), "name": "open_paper", "args": '{"id":"missing"}'}
                        for i in range(3)])
                else:
                    yield AIMessageChunk(content="Обрыв", response_metadata={"finish_reason": "length"})

        with closing(Store(":memory:")) as s:
            ref = s.ask(s.new_session(), "Тест")
            result = await answer(s, 1, ref, Model(), AsyncMock(), papers=CardPapers({}), max_tools=1)
            self.assertEqual(result, (None, "length"))
            self.assertEqual(s.db.execute("SELECT outcome FROM tool_calls").fetchall(), [("tool_error",)])
            self.assertEqual(s.db.execute("SELECT outcome FROM model_calls WHERE error='length'").fetchone()[0],
                             "budget")
            self.assertEqual(len(s.history(1)), 1)
