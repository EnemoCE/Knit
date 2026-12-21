# SPDX-License-Identifier: AGPL-3.0-only
import asyncio
import json
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from knit.report import claims, history, report_queue, web
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions


class HistoryTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        env = patch.dict(os.environ, KNIT_DB=root.name + "/test.sqlite", KNIT_BOOK="local", KNIT_AUTH="0")
        env.start()
        self.addCleanup(env.stop)
        s = self.store = Store()
        self.addCleanup(s.close)
        self.versions = Versions(s)
        report_queue.preferences(s)
        self.refs = []
        n = s.new_session("chat")
        for i in range(1, 6):
            question = s.ask(n, f"Вопрос {i}")
            answer = s.local_reply(n, f"Ответ {i}")
            refs = [question, answer]
            self.refs.extend(refs)
            # Replace the entire section each time, so restoring must recover retired IDs.
            section = Section("Данные", f'<src ref="{answer}">Ответ {i}</src>')
            summary = "Готово <script>bad()</script>" if i == 4 else f"Изменение {i}"
            self.versions.save(Report("Обзор", (section,)), f"op{i}", summary, refs, i / 10, i * 1000)
        s.rename("chat", "Первый <чат>")
        self.url = "/knit/history/local/"
        self.headers = {"origin": "http://localhost", "x-knit":"1"}

    def client(self):
        from chainlit.auth import get_current_user
        app = FastAPI()
        app.dependency_overrides[get_current_user] = lambda: "local"
        web.install(app)
        return TestClient(app, base_url="http://localhost")

    def test_return_copies_old_snapshot_and_never_automatically_replays(self):
        v = self.versions
        original = v.get(2)
        with patch.object(history.editor, "edit") as edit:
            result = history.restore(v, 2, base=5)
            self.assertEqual(list(report_queue.pending(self.store)), [])
            edit.assert_not_called()
        self.assertEqual(result.number, 6)
        self.assertEqual(result.change, "Возврат к версии 2")
        self.assertEqual(result.report, original.report)
        self.assertEqual(result.fragments, original.fragments)
        self.assertEqual(result.cost_rub, 0)
        self.assertEqual(v.open_source(result.fragments[0])[0], "Ответ 2")
        self.assertEqual(history.unanswered(v), self.refs[4:])
        with self.assertRaises(ValueError):
            history.restore(v, 3, base=5)
        self.assertEqual(v.get().number, 6)
        back = history.restore(v, 5, base=6)
        self.assertEqual(back.report, v.get(5).report)
        self.assertEqual(history.unanswered(v), [])
        self.assertEqual(len(v.history()), 7)
        again = history.restore(v, 6, base=7)
        self.assertEqual(again.report, original.report)
        self.assertEqual(history.unanswered(v), self.refs[4:])
        added = v.save(Report("Обзор", (Section("Новый", "Текст"),)), "new", "", [])
        self.assertEqual(added.report.sections[0].id, "sec-6")

    def test_branching_rollbacks_never_lose_or_double_count_answers(self):
        v, store = self.versions, self.store
        history.restore(v, 2, base=5)
        pair = [store.ask(1, "Новый вопрос"), store.local_reply(1, "Новый ответ")]
        v.save(Report("Новая ветка", (Section("Тема", "Новый ответ"),)), "branch", "Дополнение", pair)
        self.assertEqual(history.unanswered(v), self.refs[4:])
        for target, missing in ((5, pair), (6, self.refs[4:] + pair), (7, self.refs[4:]), (5, pair)):
            previous = v.get(target)
            result = history.restore(v, target, base=v.get().number)
            self.assertEqual(result.report, previous.report)
            self.assertEqual(result.fragments, previous.fragments)
            self.assertEqual(history.unanswered(v), missing)
            self.assertEqual(list(report_queue.pending(store)), [])

    def test_open_latest_resumes_live_updates_fixed_snapshots_do_not(self):
        history.restore(self.versions, 2, base=5)
        c = self.client()
        for suffix in ("", "?panel=1"):
            older = c.get("/report/local/2" + suffix).text
            self.assertIn('data-version="2" data-live="0"', older)
            self.assertIn('href="/report/local">Открыть</a>', older)
            self.assertIn('href="/report/local/5">Открыть</a>', older)
            self.assertIn(" · 0 с · 0,00 ₽", older)
            current = c.get("/report/local" + suffix).text
            self.assertIn('data-version="6" data-live="1"', current)
            self.assertIn('data-version="6" data-live="0"', c.get("/report/local/6" + suffix).text)

    def test_only_undecided_findings_removed_and_source_of_decision_retained(self):
        s = self.store
        claims.setup(s)
        fields = {r[1] for r in s.db.execute("PRAGMA table_info(claims)")}
        with s.db:
            for status, number in (("proposed", 5), ("accepted", 4), ("rejected", 3), ("proposed", 2)):
                values = dict(book=s.book, author="model", kind="finding", text=str(number), status=status,
                              section="sec-1", version=number, refs='["s1.2"]')
                if "report_id" in fields:
                    values["report_id"] = s.book
                s.db.execute(f"INSERT INTO claims ({','.join(values)}) VALUES({','.join('?' for _ in values)})",
                             tuple(values.values()))
        history.restore(self.versions, 2, base=5)
        self.assertEqual([r["version"] for r in claims.rows(s, "proposed")], [2])
        self.assertEqual([r["version"] for r in claims.rows(s)], [4])
        self.assertEqual([r["version"] for r in claims.rows(s, "rejected")], [3])

    def test_three_answers_in_one_explicit_editor_operation(self):
        history.restore(self.versions, 2, base=5)
        async def fake(store, client, refs, operation, **kwargs):
            self.assertEqual(refs, self.refs[4:])
            return Versions(store).save(Report("Итог", (Section("Обновление","Новая версия"),)),
                                        operation, "Учтены три ответа", refs, base=6)
        with patch.object(history.editor, "edit", side_effect=fake) as edit, \
                patch.object(history.queue, "model_client", return_value=object()):
            result = self.client().post(self.url + "catchup?base=6", headers=self.headers)
            self.assertEqual(result.json(), {"version":7})
            self.assertEqual(history.unanswered(self.versions), [])
            self.assertEqual(self.client().post(self.url+"catchup?base=6", headers=self.headers).status_code,409)
            edit.assert_awaited_once()
        back = history.restore(self.versions, 5, base=7)
        self.assertEqual(back.report, self.versions.get(5).report)

    def test_failed_edit_retains_batch_unchanged_edit_consumes_it(self):
        v = self.versions
        history.restore(v, 2, base=5)
        async def unchanged(store, client, refs, operation, **kwargs):
            key = "report_id" if hasattr(v, "report_id") else "book"
            with store.db:
                store.db.execute(f"""INSERT INTO editor_runs({key},operation,triggers,outcome,trace_id)
                               VALUES(?,?,?,'unchanged','trace')""", (store.book,operation,json.dumps(refs)))
        with patch.object(history.editor, "edit", side_effect=RuntimeError("test")):
            with self.assertRaises(RuntimeError):
                asyncio.run(history.catchup(v, 6, lambda model: object()))
        self.assertEqual(history.unanswered(v), self.refs[4:])
        with patch.object(history.editor, "edit", side_effect=unchanged):
            asyncio.run(history.catchup(v, 6, lambda model: object()))
        self.assertEqual(v.get().number, 6)
        self.assertEqual(history.unanswered(v), [])

    def test_page_comparison_permissions_and_confirmation(self):
        c = self.client()
        for suffix in ("", "?panel=1"):
            page = c.get("/report/local" + suffix).text
            self.assertIn("История · 5", page)
            self.assertLess(page.index("Изменение 5"), page.index("Изменение 2"))
            self.assertIn("Сравнить с текущей", page)
            self.assertIn("Вернуться к этой версии", page)
            self.assertIn("Первый &lt;чат&gt;", page)
            self.assertNotIn("<script>bad()", page)
            self.assertIn("0,40 ₽", page)
            self.assertIn("confirm(prompt)", page)
        diff = c.get(self.url + "diff?before=2&after=5").text
        self.assertIn("Ответ 2", diff)
        self.assertIn("Ответ 5", diff)
        action = self.url + "restore?version=2&base=5"
        self.assertEqual(c.post(action).status_code, 403)
        self.assertEqual(c.post(action.replace("local","other"), headers=self.headers).status_code, 404)
        self.assertEqual(c.post(action, headers=self.headers).json(), {"version":6,"missing":3})
        self.assertEqual(c.post(action, headers=self.headers).status_code, 409)
        self.assertIn("После возврата не учтены ответы: 3", c.get("/report/local").text)
        self.assertIn("Ответ 2", c.get("/report/local/6").text)
        self.assertIn("Ответ 5", c.get("/report/local/5").text)

    def test_restore_atomicity_and_busy_editor(self):
        with patch.object(claims, "withdraw_after", create=True, side_effect=RuntimeError("test")):
            with self.assertRaises(RuntimeError):
                history.restore(self.versions, 2, base=5)
        self.assertEqual(self.versions.get().number, 5)
        async def running():
            async with history._lock(self.store):
                with self.assertRaisesRegex(ValueError, "Редактор занят"):
                    await history.catchup(self.versions, 5)
        asyncio.run(running())

    def test_another_report_is_not_changed(self):
        if not hasattr(self.store, "report_id"):
            self.skipTest("Требуется схема П21")
        from knit.report import reports
        s = self.store
        n = s.new_session("second")
        report_id = reports.for_session(s, n)
        self.assertNotEqual(report_id, s.book)
        v = Versions(s, report_id)
        for i in range(2):
            refs = [s.ask(n, f"Новый вопрос {i}"), s.local_reply(n, f"Новый ответ {i}")]
            v.save(Report("Другой отчёт", (Section("Тема", f"Данные {i}"),)), f"op{i}", "Итог", refs)
        c = self.client()
        action = f"/knit/history/{report_id}/restore?version=1&base=2"
        self.assertEqual(c.post(action, headers=self.headers).json(), {"version":3,"missing":1})
        self.assertEqual(v.get().report, v.get(1).report)
        self.assertEqual(history.unanswered(v), refs)
        self.assertEqual(self.versions.get().number, 5)
        self.assertEqual(history.unanswered(self.versions), [])
