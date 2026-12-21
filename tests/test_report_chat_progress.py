# SPDX-License-Identifier: AGPL-3.0-only
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from knit.report import chat_progress as progress
from knit.report.store import Store


class ProgressTest(unittest.IsolatedAsyncioTestCase):
    async def test_real_state_is_scoped_and_transient(self):
        store = Store(":memory:", "book")
        self.addCleanup(store.close)
        session = store.new_session("chat")
        store.ask(session, "вопрос")
        message = SimpleNamespace(send=AsyncMock(), update=AsyncMock(), remove=AsyncMock())
        async with progress.track("book", session, message) as state:
            await asyncio.sleep(0)
            message.send.assert_awaited_once()
            self.assertIsNone(progress.current("other", session))
            self.assertTrue(progress.duplicate(store, session, "вопрос ", []))
            self.assertFalse(progress.duplicate(store, session, "вопрос", ["file"]))
            self.assertFalse(progress.duplicate(store, session, "другой", []))
            state.tool("search", [])
            state.tool("open", {"error":"timeout"})
            state.tool("open", {"ref":"d1"})
            self.assertIn("поисков 1 · открыто материалов 1", progress.current("book", session))
            store.local_reply(session, "ответ")
            self.assertFalse(progress.duplicate(store, session, "вопрос", []))
        self.assertIsNone(progress.current("book", session))
        message.remove.assert_awaited_once()
        self.assertEqual(len(store.history(session)), 2)

    async def test_cancellation_removes_progress(self):
        message = SimpleNamespace(send=AsyncMock(), update=AsyncMock(), remove=AsyncMock())
        with self.assertRaises(asyncio.CancelledError):
            async with progress.track("book", 1, message):
                await asyncio.sleep(0)
                raise asyncio.CancelledError()
        self.assertIsNone(progress.current("book", 1))
        message.remove.assert_awaited_once()
