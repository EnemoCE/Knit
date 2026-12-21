# SPDX-License-Identifier: AGPL-3.0-only
"""Size is a reader statistic, never a condition for publication."""
from contextlib import closing
from decimal import Decimal
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bench import resize, size_report
from knit.report import editor, report_size, web
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions
from tests.test_report_editor import Model, write


class ReportSize(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.db = self.root/"example.sqlite"
        self.store = Store(self.db, "seed")
        self.addCleanup(self.store.close)
        self.store.new_session()
        self.versions = Versions(self.store)
        self.refs = [self.store.ask(1, "Вопрос", [("work", "материал "*400)]),
                     self.store.local_reply(1, "Ответ")]

    def test_exact_visible_count(self):
        section = Section("Обзор", '<src ref="d1" q="цитата > не видна">**Факт**</src> [сайт](https://a.org)'
                          '\n\n### Подробности\n\n| а | б |\n|--|--|\n| 1 | 2 |')
        report = Report("Сон", (section, Section("Литература", "Б."), Section("Из разговора", "А.")))
        details = len("Подробностиаб12")
        measured = report_size.measure(report, 0)
        self.assertEqual(measured.details, details)
        self.assertEqual(measured.report, len("СонОбзорФакт сайт")+details)
        self.assertEqual(measured.share, "—")
        self.assertEqual(report_size.Size(100,50,5).label(), "Отчёт: 50 знаков · 50 % разговора")

    def test_replacement_is_counted_once_and_future_message_is_excluded(self):
        report = Report("Сон", (Section("Тема", "Факт"),))
        self.versions.save(report, "v1", "", self.refs)
        answer = self.store.finish(1,self.refs[0],"test",[],"Замена",{},1,replace_ref=self.refs[1])
        self.versions.save(report, "v2", "", [self.refs[0], answer])
        self.versions.save(report, "v3", "", [self.refs[0], answer])
        self.store.ask(1,"Ещё не обработано")
        self.assertEqual([report_size.saved(self.store.db,"seed",n).chat for n in (1,2,3)],[11,12,12])

    async def test_no_length_rejection_or_forced_retry(self):
        client = Model(write("Очень длинно "*600),dict(name="finish",id="f",args={"summary":"Записано"}))
        result = await editor.edit(self.store,client,self.refs,"op")
        self.assertEqual((result.number,len(client.requests)),(1,2))
        self.assertIn("около половины длины разговора",client.requests[0][0]["content"])
        self.assertTrue(client.requests[0][1]["content"].endswith(
            "Размер: разговор — 11 знаков, отчёт сейчас — 0 знаков (0 %)"))
        measured = report_size.saved(self.store.db,"seed",1)
        self.assertGreater(measured.report, measured.chat)
        self.assertEqual(web.status(self.store)["size"], measured.label())

    async def test_one_independent_repeat_and_no_duplicate_spend(self):
        await editor.edit(self.store,Model(write("Первый"),"Итог"),self.refs,"v1")
        client = Model(write("Второй"), "Создано")
        client.model_name = "mimo-v2.6-pro"
        out = self.root/"copy"
        with patch.dict(os.environ, KNIT_MODEL=client.model_name), patch("socket.socket.connect",side_effect=AssertionError):
            result = await resize.repeat(self.db,out,Decimal(100),client,None)
            with self.assertRaises(resize.StopRun):
                await resize.repeat(self.db,out,Decimal(100),client,None)
            with self.assertRaises(resize.StopRun):
                await resize.repeat(self.db,self.root/"cheap",Decimal(".01"),client,None)
        self.assertIn("Второй",result.read_text())
        self.assertEqual(self.versions.get().number,1)
        with closing(Store(out/"journal.sqlite","seed")) as copy:
            self.assertEqual(Versions(copy).get().number,2)
            self.assertEqual(resize.spent(copy.db),Decimal(".50"))
        text = size_report.render([self.db]*2, [out/"journal.sqlite"]*2)
        self.assertIn("После обновления",text)
        self.assertNotIn("Второй",text)
        self.assertNotIn("Ответ",text)
        self.assertEqual(len(client.requests),2)
