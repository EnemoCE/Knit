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
        card = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(await CardPapers(card, 1).search_papers("Вальдес"), [])
        with self.assertRaises(KeyError):
            await CardPapers(card, 8).open_paper("A3")
        backend = CardPapers(card, 9)
        self.assertEqual(await backend.search_papers("несовпадение"), [])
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
                    args = {"query": "Вальдес dummy_secret"} if self.steps == 1 else {"id": "A1"}
                    yield AIMessageChunk(content="Ищу. " if self.steps == 1 else "", tool_call_chunks=[
                        {"index": 0, "name": names[self.steps-1], "id": str(self.steps),
                         "args": json.dumps(args)}], response_metadata={"finish_reason": "tool_calls"})
                else:
                    yield AIMessageChunk(content="Результат (d1)", response_metadata={
                        "finish_reason": "stop", "raw_usage": {"cost": 0.1, "balance": "not logged"}})

        with closing(Store(":memory:")) as s, patch.dict("os.environ", {"KNIT_API_KEY": "dummy_secret"}):
            ref = s.ask(s.new_session(), "Что известно?")
            source = CardPapers({"sources": {"A1": {"cite": "Вальдес, 2021", "says": "Результат 41 %"}},
                                 "schedule": [{"exchange": 1, "events": [{"source": "A1"}]}]}, 1)
            show = AsyncMock()
            result = await answer(s, 1, ref, Model(), AsyncMock(), papers=source, show=show)
            self.assertEqual(result, ("s1.2", None))
            self.assertEqual(show.await_count, 3)
            self.assertEqual(s.db.execute("SELECT COUNT(*) FROM chat_documents").fetchone()[0], 1)
            self.assertIn("41 %", s.source("d1")[0])
            self.assertNotIn("41 %", str(request(s, 1)))
            self.assertEqual(len(s.history(1)), 2)
            self.assertEqual(s.history(1)[1][2], "Ищу. Результат (d1)")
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
            result = await answer(s, 1, ref, Model(), AsyncMock(), papers=CardPapers({"sources": {}, "schedule": []}, 1), max_tools=1)
            self.assertEqual(result, (None, "length"))
            self.assertEqual(s.db.execute("SELECT outcome FROM tool_calls").fetchall(), [("tool_error",)])
            self.assertEqual(s.db.execute("SELECT outcome FROM model_calls WHERE error='length'").fetchone()[0],
                             "length")
            self.assertEqual(len(s.history(1)), 1)


class Review(unittest.IsolatedAsyncioTestCase):
    async def test_table_and_search_terms(self):
        from knit.report.papers import article_text
        xml = b"<article><body><table><tr><td><p>12.3</p></td><td>45.6</td></tr></table></body></article>"
        self.assertEqual(article_text(xml), "12.3 | 45.6")
        source = EuropePMC()
        source._get = AsyncMock(return_value=httpx.Response(200, json={"resultList": {}}))
        for query in ("default mode network", "risk-taking", "task-switching vitamin d3", "d2 receptor"):
            self.assertEqual(await source.search_papers(query), [])
        for query in ("s1.5", "sk-" + "0"*22, "a@example.test"):
            with self.assertRaises(ValueError):
                await source.search_papers(query)
        self.assertEqual(source._get.await_count, 4)

    async def test_remote_and_throttling(self):
        from unittest.mock import patch
        source = EuropePMC()
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(ValueError, "отключён"):
                await source._get("/search")
        request = httpx.Request("GET", "https://example.test")
        with patch.dict("os.environ", {"KNIT_ALLOW_REMOTE": "1"}), patch(
                "httpx.AsyncClient.get", new=AsyncMock(side_effect=[
                    httpx.Response(429, request=request), httpx.Response(200, request=request, content=b"?")
                ])) as get, patch("asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(json.JSONDecodeError):
                await source.search_papers("vitamin d3")
            self.assertEqual(get.await_count, 2)

    async def test_partial_retry_and_local_ref(self):
        from contextlib import closing
        from knit.report.papers import execute
        from knit.report.store import Store
        from knit.report.journal import metadata
        source = EuropePMC()
        source.hits["MED:1"] = dict(id="MED:1", pmcid="PMC1", title="A", url="u",
                                    abstract="Short", full=True)
        request = httpx.Request("GET", "https://example.test")
        source._get = AsyncMock(side_effect=[httpx.HTTPStatusError(
            "error", request=request, response=httpx.Response(503, request=request)),
            httpx.Response(200, content=b"<article><body><p>Longer</p></body></article>")])
        with closing(Store(":memory:")) as s:
            ref = s.ask(s.new_session(), "q")
            parent = metadata("t", [], temperature=1, max_tokens=50, started_ms=1)
            for key in ("MED:1", "d1", "MED:1"):
                result = await execute(s, source, ref, dict(name="open_paper", id=key, args={"id": key}),
                                       None, parent, "m")
                self.assertEqual(json.loads(result["content"])["ref"], "d1")
                source.hits.clear()
            self.assertEqual(source._get.await_count, 2)
            self.assertEqual(s.db.execute("SELECT outcome,error FROM tool_calls ORDER BY rowid LIMIT 1").fetchone(),
                             ("partial", "HTTP_503"))
            self.assertIn("Longer", s.source("d1")[0])
            self.assertEqual(len(s.memory.history("paper-MED:1")), 2)

    async def test_resume_mid_batch(self):
        from contextlib import closing
        from unittest.mock import patch
        from langchain_core.messages import AIMessageChunk
        from knit.report.chat import answer
        from knit.report.store import Store

        class Model:
            model_name = "fake"
            calls = 0

            async def astream(self, messages, **params):
                self.calls += 1
                if self.calls == 1:
                    yield AIMessageChunk(content="Ищу. ", tool_call_chunks=[
                        {"index": 0, "name": "search_papers", "id": "p", "args": '{"query":"test"}'}])
                else:
                    yield AIMessageChunk(content="Готово", response_metadata={"finish_reason": "stop"})

        model = Model()
        source = CardPapers({"sources": {}, "schedule": []}, 1)
        with closing(Store(":memory:")) as s:
            ref = s.ask(s.new_session(), "q")
            async def run():
                return await answer(s, 1, ref, model, AsyncMock(), papers=source,
                                    guard=lambda *args: None, trace_id="resume")
            with patch("knit.report.chat.execute", new=AsyncMock(side_effect=RuntimeError)):
                with self.assertRaises(RuntimeError):
                    await run()
            await run()
            self.assertEqual(model.calls, 2)
            self.assertEqual(s.history(1)[-1][-1], "Ищу. Готово")
            self.assertEqual(s.db.execute("SELECT count(*) FROM tool_calls").fetchone()[0], 1)
