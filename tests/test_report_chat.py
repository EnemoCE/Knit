# SPDX-License-Identifier: AGPL-3.0-only
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from knit.report.store import Store
from knit.memory import Memory


class JournalTest(unittest.TestCase):
    def test_memory_connection_contract(self):
        with closing(Memory(":memory:", "test")) as memory:
            self.assertIsInstance(getattr(memory, "db", None), sqlite3.Connection,
                                  "Журнал чата ожидает открытое соединение SQLite в Memory.db")
            self.assertEqual(memory.db.execute("SELECT 1").fetchone()[0], 1)

    def test_reopen_and_isolate(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "nested/chat.sqlite"
            with closing(Store(path, "a")) as s:
                self.assertEqual(s.new_session(), 1)
                ref = s.ask(1, "вопрос", [("a.md", "первый")])
                self.assertEqual(ref, "s1.1")
                self.assertEqual(s.finish(1, ref, "m", [], "ответ", {}, 5), "s1.2")
            with closing(Store(path, "b")) as s:
                self.assertEqual(s.sessions(), [])
                self.assertEqual(s.history(1), [])
                for ref in ("d1", "s1.1"):
                    with self.assertRaises(ValueError):
                        s.source(ref)
                self.assertEqual(s.new_session(), 1)
                self.assertEqual(s.ask(1, "другое", [("a.md", "чужой")]), "s1.1")
            with closing(Store(path, "a")) as s:
                self.assertEqual(s.new_session(), 2)
                self.assertEqual(s.sessions(), [2, 1])
                self.assertEqual(s.ask(2, "новое", [("a.md", "второй")]), "s2.1")
                self.assertEqual(s.ask(1, "продолжение"), "s1.3")
                exchange = [("s1.1", "user", "вопрос"), ("s1.2", "assistant", "ответ")]
                self.assertEqual(s.history(1), exchange + [("s1.3", "user", "продолжение")])
                self.assertEqual(s.source("s1.2"), ("ответ", exchange))
                self.assertEqual(s.source("d1"), ("первый", exchange))
                self.assertEqual(s.source("d2"), ("второй", s.history(2)))
                self.assertEqual(s.memory.history("a.md"), [(1, "первый"), (2, "второй")])


class ChatTest(unittest.IsolatedAsyncioTestCase):
    async def test_stream_and_usage(self):
        import httpx
        from knit.report.chat import answer, TunnelChat, PROMPT

        usage = {"prompt_tokens": 13, "completion_tokens": 6, "total_tokens": 19,
                 "completion_tokens_details": {"reasoning_tokens": 4}, "cost": 0.02}

        def stream(request):
            payload = json.loads(request.content)
            self.assertTrue(payload["stream_options"]["include_usage"])
            chunks = [{"choices": [{"index": 0, "delta": {"content": t}}]} for t in ("да", "!")]
            chunks.append({"choices": [], "usage": usage})
            data = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)
            return httpx.Response(200, text=data + "data: [DONE]\n\n",
                                  headers={"content-type": "text/event-stream"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(stream)) as http:
            model = TunnelChat(model="test", api_key="test", stream_usage=True,
                               http_async_client=http, max_retries=0)
            parts = []

            async def emit(text):
                parts.append(text)

            with closing(Store(":memory:")) as s:
                s.ask(s.new_session(), "чужая сессия")
                s.ask(s.new_session(), "раз", [("a.txt", "материал")])
                s.finish(2, "s2.1", "m", [], "ок", {}, 1)
                ref = s.ask(2, "два")
                result = await answer(s, 2, ref, model, emit)
                self.assertEqual(result, ("s2.4", None))
                self.assertEqual(parts, ["да", "!"])
                row = s.db.execute("SELECT request,response,input_tokens,output_tokens,"
                                   "reasoning_tokens,cost_rub,elapsed_ms FROM model_calls "
                                   "WHERE reply_ref='s2.4'").fetchone()
                self.assertEqual([m["content"] for m in json.loads(row[0])],
                                 [PROMPT, "раз\n\n[d1 — a.txt]\nматериал", "ок", "два"])
                self.assertEqual(row[1:6], ("да!", 13, 6, 4, 0.02))
                self.assertGreaterEqual(row[6], 0)

    async def test_error_does_not_save_partial_answer_or_exception_text(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from knit.report.chat import answer

        class Broken:
            model_name = "test"

            async def astream(self, messages):
                yield SimpleNamespace(text="часть", response_metadata={})
                raise TimeoutError("sensitive detail")

        with closing(Store(":memory:")) as s:
            ref = s.ask(s.new_session(), "вопрос")
            result = await answer(s, 1, ref, Broken(), AsyncMock())
            self.assertEqual(result, (None, "TimeoutError"))
            self.assertEqual(s.history(1), [(ref, "user", "вопрос")])
            self.assertEqual(s.db.execute("SELECT response,error FROM model_calls").fetchone(),
                             ("часть", "TimeoutError"))


class LocalTest(unittest.TestCase):
    def test_external_opt_in(self):
        from unittest.mock import patch
        from knit.report.chat import model_client
        from knit.report.llm import settings, LLMError, RemoteDisabled

        env = dict(KNIT_API_KEY="test", KNIT_BASE="https://example.org/v1", KNIT_MODEL="test")
        with patch("knit.report.llm.load_env"), patch.dict("os.environ", env, clear=True) as config:
            with self.assertRaisesRegex(RemoteDisabled, "KNIT_ALLOW_REMOTE"):
                model_client()
            config["KNIT_ALLOW_REMOTE"] = "0"
            with self.assertRaises(RemoteDisabled):
                settings()
            config["KNIT_ALLOW_REMOTE"] = "1"
            self.assertEqual(settings(), ("https://example.org/v1", "test"))
            config["KNIT_BASE"] = "http://example.org/v1"
            with self.assertRaises(LLMError):
                settings()
            config["KNIT_BASE"] = "http://127.0.0.1:8080/v1"
            config.pop("KNIT_ALLOW_REMOTE")
            self.assertEqual(settings()[0], config["KNIT_BASE"])

    def test_local_search_does_not_leak_into_next_model_request(self):
        from knit.report.chat import local_question, notebook_answer, request

        with closing(Store(":memory:")) as s:
            n = s.new_session()
            cmd = "/тетрадь кодовое слово"
            s.ask(n, cmd, [("secret.md", "Начало\nКодовое слово — абрикос.")])
            text = notebook_answer(s, local_question(cmd))
            self.assertIn("found", text)
            self.assertIn("secret.md@1", text)
            self.assertIn("строка 2", text)
            self.assertIn("абрикос", text)
            self.assertEqual(s.local_reply(n, text), "s1.2")
            self.assertIn("insufficient_evidence", notebook_answer(s, "Пингвины"))
            self.assertEqual(s.db.execute("SELECT count(*) FROM model_calls").fetchone()[0], 0)
            s.ask(n, "Привет")
            self.assertEqual(request(s, n)[1:], [{"role": "user", "content": "Привет"}])
