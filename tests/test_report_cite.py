# SPDX-License-Identifier: AGPL-3.0-only
import unittest

from markdown_it import MarkdownIt

from knit.report.cite import chat_text, display
from knit.report.store import Store


class CiteTest(unittest.TestCase):
    def test_order_table_repeat_and_reset(self):
        papers = {"d1": dict(name="notes.txt"), "d7": dict(
            authors="Sun и др.", year=2026, title="Метод", journal="Nature",
            doi="10.1234/abc", url="https://europepmc.org/article/MED/1", full=False)}
        answer, sources = display("Sun [d7][d1]\n\n|Результат|\n|---|\n|Повтор [d7]|", papers)
        html = MarkdownIt().enable("table").render(answer)
        self.assertEqual(html.count('<a href="#knit-cite-1">[1]</a>'), 2)
        self.assertIn('<a href="#knit-cite-2">[2]</a>', html)
        self.assertIn("<table>", html)
        self.assertEqual(sources, [
            "**[1]** Sun и др. (2026). [Метод](https://doi.org/10.1234/abc). Nature. *(только аннотация)*",
            "**[2]** notes.txt."])
        self.assertEqual(display("[d1]", papers), ("[[1]](#knit-cite-1)", ["**[1]** notes.txt."]))

    def test_no_markers(self):
        old = "Обзор d2. D2-рецепторы, [статья](https://example.org/)."
        self.assertEqual(display(old, {}), (old, []))

    def test_unknown_and_untrusted_metadata(self):
        answer, lines = display("[d25] [d8]", {"d8": dict(
            title="<script>[сайт](javascript:bad)", url="file:///tmp/x", authors="Имя", full=True)})
        self.assertNotIn("d25", answer)
        self.assertIn("недоступен", lines[0])
        html = MarkdownIt().render(lines[1])
        for bad in ("<script>", "<a ", "file://", "только аннотация"):
            self.assertNotIn(bad, html)

    def test_store_preserves_raw_answer_and_files(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        session = store.new_session()
        ref = store.ask(session, "Вопрос", [("memo.txt", "Файл")])
        store.save_paper(ref, dict(id="MED:42", title="Тест", url="https://europepmc.org/article/MED/42",
                                   full=True, body="Текст", authors="Учёный", year=2020))
        text = "См. [d2] и [d1]."
        reply = store.local_reply(session, text)
        answer = chat_text(text, store)
        self.assertIn("### Источники", answer)
        self.assertIn("**[1]** Учёный (2020). [Тест](https://europepmc.org/article/MED/42)", answer)
        self.assertIn("**[2]** memo.txt.", answer)
        self.assertNotIn("только аннотация", answer)
        self.assertEqual(store.source(reply)[0], text)
        self.assertEqual(chat_text(store.history(session)[-1][2], store), answer)
