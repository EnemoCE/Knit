# SPDX-License-Identifier: AGPL-3.0-only
import asyncio
from contextlib import ExitStack, closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessageChunk

from knit.report import model_options, rebuild, report_queue
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions


def write(body, key="new"):
    return dict(name="write_section", id="tool", args=dict(id=key, title="Обзор", body=body))


class Model:
    model_name, temperature, extra_body = "test", 1, {}

    def __init__(self, *steps):
        self.steps = iter(steps)
        self.requests = []
        self.waiting = asyncio.Event()
        self.resume = asyncio.Event()

    async def astream(self, messages, tools):
        self.requests.append(messages.copy())
        step = next(self.steps)
        if step is None:
            self.waiting.set()
            await self.resume.wait()
            step = next(self.steps)
        call = isinstance(step, dict)
        yield AIMessageChunk(content="" if call else step, tool_calls=[step] if call else [],
                             response_metadata=dict(raw_usage=dict(cost=.25),
                                                    finish_reason="tool_calls" if call else "stop"))


class Rebuild(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.store.new_session()
        self.versions = Versions(self.store)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.client = stack.enter_context(patch.object(rebuild, "model_client"))
        self.schedule = stack.enter_context(patch.object(report_queue, "schedule"))
        stack.enter_context(patch.dict(rebuild._jobs, clear=True))

    def pair(self, name):
        return [self.store.ask(1, "Вопрос " + name), self.store.local_reply(1, "Ответ " + name)]

    async def finish(self, store=None):
        store = store or self.store
        async def idle():
            while rebuild.status(store)["active"]:
                await asyncio.sleep(.001)
            return rebuild.status(store)
        return await asyncio.wait_for(idle(), 3)

    async def test_two_batches_publish_once_and_leave_new_answers_pending(self):
        refs = self.pair("0")
        first = self.versions.save(Report("Старое", (Section("Было", "Тело"),)), "v1", "", refs)
        for i in range(1, 6):
            refs += self.pair(str(i))
        self.store.ask(1, "/тетрадь мой локальный вопрос")
        self.store.local_reply(1, "Только локально")
        model_options.storage(self.store)
        with self.store.db:
            self.store.db.execute("INSERT INTO model_preferences VALUES(?,?)",
                                  (self.store.book, json.dumps(dict(editor="custom", wishes="Без формул"))))
        self.assertIsNone(rebuild.status(self.store)["estimate"])
        model = self.client.return_value = Model(write("Сначала"), "Создано", None,
                                                 write("Затем"), "Добавлено")
        rebuild.start(self.store, "regenerate")
        with self.assertRaises(RuntimeError):
            rebuild.start(self.store, "regenerate")
        await asyncio.wait_for(model.waiting.wait(), 2)
        self.client.assert_called_once_with("custom")
        self.assertEqual(self.versions.history(), [first])
        later = self.pair("Ещё")
        state = rebuild.status(self.store)
        self.assertEqual((state["active"], state["done"], state["total"]), (True, 5, 6))
        model.resume.set()
        state = await self.finish()
        self.assertEqual((state["done"], state["error"], state["estimate"]), (6, "", 1.0))
        first_again, latest = self.versions.history()
        self.assertEqual(first_again, first)
        self.assertEqual((latest.triggers, latest.cost_rub), (tuple(refs), 1.0))
        self.assertTrue(latest.operation.startswith("regenerate:"))
        self.assertIn("сгенерирован заново", latest.change)
        self.assertEqual([s.id for s in latest.report.sections], ["sec-2", "sec-3"])
        self.assertIn("Без формул", model.requests[0][1]["content"])
        self.assertNotIn("Старое", model.requests[0][1]["content"])
        self.assertNotIn("Вопрос 5", model.requests[0][1]["content"])
        self.assertIn("Вопрос 5", model.requests[2][1]["content"])
        self.assertIn("Сначала", model.requests[2][1]["content"])
        self.assertEqual([pair for _, pair, _ in report_queue.pending(self.store)], [tuple(later)])
        self.schedule.assert_called_once()

    async def test_restructure_keeps_links_without_reading_chat(self):
        refs = self.pair("приватный")
        body = '<src ref="s1.2">Результат</src>'
        first = self.versions.save(Report("Название", (Section("Было", body),)), "v1", "", refs)
        later = self.pair("необработанный")
        model = self.client.return_value = Model(dict(name="open_source", id="t", args={"ref":"s1.2"}),
                                                 write("Главное. " + body, "sec-1"), "Изменено")
        rebuild.start(self.store, "restructure")
        self.assertFalse((await self.finish())["error"])
        self.assertNotIn("приватный", str(model.requests))
        self.assertNotIn("необработанный", str(model.requests))
        self.assertIn("Перестройка", model.requests[0][1]["content"])
        latest = self.versions.get()
        self.assertTrue(latest.operation.startswith("restructure:"))
        self.assertEqual((latest.number, latest.fragments), (2, first.fragments))
        self.assertEqual([pair for _, pair, _ in report_queue.pending(self.store)], [tuple(later)])
        self.client.return_value = Model(write("Удалён источник", "sec-1"), "Изменено")
        rebuild.start(self.store, "restructure")
        self.assertIn("ссылки", (await self.finish())["error"])
        self.assertEqual(self.versions.get(), latest)

    async def test_failure_and_cancellation_never_cover_pending_answers(self):
        for i in range(6):
            self.pair(str(i))
        model = self.client.return_value = Model(write("А"), "Готово", None)
        rebuild.start(self.store, "regenerate")
        await asyncio.wait_for(model.waiting.wait(), 2)
        rebuild.stop(self.store)
        self.assertIn("Остановлено", (await self.finish())["error"])
        self.assertEqual(self.store.db.execute("SELECT outcome FROM editor_runs ORDER BY rowid").fetchall(),
                         [("draft",), ("failed_draft",)])
        self.client.return_value = Model(write("Б"), "Создано", "")
        rebuild.start(self.store, "regenerate")
        self.assertTrue((await self.finish())["error"])
        pending = list(report_queue.pending(self.store))
        self.assertEqual(len(pending), 6)
        self.assertFalse(report_queue.failures(self.store, pending))
        self.assertIsNone(self.versions.get())
        self.assertEqual(self.schedule.call_count, 2)

    async def test_busy_stop_before_first_step_and_version_conflict(self):
        with self.assertRaises(ValueError):
            rebuild.start(self.store, "regenerate")
        refs = self.pair("1")
        with self.assertRaises(ValueError):
            rebuild.start(self.store, "restructure")
        async with report_queue._locks.setdefault(self.store.book, asyncio.Lock()):
            with self.assertRaises(RuntimeError):
                rebuild.start(self.store, "regenerate")
        rebuild.start(self.store, "regenerate")
        rebuild.stop(self.store)
        self.assertIn("Остановлено", (await self.finish())["error"])
        self.client.assert_not_called()
        model = self.client.return_value = Model(None, write("А"), "Создано")
        rebuild.start(self.store, "regenerate")
        await asyncio.wait_for(model.waiting.wait(), 2)
        external = self.versions.save(Report("Вручную", ()), "other", "", refs)
        model.resume.set()
        self.assertTrue((await self.finish())["error"])
        self.assertEqual(self.versions.history(), [external])

    async def test_background_connection_outlives_request(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "test.sqlite"
            self.client.return_value = Model(write("Новая версия"), "Создано")
            with closing(Store(path, "book")) as request:
                request.new_session()
                request.ask(1, "Вопрос")
                request.local_reply(1, "Ответ")
                rebuild.start(request, "regenerate")
            with closing(Store(path, "book")) as reader:
                self.assertFalse((await self.finish(reader))["error"])
                self.assertEqual(Versions(reader).get().number, 1)
