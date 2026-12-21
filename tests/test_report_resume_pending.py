# SPDX-License-Identifier: AGPL-3.0-only
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from chainlit.context import context_var
from knit.report import journal, sidebar
from knit.report.store import Store


class ResumePending(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict("os.environ", KNIT_AUTH="0", KNIT_BOOK="demo",
                                     KNIT_DB=str(Path(root) / "db.sqlite")))
        self.enterContext(patch("knit.report.spend.refresh"))
        self.current = self.enterContext(patch.object(sidebar, "_current", return_value="Ищу · 1 с"))
        self.wait = self.enterContext(patch.object(sidebar.asyncio, "sleep", new_callable=AsyncMock))
        self.history = sidebar.History()
        self.store = s = Store()
        self.addCleanup(s.close)
        s.new_session("chat")
        self.ref = s.ask(1, "Вопрос")
        for i in range(2):
            s.finish(1, self.ref, "m", [], "call", {}, 5, finish_reason="tool_calls",
                     meta=journal.metadata("same", [], temperature=1, max_tokens=50, started_ms=10+i))
            with s.db:
                journal.insert(s.db, "tool_calls", book=s.book, trace_id="same", span_id=f"step{i}",
                               name="search", input='{"query":"test"}', output="[]")
        self.emitter = SimpleNamespace(resume_thread=AsyncMock(), update_step=AsyncMock())
        self.session = SimpleNamespace(socket_id="socket", thread_id="chat", current_task=None)
        token = context_var.set(SimpleNamespace(session=self.session, emitter=self.emitter))
        self.addCleanup(context_var.reset, token)

    def finish(self):
        self.store.finish(1, self.ref, "m", [], "Финальный ответ", {}, 10,
                          meta=journal.metadata("same", [], temperature=1, max_tokens=50, started_ms=18))

    async def test_pending_tools_once_and_final_snapshot(self):
        thread = await self.history.get_thread("chat")
        steps = thread["steps"]
        self.assertEqual([x["type"] for x in steps],
                         ["user_message", "tool", "tool", "tool", "assistant_message"])
        self.assertEqual(steps[-1]["output"], "Ищу · 1 с")
        self.assertEqual(len(self.store.history(1)), 1)
        self.current.return_value = "Читаю · 3 с"
        async def advance(seconds):
            if seconds == 2:
                self.finish()
        self.wait.side_effect = advance
        final = await sidebar.refresh_pending(thread)
        self.emitter.update_step.assert_awaited_once_with(dict(steps[-1], output="Читаю · 3 с"))
        self.emitter.resume_thread.assert_awaited_once_with(final)
        self.assertEqual(final["steps"][:-1], steps[:-1])
        self.assertEqual(final["steps"][-1]["output"], "Финальный ответ")
        self.assertNotIn("pending_ref", final["metadata"])
        self.assertIsNone(await sidebar.refresh_pending(final))
        self.assertEqual(self.emitter.resume_thread.await_count, 1)

    async def test_stopped_question_is_not_running(self):
        thread = await self.history.get_thread("chat")
        self.current.return_value = None
        self.assertIsNone(await sidebar.refresh_pending(thread))
        restored = self.emitter.resume_thread.await_args.args[0]
        self.assertIn("не сохранён", restored["steps"][-1]["output"])
        self.assertEqual(len(self.store.history(1)), 1)

    async def test_wrong_owner_and_newer_question_are_untouched(self):
        thread = await self.history.get_thread("chat")
        self.finish()
        self.assertIsNone(await sidebar.refresh_pending(dict(thread, userIdentifier="another")))
        self.session.thread_id = "other"
        self.assertIsNone(await sidebar.refresh_pending(thread))
        self.session.thread_id = "chat"
        self.store.ask(1, "Новый вопрос")
        self.assertIsNone(await sidebar.refresh_pending(thread))
        self.emitter.resume_thread.assert_not_awaited()
        self.emitter.update_step.assert_not_awaited()
