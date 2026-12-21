# SPDX-License-Identifier: AGPL-3.0-only
from contextlib import closing
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from knit.report import web
from knit.report.store import Store
from knit.report.versions import Report, Versions, Section


class ReportPage(unittest.TestCase):
    def test_wishes_scopes_and_clearing(self):
        headers = {"origin":"http://localhost", "x-knit":"1"}
        with closing(Store()) as s:
            web.wishes.save(s,"Общее", general=True)
            self.client.post("/knit/wishes",headers=headers,content="Только тут")
            self.assertEqual(self.client.get("/knit/status").json()["wishes"],"Только тут")
            with closing(Store(book="other")) as other:
                self.assertEqual(web.wishes.combined(other),"Ко всем отчётам: Общее")
            self.client.post("/knit/wishes",headers=headers,content="")
            self.assertEqual(web.wishes.read(s),"")
            self.assertEqual(web.wishes.read(s,general=True),"Общее")

    def test_restart_allows_repeating_an_interrupted_update(self):
        with closing(Store()) as store, store.db:
            store.db.execute("""INSERT INTO editor_runs(book,operation,triggers,outcome,trace_id)
                              VALUES('local','orphan','["s1.1","s1.2"]','running','t')""")
        state = self.client.get("/knit/status").json()
        self.assertEqual(state["state"], "interrupted")
        self.assertTrue(state["rebuild"]["available"])
        self.assertFalse(state["rebuild"]["active"])
        self.assertIn("Обновить отчёт ещё раз", state["rebuild"]["error"])
        with closing(Store()) as store:
            self.assertEqual(web.rebuild.target(store), (2, 2, ["s1.1", "s1.2"]))

    def test_findings_require_current_version_and_same_origin(self):
        headers = {"origin":"http://localhost", "x-knit":"1"}
        with closing(Store()) as store:
            section = Section("Наблюдения и выводы", '- <src ref="s1.2">Проверить.</src>')
            Versions(store).save(Report("Доклад", (section,)), "three", "Выводы", ["s1.2"])
        state = self.client.get("/knit/status").json()
        row, = state["findings"]
        self.assertEqual(row["text"], "Проверить.")
        ids = [row["id"]]
        body = dict(version=state["version"], shown=ids, selected=ids)
        self.assertEqual(self.client.post("/knit/findings",json=body).status_code,403)
        result = self.client.post("/knit/findings",headers=headers,json=body)
        self.assertEqual(result.json()["findings"], [])
        self.assertEqual(self.client.post("/knit/findings",headers=headers,json=body).status_code,409)

    def test_manual_report_controls(self):
        headers = {"origin":"http://localhost", "x-knit":"1"}
        state = self.client.get("/knit/status").json()["rebuild"]
        self.assertTrue(state["available"])
        self.assertFalse(state["active"])
        with patch.object(web.rebuild,"start") as start, patch.object(web.rebuild,"stop") as stop:
            for name in ("repeat",):
                self.assertEqual(self.client.post("/knit/"+name).status_code,403)
                self.assertEqual(self.client.post("/knit/"+name,headers=headers).status_code,200)
                start.assert_called_once()
            start.side_effect = RuntimeError("Редактор уже работает")
            self.assertEqual(self.client.post("/knit/repeat",headers=headers).status_code,409)
            self.assertEqual(self.client.post("/knit/stop",headers=headers).status_code,200)
            stop.assert_called_once()

    def setUp(self):
        from chainlit.auth import get_current_user
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        env = patch.dict(os.environ, KNIT_DB=root.name + "/test.sqlite", KNIT_BOOK="local")
        env.start()
        self.addCleanup(env.stop)
        app = FastAPI()
        app.dependency_overrides[get_current_user] = lambda: "local"
        web.install(app)
        self.client = TestClient(app, base_url="http://localhost")
        with closing(Store()) as store:
            store.new_session("chat")
            store.ask(1, "Тема")
            store.local_reply(1, "Есть данные")
            versions = Versions(store)
            self.assertTrue(web.status(store)["suggest"])
            versions.save(Report("Отчёт", (Section("Тема",'<src ref="s1.2">Есть данные</src>'),)),
                          "first", "Первая версия", ["s1.1","s1.2"])
            versions.save(Report("Отчёт", (Section("Тема", "Обновление", "sec-1"),)),
                          "second", "Уточнение", ["s1.2"])

    def test_facts_require_explicit_consent(self):
        path = "/report/local/facts"
        headers = {"origin":"http://localhost", "x-knit":"1"}
        self.assertIn(path+"?panel=1#links", self.client.get("/report/local?panel=1").text)
        self.assertIn('href="/report/local?panel=1"', self.client.get(path+"?panel=1").text)
        self.assertIn("Включить учёт фактов", self.client.get(path).text)
        self.assertEqual(self.client.get("/report/another/facts").status_code, 404)
        self.assertEqual(self.client.post(path, json={"action":"enable"}).status_code, 403)
        self.assertEqual(self.client.post(path, headers=headers, json={"action":"enable"}).status_code, 200)
        self.assertIn("Выключить учёт фактов", self.client.get(path).text)
        self.assertEqual(self.client.post(path, headers=headers, json={"action":"choose"}).status_code, 400)
        self.assertEqual(self.client.post(path, headers=headers, json={"action":"disable"}).status_code, 200)
        self.assertIn("Включить учёт фактов", self.client.get(path).text)

    def test_auth_scope_and_post(self):
        self.assertEqual(self.client.get("/report/elsewhere").status_code,404)
        self.assertEqual(self.client.get("/report/local/3").status_code,404)
        self.assertEqual(self.client.post("/knit/start").status_code,403)
        with patch("knit.report.report_queue.schedule") as schedule:
            response = self.client.post("/knit/start",headers={"origin":"http://localhost","x-knit":"1"})
            self.assertTrue(response.json()["enabled"])
            schedule.assert_called_once()

    def test_versions_and_source(self):
        self.assertIn("<ins>Обновление</ins>", self.client.get("/report/local").text)
        self.assertNotIn("<ins>Обновление", self.client.get("/report/local/1").text)
        fragment = self.client.get("/knit/source?anchor=s1.2:0:11").json()
        self.assertEqual(fragment["text"], "Есть данные")
        self.assertTrue(fragment["url"].startswith("/thread/chat#knit-"))
        self.assertEqual(len(fragment["exchange"]),2)

    def test_downloads(self):
        for fmt, expected in (("md","↗"),("tags","<src")):
            r = self.client.get(f"/report/local/1?format={fmt}")
            self.assertIn(expected,r.text)
            self.assertIn("attachment",r.headers["content-disposition"])
        with patch("knit.report.web.pdf_bytes",return_value=b"%PDF") as pdf:
            r = self.client.get("/report/local?version=1&format=pdf")
            self.assertEqual(r.content,b"%PDF")
            self.assertIn("Есть данные",pdf.call_args.args[0])

    def test_new_chat_offer_and_dismissal_are_local_to_thread(self):
        with closing(Store()) as store:
            for thread in ("first", "second"):
                n=store.new_session(thread)
                store.ask(n,"Вопрос")
                store.local_reply(n,"Ответ")
        self.assertFalse(self.client.get("/knit/status").json()["suggest"])
        self.assertTrue(self.client.get("/knit/status?thread=first").json()["suggest"])
        self.client.post("/knit/dismiss?thread=first",headers={"origin":"http://localhost","x-knit":"1"})
        self.assertFalse(self.client.get("/knit/status?thread=first").json()["suggest"])
        self.assertTrue(self.client.get("/knit/status?thread=second").json()["suggest"])

    def test_quoted_chat_links_point_to_each_exact_range(self):
        with closing(Store()) as store:
            question = store.ask(1, "Пример 😀 с **двумя словами**.", [])
            answer = store.local_reply(1, "Да, две    части.")
            body = ('<src ref="s1.3" q="**двумя словами**">Пример</src> '
                    '<src ref="s1.4" q="две    части">Ответ</src>')
            v = Versions(store).save(Report("Отчёт", (Section("Обзор", body),)), "more", "", [question, answer])
        for i, f in enumerate(v.fragments):
            source = self.client.get("/knit/source", params={"anchor":f.anchor()}).json()
            self.assertEqual(source["role"], ("user","assistant")[i])
            self.assertEqual(source["quote"], f.text)
            self.assertEqual(len(source["before"]), f.offset)
            self.assertEqual(source["index"], i+2)
            self.assertTrue(source["url"].endswith("~"+f.anchor()))
            self.assertNotIn(f.text, source["url"])
            for suffix in ("", "?panel=1"):
                page = self.client.get("/report/local/3"+suffix).text
                self.assertIn('href="'+source["url"]+'"', page)
                self.assertIn('data-anchor="'+f.anchor()+'"', page)
        with patch("knit.report.web.pdf_bytes",return_value=b"%PDF") as pdf:
            self.client.get("/report/local/3?format=pdf")
            printed = pdf.call_args.args[0]
            self.assertIn('href="#message-1"', printed)
            self.assertNotIn('/thread/chat', printed)

    def test_paper_numbering_panel_diff_and_copy(self):
        import re
        with closing(Store()) as store:
            store.save_paper("s1.1",dict(id="MED:42",title="Анализ сна",authors="Smith J.",
                year=2025,journal="Sleep",doi="10.1234/42",url="https://europepmc.org/article/MED/42",
                body="Точная цитата. Другой фрагмент.",full=True))
            Versions(store).save(Report("Отчёт", (Section("Тема", 'Материал d1. '
                '<src ref="d1" q="Точная цитата">Факт</src> <src ref="d1 s1.2">Общее</src>',"sec-1"),)),
                "legacy","Обновлено по s1.2 и d1",["s1.2"])
        for suffix in ["", "?panel=1"]:
            page=self.client.get("/report/local/3"+suffix).text
            self.assertEqual(page.count('href="#paper-1"'),1)
            self.assertEqual(page.count('href="#quote-1"'),1)
            self.assertEqual(page.count('id="paper-1"'),1)
            self.assertIn('href="https://doi.org/10.1234/42"',page)
            self.assertIn('data-quote="quote-1"',page)
            self.assertIn('Скопировать как Markdown',page)
            visible=re.sub(r"<[^>]*>","",page)
            self.assertNotRegex(visible,r"\b(d1|s1\.2)\b")
        md=self.client.get("/report/local/3?format=md").text
        self.assertIn("## Литература",md)
        self.assertNotRegex(md,r"\b(d1|s1\.2)\b|<src")
