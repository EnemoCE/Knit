# SPDX-License-Identifier: AGPL-3.0-only
import asyncio
from contextlib import ExitStack
import json
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessageChunk

from knit.report import model_options, rebuild, report_queue, wishes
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

    async def test_repeat_uses_original_base_even_on_second_retry(self):
        before = self.pair("один")
        first = self.versions.save(Report("Основа", (Section("Было", "Первая"),)), "v1", "", before)
        refs = self.pair("два")
        second = self.versions.save(Report("Попытка", (Section("Итог", "Вторая"),)), "v2", "", refs)
        later = self.pair("позже")
        model_options.storage(self.store)
        with self.store.db:
            self.store.db.execute("INSERT INTO model_preferences VALUES(?,?)",
                                  (self.store.book, json.dumps(dict(editor="custom"))))
        wishes.save(self.store,"Без формул",general=True)
        wishes.save(self.store,"Добавь формулы")
        for number in (3,4):
            model = self.client.return_value = Model(write("Новая", "sec-1"), "Обновлено")
            rebuild.start(self.store)
            with self.assertRaises(RuntimeError):
                rebuild.start(self.store)
            self.assertFalse((await self.finish())["error"])
            self.client.assert_called_with("custom")
            v = self.versions.get()
            self.assertEqual((v.number,v.triggers), (number,tuple(refs)))
            self.assertEqual(v.operation.split(":")[:3],["repeat","1",str(number-1)])
            request = model.requests[0][1]["content"]
            self.assertLess(request.index("Без формул"),request.index("Добавь формулы"))
            self.assertIn("Добавь формулы",self.store.db.execute(
                "SELECT state_read FROM model_calls ORDER BY rowid DESC LIMIT 1").fetchone()[0])
            for text in ("Основа","Первая","Вопрос два","Ответ два","Без формул"):
                self.assertIn(text,request)
            for text in ("Вторая","Вопрос один","Новая","позже"):
                self.assertNotIn(text,request)
        self.assertEqual(self.versions.history()[:2], [first,second])
        self.assertEqual([pair for _, pair, _ in report_queue.pending(self.store)], [tuple(later)])

    async def test_failed_first_and_cancel(self):
        refs = self.pair("вопрос")
        from knit.report.editor import edit
        with self.assertRaises(RuntimeError):
            await edit(self.store,Model({"id":"t","name":"read_section","args":{"id":"unknown"}}),
                       refs,"failed",steps=1)
        self.assertIsNone(self.versions.get())
        self.client.return_value = Model(write("Получилось"),"Создано")
        rebuild.start(self.store)
        self.assertFalse((await self.finish())["error"])
        first = self.versions.get()
        model = self.client.return_value = Model(None)
        rebuild.start(self.store)
        await asyncio.wait_for(model.waiting.wait(),2)
        self.assertNotIn("Получилось",model.requests[0][1]["content"])
        rebuild.stop(self.store)
        self.assertIn("остановлено",(await self.finish())["error"])
        self.assertEqual(self.versions.history(),[first])
        self.client.return_value = Model(write("Ещё раз"),"Готово")
        rebuild.start(self.store)
        self.assertFalse((await self.finish())["error"])
        self.assertEqual(self.versions.get().number,2)
