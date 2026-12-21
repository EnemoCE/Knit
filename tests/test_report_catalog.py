# SPDX-License-Identifier: AGPL-3.0-only
"""Separate histories with one common notebook, including the first schema migration."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from knit.report import reports, report_queue as queue, web, wishes
from knit.report.store import Store
from knit.report.versions import Report, Versions, Section
from tests.test_report_editor import Model, write


class Catalog(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"db.sqlite"
        self.store = Store(self.path,"a")
        self.addCleanup(self.store.close)

    def pair(self, session, text):
        s = self.store
        return s.ask(session,"Вопрос "+text), s.local_reply(session,"Ответ "+text)

    def seed(self, thread):
        s = self.store
        session = s.new_session(thread)
        rid = reports.for_thread(s,thread)
        refs = self.pair(session,thread)
        versions = Versions(s,rid)
        body = f'<src ref="{refs[1]}">Факт</src>'
        versions.save(Report(thread,(Section("Обзор",body),)), "initial","Есть ответ",refs)
        return session,rid

    async def test_switch_catch_up_and_return(self):
        store = self.store
        first, a = self.seed("first")
        second, b = self.seed("second")
        third, c = self.seed("third")
        self.assertEqual(len({a,b,c}),3)
        self.pair(second,"ещё")
        current = Versions(store,a)
        wishes.save(store,"Кратко")
        self.assertEqual(reports.bind(store,"second",a),2)
        self.assertEqual(reports.for_thread(store,"second"),b)
        self.pair(second,"после показа")
        self.assertEqual(reports.bind(store,"second",a,2),3)
        self.assertEqual(reports.bind(store,"second",a,3),0)
        client = Model(write("Сводка"),"Три ответа")
        await asyncio.gather(queue.drain(store,lambda:client), queue.drain(store,lambda:client))
        self.assertEqual(current.get().triggers,tuple(f"s2.{i}" for i in range(1,7)))
        self.assertEqual(len(client.requests),2)
        self.assertIn("Кратко",client.requests[0][1]["content"])
        self.assertNotIn("third",client.requests[0][1]["content"])
        self.assertEqual({r["id"]:r["chats"] for r in reports.list_reports(store)}, {a:2,b:0,c:1})
        self.assertEqual(reports.bind(store,"second",b),2)
        self.assertEqual(reports.bind(store,"second",b,2),0)
        self.assertFalse(wishes.read(store))
        await queue.drain(store,lambda:Model(write("Другой отчёт"),"Обновлён"))
        self.assertEqual(Versions(store,b).get().triggers,("s2.3","s2.4","s2.5","s2.6"))
        self.assertEqual(Versions(store,c).get().number,1)
        self.assertEqual(current.get().number,2)
        self.assertEqual(reports.bind(store,"second",a),0)
        self.assertEqual(list(queue.pending(store)),[])
        self.assertEqual(reports.bind(store,"second","off"),0)
        self.assertIsNone(reports.for_session(store,second))
        self.pair(second,"вне отчёта")
        self.assertFalse(list(queue.pending(Versions(store,a).store)))

    async def test_schedule_keeps_database_and_report_while_selection_changes(self):
        store = self.store
        first, a = self.seed("first")
        _, b = self.seed("second")
        reports.select(store,a)
        queue.configure(store,start=True)
        self.pair(first,"позже")
        client = Model(write("Сводка"),"Обновление")
        other = self.path.parent/"other.sqlite"
        with closing(Store(other,"a")) as decoy:
            decoy.new_session("first")
            decoy.ask(1,"Другая тетрадь")
            decoy.local_reply(1,"Другой ответ")
            Versions(decoy)
            with patch.dict(os.environ, KNIT_DB=str(other), KNIT_AUTH="0"), \
                    patch.object(queue,"model_client",return_value=client):
                queue.schedule(store)
                reports.select(store,b)
                await asyncio.gather(*queue._tasks)
            self.assertIsNone(Versions(decoy).get())
        self.assertEqual(Versions(store,a).get().triggers,("s1.3","s1.4"))
        self.assertEqual(Versions(store,b).get().number,1)
        self.assertEqual(len(client.requests),2)

    async def test_confirmed_reattach_includes_previously_skipped_answers_once(self):
        s = self.store
        self.seed("first")
        n, b = self.seed("second")
        queue.configure(s,start=True)
        self.pair(n,"ошибка")
        client = Model("","",write("Догнали"),"Обновлено")
        with self.assertRaises(RuntimeError):
            await queue.drain(s,lambda:client)
        await queue.drain(s,lambda:client)
        self.assertEqual(len(client.requests),2)
        reports.bind(s,"second","off")
        self.pair(n,"следующий")
        self.assertEqual(reports.bind(s,"second",b),2)
        self.assertEqual(reports.bind(s,"second",b,2),0)
        await queue.drain(s,lambda:client)
        self.assertEqual(Versions(s,b).get().triggers,("s2.3","s2.4","s2.5","s2.6"))
        self.assertFalse(list(queue.pending(s)))

    async def test_twice_failed_catchup_waits_for_explicit_retry(self):
        s = self.store
        _, a = self.seed("first")
        n, _ = self.seed("second")
        self.pair(n,"ошибка")
        self.assertEqual(reports.bind(s,"second",a,2),0)
        client = Model("","",write("Догнали"),"Обновлено")
        with self.assertRaises(RuntimeError):
            await queue.drain(s,lambda:client)
        await queue.drain(s,lambda:client)
        await queue.drain(s,lambda:client)
        self.assertEqual(len(client.requests),2)
        await queue.drain(s,lambda:client,retry=True)
        self.assertEqual(Versions(s,a).get().triggers,("s2.1","s2.2","s2.3","s2.4"))
        self.assertFalse(list(queue.pending(s)))

    def test_legacy_sessions_without_thread_ids_recover_for_each_book(self):
        s = self.store
        self.seed("Первая")
        with closing(Store(self.path,"other")) as other:
            other.new_session("second")
            refs = [other.ask(1,"Вопрос"),other.local_reply(1,"Ответ")]
            Versions(other).save(Report("Вторая",()),"v1","Сохранено",refs)
        with s.db:
            s.db.execute("DROP TABLE reports")
            s.db.execute("DROP TABLE chat_threads")
        for book,title in [("a","Первая"),("other","Вторая")]:
            with closing(Store(self.path,book)) as fresh:
                [(thread,_,_,_)] = fresh.threads()
                self.assertEqual(reports.for_thread(fresh,thread),book)
                self.assertEqual(Versions(fresh,book).get(1).report.title,title)
                self.assertEqual(web.status(fresh,thread)["version"],1)
                self.assertFalse(list(queue.pending(fresh)))

    def test_owner_locks_rename_archive(self):
        s = self.store
        n, rid = self.seed("Каталог")
        with closing(Store(self.path,"other")) as other:
            self.assertFalse(reports.list_reports(other))
            with self.assertRaises(ValueError):
                Versions(other,rid)
            with self.assertRaises(ValueError):
                reports.archive(other,rid)
            with self.assertRaises(ValueError):
                reports.rename(other,rid,"Доступ")
        with closing(Store(self.path.parent/"other.sqlite","a")) as other:
            self.assertNotEqual(queue.lock_key(s),queue.lock_key(other))
        reports.rename(s,rid,"Вручную")
        Versions(s,rid).save(Report("Авто",()),"another","Пусто",[])
        self.assertEqual(reports.list_reports(s)[0]["title"],"Вручную")
        reports.archive(s,rid)
        self.assertEqual(reports.list_reports(s),[])
        self.assertIsNone(reports.for_session(s,n))
        with self.assertRaises(ValueError):
            Versions(s,rid)
        self.assertEqual(s.db.execute("SELECT count(*) FROM report_versions").fetchone()[0],2)

    def test_web_access_confirmation_and_routing(self):
        from chainlit.auth import get_current_user
        app=FastAPI()
        app.dependency_overrides[get_current_user] = lambda:"a"
        web.install(app)
        first,a = self.seed("first")
        second,b = self.seed("second")
        headers={"origin":"http://localhost","x-knit":"1"}
        with patch.dict(os.environ,KNIT_DB=str(self.path),KNIT_BOOK="a"), patch.object(queue,"schedule") as start:
            client=TestClient(app,base_url="http://localhost")
            link = f"/report/{b}/1"
            self.assertIn("second",client.get(link).text)
            self.assertEqual(client.get("/report/a").status_code,200)
            self.assertEqual(client.get("/knit/status?thread=second").json()["report_id"],b)
            params={"thread":"second","report_id":b}
            response=client.post("/knit/bind",params=params,headers=headers,json={"report_id":a})
            self.assertEqual(response.json(),{"count":1})
            start.assert_not_called()
            state=client.post("/knit/bind",params=params,headers=headers,json={"report_id":a,"confirmed":1}).json()
            self.assertEqual(state["report_id"],a)
            start.assert_called_once()
            self.assertEqual(client.post("/knit/wishes",params=params,headers=headers,content="устарело").status_code,409)
            with patch.dict(os.environ,KNIT_BOOK="other"):
                self.assertEqual(client.get(link).status_code,404)
                self.assertEqual(client.get("/knit/status",params={"report_id":a}).status_code,404)
                self.assertEqual(client.get("/knit/status").json()["reports"],[])

    def test_migration_preserves_rows_and_old_page_keys(self):
        s = self.store
        self.seed("Первая")
        queue.preferences(s)
        wishes.save(s,"Пояснять")
        with s.db:
            s.db.execute("INSERT INTO editor_runs(report_id,operation,triggers,outcome,version) VALUES('a','first','[]','ok',1)")
            s.db.execute("DROP TABLE reports")
            s.db.execute("DROP INDEX threads_report")
            s.db.execute("ALTER TABLE chat_threads DROP COLUMN report")
            for table in ("report_versions","report_fragments","editor_runs"):
                s.db.execute(f"ALTER TABLE {table} DROP COLUMN book")
                s.db.execute(f"ALTER TABLE {table} RENAME COLUMN report_id TO book")
        for _ in range(2):
            with closing(Store(self.path,"a")) as fresh:
                item = Versions(fresh).get(1)
                self.assertEqual(item.report.title,"Первая")
                self.assertEqual(item.fragments[0].ref,"s1.2")
                self.assertEqual(reports.for_thread(fresh,"Первая"),"a")
                self.assertEqual(reports.list_reports(fresh)[0]["id"],"a")
                self.assertEqual(wishes.read(fresh),"Пояснять")
                self.assertEqual(fresh.db.execute("SELECT report_id FROM editor_runs").fetchall(),[("a",)])
