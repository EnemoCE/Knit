# SPDX-License-Identifier: AGPL-3.0-only
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from knit.report import dashboard, editor, history
from knit.report.markup import LinkCounts, count_links
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions
from tests.test_report_editor import Model, write


class CitationCoverage(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = self.root / "journal.sqlite"
        self.store = Store(self.db, "local")
        self.addCleanup(self.store.close)
        self.store.new_session("chat")
        self.quote = "The projection included three distinct populations."
        q = self.store.ask(1, "Что нашли?")
        self.store.save_paper(q, dict(id="test", url="https://example.org", title="Example article",
                                      abstract=self.quote, full=False))
        self.refs = [q, self.store.local_reply(1, "Три группы")]
        self.versions = Versions(self.store)

    async def test_repair_without_restart_and_abstract_only(self):
        model = Model(write('<src ref="s1.2 d1">Данные</src>'),
                      write('<src ref="d1" q="Example article">Данные</src>'),
                      write(f'<src ref="d1" q="{self.quote}">Данные</src>'), "Готово")
        result = await editor.edit(self.store, model, self.refs, "op")
        first = model.requests[1][-1]["content"]
        for text in ("d1", "Example article", "добавь q", "дословную фразу"):
            self.assertIn(text, first)
        self.assertIn("аннотации", model.requests[2][-1]["content"])
        self.assertEqual(len(result.report.sections), 1)
        self.assertEqual(result.fragments[0].text, self.quote)
        self.assertEqual(len(self.versions.history()), 1)

    async def test_repair_missing_closing_tags_without_silent_completion(self):
        article = f'<src ref="d1" q="{self.quote}">Три группы.</src>'
        answer = '<src ref="s1.2" q="Три группы">Ассистент согласен.</src>'
        good = "Описание\n" + article + " " + answer
        model = Model(write(good.replace("</src>", "")), write(good), "Готово")
        version = await editor.edit(self.store, model, self.refs, "repair-tags")
        feedback = model.requests[1][-1]["content"]
        for hint in ("Незакрытый тег src", "строке 2", "ни одного </src>", "Образец"):
            self.assertIn(hint, feedback)
        self.assertEqual(self.store.db.execute(
            "SELECT outcome FROM tool_calls WHERE name='write_section' ORDER BY rowid"
        ).fetchall(), [("rejected",), ("ok",)])
        self.assertEqual([s.body for s in version.report.sections], [good])
        self.assertEqual([f.ref for f in version.fragments], ["d1", "s1.2"])

    async def test_repeat_reloads_prompt(self):
        model = Model(write("Данные"), "Готово", write("Новые данные"), "Повтор")
        (self.root/"editor-findings.md").write_text("Выводы {count}")
        path = self.root / "editor.md"
        with patch.object(editor, "PROMPTS", self.root):
            path.write_text("Первый")
            await editor.edit(self.store, model, self.refs, "first")
            path.write_text("Второй")
            await editor.edit(self.store, model, self.refs, "second", repeat_base=0)
        self.assertEqual([m[0]["content"] for m in model.requests],
                         ["Первый", "Первый", "Второй", "Второй"])

    def test_panel_counts_visible_legacy_excerpts_dashboard_counts_explicit_q(self):
        def save(body, name):
            report = Report("Заголовок", (Section("Секция", body),))
            self.versions.save(report, name, "Изменения", self.refs)
        save(f'Результат. <src ref="d1">{self.quote}</src>\n\n'
             '<src ref="s1.1 d1">Сравнение</src>', "old")
        save('<src ref="d1">Новый текст</src>', "lost")
        save(f'<src q="{self.quote}" ref="d1">Восстановлено</src>', "restored")
        pages = self.versions.history()
        warning = "В этой версии стало меньше цитат статей: 1 → 0"
        self.assertIn(warning, history.panel(self.versions, pages, 2))
        for number in (1, 3):
            self.assertNotIn(warning, history.panel(self.versions, pages, number))
        with closing(dashboard.journal(self.db)) as db:
            data = dashboard.metrics(db, book="local")
            self.assertFalse(dashboard.metrics(db, book="other")["links"])
        self.assertEqual(data["links"], [(1, 1, 2, 0, 1), (1, 2, 1, 0, 0), (1, 3, 1, 1, 0)])
        self.assertIn("100,00 %", dashboard.markdown(data))

    def test_count_quoted_entire_material_and_repeated_links(self):
        self.assertEqual(count_links(['<src q="abc > xyz" ref="d2">A</src>',
                                      '<src ref="d2 d3 s1.1">B</src>']), LinkCounts(3, 1, 1))
        self.assertIn("доля", LinkCounts(2, 1, 0).warning(LinkCounts(1, 1, 0)))
