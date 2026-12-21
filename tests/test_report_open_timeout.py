# SPDX-License-Identifier: AGPL-3.0-only
from contextlib import closing
from contextvars import ContextVar
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from knit.report import sidebar
from knit.report.store import Store


class OpenChat(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "test.sqlite"
        self.enterContext(patch.dict("os.environ", KNIT_AUTH="0", KNIT_BOOK="local", KNIT_DB=str(path)))
        self.history = sidebar.History()

    async def test_timeout_returns_visible_error_and_never_persists_it(self):
        self.assertEqual(sidebar.OPEN_TIMEOUT, 20)
        with patch.object(sidebar, "OPEN_TIMEOUT", 0.02), patch.object(
                self.history, "_read_thread", side_effect=lambda _: time.sleep(.15)), self.assertLogs(
                    sidebar.log, level="ERROR") as log:
            result = await self.history.get_thread("saved")
        self.assertIn("TimeoutError", log.output[0])
        self.assertEqual(result["id"], "saved")
        self.assertTrue(result["metadata"]["open_error"])
        self.assertIn("время ожидания", result["steps"][0]["output"])
        self.assertIsNone(await self.history.get_thread("saved"))

    async def test_connect_and_resume_share_one_read(self):
        with closing(Store()) as s:
            s.ask(s.new_session("saved"), "Вопрос")
            s.local_reply(1, "Ответ")
        with patch.object(self.history, "_read_thread", wraps=self.history._read_thread) as read:
            first = await self.history.get_thread("saved")
            session = SimpleNamespace(thread_id="saved", has_first_interaction=False)
            token = sidebar.context_var.set(SimpleNamespace(session=session))
            try:
                self.assertEqual(await self.history.get_thread("saved"), first)
                self.assertEqual(read.call_count, 1)
                await self.history.get_thread("saved")
                self.assertEqual(read.call_count, 2)
            finally:
                sidebar.context_var.reset(token)

    async def test_failure_logs_class_without_payload_and_revocation_fails_closed(self):
        with patch.object(self.history, "_read_thread", side_effect=ValueError("private message")), self.assertLogs(
                sidebar.log, level="ERROR") as log:
            result = await self.history.get_thread("saved")
        self.assertIn("Не удалось открыть чат", result["steps"][0]["output"])
        self.assertIn("ValueError", log.output[0])
        self.assertNotIn("private message", str(log.output) + str(result))
        with patch.object(self.history, "_read_thread", side_effect=PermissionError), self.assertLogs(sidebar.log):
            self.assertIsNone(await self.history.get_thread("saved"))

    async def test_worker_inherits_context_and_reads_names_only(self):
        with closing(Store()) as s:
            s.ask(s.new_session("saved"), "Вопрос", [("memo.md", "Не загружать")])
            s.local_reply(1, "Ответ")
        actor = ContextVar("subject")
        actor.set("owner")
        main = threading.get_ident()
        def verify():
            self.assertNotEqual(threading.get_ident(), main)
            return actor.get()
        with patch.object(Store, "materials", side_effect=AssertionError), patch.object(
                sidebar, "identifier_for_request", side_effect=lambda: actor.get()):
            with patch.object(sidebar, "identifier_for_request", side_effect=verify):
                self.assertEqual(await self.history.get_thread_author("saved"), "owner")
            result = await self.history.get_thread("saved")
            self.assertEqual(result["userIdentifier"], "owner")
            self.assertEqual(result["steps"][0]["output"], "Вопрос\n\nmemo.md")
            self.assertEqual(result["steps"][1]["output"], "Ответ")
            self.assertIsNone(await self.history.get_thread("unknown"))
