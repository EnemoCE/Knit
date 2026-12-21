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
