# SPDX-License-Identifier: AGPL-3.0-only
from contextlib import closing
from importlib.util import find_spec
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from knit.report import claims, findings, nav, web
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions
from knit.research import Book


class ClaimScopes(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:", "owner")
        self.addCleanup(self.store.close)
        self.store.new_session("chat")
        self.text = "Оставить первую версию."
        self.ref = self.store.ask(1, "Зафиксируй решение: " + self.text)

    def test_decision_is_verbatim_and_retractable(self):
        s = self.store
        with self.assertRaises(ValueError):
            claims.note(s, self.ref, "Оставить старый вариант", "decision")
        with self.assertRaises(ValueError):
            claims.note(s, s.ask(1, "Обсудим решение"), "решение", "decision")
        entry = claims.note(s, self.ref, self.text, "decision")
        self.assertIn(self.text, claims.context(s))
        self.assertEqual(claims.editor_notes(s,[self.ref]), ["[решение пользователя: Оставить первую версию. (s1.1)]"])
        claims.revoke(s, entry["id"])
        self.assertNotIn(self.text, claims.context(s))
        self.assertEqual(claims.editor_notes(s,[self.ref]), [])

    def test_old_claims_migrate_inside_transaction(self):
        s = self.store
        s.db.execute("""CREATE TABLE claims(id INTEGER PRIMARY KEY, book, kind, text, author, status,
                      refs, section, version, created, updated, UNIQUE(book,kind,text))""")
        with s.db:
            s.db.execute("""INSERT INTO claims VALUES
                    (17,'owner','idea','старое','user','accepted','["s1.1"]',NULL,NULL,'then','then')""")
        s.db.execute("BEGIN IMMEDIATE")
        claims.setup(s)
        self.assertTrue(s.db.in_transaction)
        s.db.rollback()
        self.assertNotIn("report_id", {c[1] for c in s.db.execute("PRAGMA table_info(claims)")})
        old, = claims.rows(s)
        self.assertEqual((old["id"],old["report_id"],old["updated"]),(17,"owner","then"))
        self.assertGreater(claims.note(s,self.ref,self.text,"decision")["id"], 17)
        claims.setup(s)
        self.assertEqual(len(claims.rows(s)),2)

    def test_withdraw_preserves_decisions_and_other_report(self):
        s = self.store
        report = Report("Данные", (Section(findings.TITLE, '- <src ref="s1.1">Один</src>'),))
        versions = Versions(s)
        v = versions.save(report, "one", "", [self.ref])
        shown = [i["id"] for i in findings.pending(s, 1)]
        findings.decide(s, 1, shown, shown)
        with s.db:
            findings.publish(s, v, report_id="another")
        report = Report("Данные", (Section(findings.TITLE, '- <src ref="s1.1">Два</src>'),))
        versions.save(report, "two", "", [self.ref])
        claims.note(s, self.ref, self.text, "decision")
        with s.db:
            claims.withdraw_after(s, s.book, 1)
        self.assertEqual({i["kind"] for i in claims.rows(s)}, {"decision","finding"})
        self.assertEqual([i["report_id"] for i in claims.rows(s, "proposed")], ["another"])
        s.report_id = "another"
        self.assertEqual([r["text"] for r in findings.pending(s,1)], ["Один"])

    def test_core_conflicts_and_decisions(self):
        s = self.store
        book = Book(s.memory)
        for label in ("первый","второй"):
            version = s.memory.put(label,"Вариант " + label)
            fid = book.confirm(label, version, 1, "Вариант", "название", label, "2026-01-02", .9)
        self.assertEqual(len(nav._disputes(s)[0]),1)
        book.choose(fid, "Более поздний источник")
        conflicts, history = nav._disputes(s)
        self.assertFalse(conflicts)
        self.assertEqual(history[0]["reason"], "Более поздний источник")
        self.assertIn("второй", history[0]["text"])


@unittest.skipUnless(find_spec("knit.report.reports"), "Requires P21 report picker")
class Navigation(unittest.TestCase):
    def setUp(self):
        from chainlit.auth import get_current_user
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        env = patch.dict(os.environ, KNIT_DB=root.name + "/db.sqlite", KNIT_BOOK="mine", KNIT_AUTH="0")
        env.start()
        self.addCleanup(env.stop)
        app = FastAPI()
        app.dependency_overrides[get_current_user] = lambda:"local"
        web.install(app)
        self.client = TestClient(app, base_url="http://localhost")
        self.addCleanup(self.client.close)
        self.headers = {"origin":"http://localhost", "x-knit":"1"}

    def publish(self, thread, owner="mine"):
        from knit.report import reports
        with closing(Store(book=owner)) as s:
            session = s.new_session(thread)
            key = reports.for_thread(s,thread)
            ref = s.ask(session,"Запиши идею: " + thread)
            report = Report(thread, (Section(findings.TITLE, f'- <src ref="{ref}">Итог</src>'),))
            Versions(s, key).save(report,"one","",[ref])
            claims.note(s,ref,thread,"idea")
            return key

    @patch.object(web.queue, "schedule")
    def test_change_report_requires_consent_for_unread_answers(self, schedule):
        first = self.publish("one")
        second = self.publish("two")
        with closing(Store()) as s:
            s.local_reply(1, "Ответ для отчёта")
        url = "/knit/nav?thread=one"
        def bind(**fields):
            return self.client.post("/knit/bind?thread=one", headers=self.headers,
                                    json={"report_id":second, **fields}).json()
        forged = self.client.post(url, headers=self.headers, json={"action":"bind", "report_id":second})
        self.assertEqual(forged.status_code,409)
        self.assertEqual(bind(), {"count":1})
        self.assertEqual(self.client.get(url).json()["current"],first)
        schedule.assert_not_called()
        self.assertEqual(bind(confirmed=1)["report_id"],second)
        schedule.assert_called_once()
        schedule.reset_mock()
        data = self.client.get(url).json()
        self.assertEqual(data["current"],second)
        note, = [n for n in data["notes"] if n["report_id"]==second]
        self.assertEqual(note["text"],"two")
        data = self.client.post(url,headers=self.headers,json={"action":"revoke","id":note["id"]}).json()
        self.assertEqual([n["text"] for n in data["notes"]],["one"])
        self.assertFalse(data["decisions"])
        self.assertFalse(data["choices"])
        self.assertFalse(data["history"])
        schedule.assert_not_called()

    @patch.object(web.queue, "schedule")
    def test_controls_and_isolation(self, schedule):
        first = self.publish("первый")
        second = self.publish("второй")
        foreign = self.publish("закрытый","other")
        url = "/knit/nav?thread=первый"
        data = self.client.get(url).json()
        self.assertEqual(data["current"], first)
        self.assertEqual(len(data["reports"]), 2)
        self.assertEqual(len(data["pending"]), 2)
        self.assertEqual({n["text"] for n in data["notes"]}, {"первый","второй"})
        self.assertTrue(all("#knit-" in n["url"] for n in data["notes"]))
        self.assertEqual(self.client.post(url,json={}).status_code,403)
        def post(**fields):
            return self.client.post(url, headers=self.headers, json=fields)
        self.assertEqual(post(action="archive",report_id=foreign).status_code,409)
        group, = (g for g in data["pending"] if g["report_id"]==second)
        ids = [g["id"] for g in group["items"]]
        self.assertEqual(post(action="decide",report_id=first,version=1,shown=ids,selected=ids).status_code,409)
        data = post(action="decide",report_id=second,version=1,shown=ids,selected=ids).json()
        self.assertEqual(len(data["pending"]),1)
        self.assertEqual(data["history"][0]["url"], f"/report/{second}/1#sec-1")
        self.assertEqual(data["history"][0]["status"],"accepted")
        data = post(action="revoke",id=ids[0]).json()
        self.assertEqual(len(data["notes"]),2)
        with closing(Store()) as s:
            self.assertNotIn("Итог",claims.context(s))
        data = post(action="rename",report_id=first,title="Новый заголовок").json()
        self.assertIn("Новый заголовок",[r["title"] for r in data["reports"]])
        data = post(action="archive",report_id=first).json()
        self.assertIsNone(data["current"])
        self.assertEqual([r["id"] for r in data["reports"]], [second])
        schedule.assert_not_called()
