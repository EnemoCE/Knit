# SPDX-License-Identifier: AGPL-3.0-only
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from knit.report import claims, chat, editor
from knit.report.sources import Sources
from knit.report.store import Store
from knit.report.versions import Report
from tests.test_report_editor import Model


class Notes(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/"db"
        self.s = Store(self.path, "mine")
        self.addCleanup(self.s.close)
        self.s.new_session()
        self.text = "Сравнить старую и новую выборки."
        self.ref = self.s.ask(1, "Запиши мою идею: " + self.text)

    def test_exact_and_authorized_only(self):
        with self.assertRaises(ValueError):
            claims.note(self.s, self.ref, "Сравнить выборки", "idea")
        with self.assertRaises(ValueError):
            claims.note(self.s, self.ref, self.text, "finding")
        for ref in (self.s.local_reply(1, "Запомни: тест"), self.s.ask(1,"Не записывай тест"),
                    self.s.ask(1, "тест"), self.s.ask(1, "А что означает «запиши тест»?")):
            with self.assertRaises(ValueError):
                claims.note(self.s, ref, "тест", "idea")
        self.assertEqual(claims.rows(self.s), [])

    def test_memory_isolation_idempotence_and_removal(self):
        record = claims.note(self.s, self.ref, self.text, "idea")
        self.assertEqual(record, claims.note(self.s, self.ref, self.text, "idea"))
        with closing(Store(self.path, "other")) as other:
            self.assertFalse(claims.rows(other))
            with self.assertRaises(ValueError):
                claims.revoke(other, record["id"])
        with closing(Store(self.path, self.s.book)) as restored:
            item, = claims.rows(restored)
            self.assertEqual(item["author"], "user")
            self.assertEqual(item["refs"], [self.ref])
            self.assertEqual(len(restored.memory.history(claims.SOURCE)), 1)
            self.assertIn(self.text, restored.memory.current()[0][2])
            claims.revoke(restored, record["id"])
            self.assertNotIn(self.text, restored.memory.current()[0][2])
            self.assertFalse(claims.context(restored))
            self.assertEqual(len(restored.memory.history(claims.SOURCE)), 2)
            with self.assertRaises(ValueError):
                claims.note(restored, self.ref, self.text, "idea")

    async def test_note_and_recall_with_all_search_off(self):
        model = Model(dict(id="n",name="note",args=dict(text=self.text,kind="idea")), "Записано")
        addr, error = await chat.answer(self.s, 1, self.ref, model, AsyncMock(), papers=Sources([]))
        self.assertIsNone(error)
        self.assertEqual(claims.rows(self.s)[0]["text"], self.text)
        self.assertEqual(self.s.db.execute("SELECT outcome FROM tool_calls WHERE name='note'").fetchone()[0], "ok")
        messages = editor.inputs(self.s, Report("Заголовок", ()), [self.ref, addr], 1000)[0]
        self.assertIn("[заметка пользователя:", messages[1]["content"])
        self.assertFalse(claims.editor_notes(self.s, [addr]))
        n = self.s.new_session()
        model = Model("Ранее вы записали идею")
        await chat.answer(self.s, n, self.s.ask(n, "Что я предлагал?"),model,AsyncMock(),papers=Sources([]))
        self.assertIn(self.text, model.requests[0][1]["content"])

    def test_observation_line_and_html(self):
        text = "Наблюдение:\n<script>нет</script>"
        ref = self.s.ask(1,"Пожалуйста, зафиксируй " + text)
        claims.note(self.s,ref,text,"observation")
        self.assertEqual(claims.rows(self.s)[0]["text"],text)
        self.assertEqual(len(self.s.memory.current()[0][2].splitlines()),1)
        self.assertNotIn("<script>",claims.panel(self.s))
