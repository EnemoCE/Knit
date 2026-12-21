# SPDX-License-Identifier: AGPL-3.0-only
"""Offline synthetic notebooks only. The output must start with zero charged calls."""
from contextlib import closing, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from knit.report.accounts import Accounts
from knit.report.accounts.__main__ import main
from knit.report.accounts.seed import seed
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions
from knit.report import spend, wishes


class Seed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        env = patch.dict(os.environ, KNIT_DB=str(root/"local.sqlite"),KNIT_BOOK="local",KNIT_AUTH="1",
                         KNIT_ADMIN_EMAIL="admin@example.test", KNIT_SMTP_HOST="",
                         CHAINLIT_AUTH_SECRET=secrets.token_urlsafe(40))
        env.start()
        self.addCleanup(env.stop)
        self.index = Accounts()
        self.email = "visitor@example.test"
        self.ticket = self.index.request(self.email,"invite")
        with self.index.db() as db:
            row = db.execute("SELECT * FROM accounts WHERE email=?",(self.email,)).fetchone()
            self.target,self.book = self.index.path(row),row["book"]
        self.source = root/"prepared.sqlite"
        with closing(Store(self.source,"demo")) as store:
            n = store.new_session("old-id")
            store.rename("old-id","Синтетический чат")
            q = store.ask(n,"Вопрос", [("Документ","Число 12")])
            a = store.local_reply(n, "Ответ")
            store.memory.put("Скрытый источник", "Посторонние данные")
            wishes.save(store,"Персональное пожелание")
            with store.db:
                store.db.execute("INSERT INTO model_calls(book,caller,cost_rub,request) VALUES('demo','chat',19,'Запрос модели')")
                store.db.execute("INSERT INTO tool_calls(book,output) VALUES('demo','Данные инструмента')")
            versions=Versions(store)
            body = '<src ref="d1" q="Число 12">Двенадцать.</src>'
            first = versions.save(Report("Обзор",(Section("Глава",body),)), "one","Итоги",[q,a],cost_rub=11)
            versions.save(first.report,"two","Уточнено",[q,a])

    def test_seed_invited_account_with_history_and_no_charges(self):
        before = self.source.read_bytes()
        output = StringIO()
        with patch("sys.argv",["accounts","--seed",self.email.upper(),"--from",str(self.source)]), redirect_stdout(output):
            main()
        self.assertIn("версий — 2",output.getvalue())
        self.assertEqual(self.source.read_bytes(),before)
        self.assertEqual(spend.summarize([self.target])["total_rub"],0)
        with closing(Store(self.target,self.book)) as s:
            self.assertEqual(s.sessions(),[1])
            self.assertEqual(s.threads()[0][2],"Синтетический чат")
            self.assertNotEqual(s.threads()[0][0],"old-id")
            self.assertEqual(len(Versions(s).history()),2)
            v = Versions(s).get(1)
            self.assertEqual(v.cost_rub,11)
            self.assertEqual(Versions(s).open_source(v.fragments[0])[0],"Число 12")
            self.assertIn("Двенадцать.",v.report.render(s.source))
            data = "\n".join(s.db.iterdump())
            for fragment in ["Посторонние данные","Персональное пожелание","Запрос модели","Данные инструмента"]:
                self.assertNotIn(fragment,data)
        with self.index.db() as db:
            self.assertEqual(db.execute("SELECT confirmed FROM accounts WHERE email=?",(self.email,)).fetchone()[0],0)
        with self.assertRaisesRegex(ValueError,"пустой"):
            seed(self.index,self.email,self.source)
        with self.assertRaisesRegex(ValueError,"совпадает"):
            seed(self.index,self.email,self.target)

    def test_refuse_unknown_blocked_and_mixed_book(self):
        with self.assertRaises(ValueError):
            seed(self.index,"other@example.test",self.source)
        with closing(Store(self.source,"another")) as store:
            store.new_session()
            store.ask(1,"Посторонняя переписка")
        with self.assertRaisesRegex(ValueError,"одна непустая"):
            seed(self.index,self.email,self.source)
        with self.index.db() as db:
            db.execute("UPDATE accounts SET blocked=1 WHERE email=?",(self.email,))
        with self.assertRaisesRegex(ValueError,"статус"):
            seed(self.index,self.email,self.source)
        self.assertFalse(self.target.exists())

    def test_rollback_if_fragment_does_not_match(self):
        with closing(sqlite3.connect(self.source)) as db,db:
            db.execute("UPDATE sources SET body='Изменено'")
        with self.assertRaises(ValueError):
            seed(self.index,self.email,self.source)
        with closing(Store(self.target,self.book)) as store:
            self.assertFalse(store.sessions())
            self.assertFalse(store.memory.current())
            self.assertIsNone(Versions(store).get())

    def test_preserve_nonempty_target(self):
        with closing(Store(self.target,self.book)) as store:
            store.new_session()
            store.ask(1,"Собственный вопрос")
        before = self.target.read_bytes()
        with self.assertRaises(ValueError):
            seed(self.index,self.email,self.source)
        self.assertEqual(before,self.target.read_bytes())

    def test_multiple_published_reports_keep_separate_histories(self):
        with closing(Store(self.source,"demo")) as s:
            if not hasattr(s,"report_id"):
                self.skipTest("Поддержка нескольких отчётов появится в П21")
            from knit.report import reports
            n = s.new_session("second")
            refs = [s.ask(n,"Вторая тема"),s.local_reply(n,"Другой ответ")]
            key = reports.for_thread(s,"second")
            Versions(s,key).save(Report("Другой отчёт",(Section("Глава","Итог"),)),"one","Запись",refs)
        result = seed(self.index,self.email,self.source)
        self.assertEqual(result,dict(chats=2,reports=2,versions=3))
        with closing(Store(self.target,self.book)) as s:
            keys = {item["id"] for item in reports.list_reports(s)}
            self.assertNotIn(key,keys)
            self.assertEqual(keys,{reports.for_session(s,n) for n in (1,2)})
            self.assertEqual(Versions(s,reports.for_session(s,2)).get().report.title,"Другой отчёт")
