# SPDX-License-Identifier: AGPL-3.0-only
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import re
import unittest

from knit.report.markup import reader_text
from knit.report.render import CITATION_JS, fragment_html, page_html
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions


class Render(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.session = self.store.new_session()
        self.versions = Versions(self.store)

    def test_collapsible_sections_keep_quote_links_and_print_everything(self):
        from knit.report.pdf import _print_html

        quote = "Один и тот же протокол"
        self.store.ask(self.session, "Сравни", [("test.md", quote)])
        section = Section("Обзор", "Краткий вывод.\n\n### Подробности\n\n"
                          f'<src ref="d1" q="{quote}">Протоколы совпали.</src>')
        v = self.versions.save(Report("Работа", (section, Section("Итог", "Конец."))), "op", "", [])
        panel = fragment_html(v, self.store.source)
        self.assertIn('data-expand="all">Развернуть всё</button>', panel)
        self.assertIn('data-expand="none">Свернуть всё</button>', panel)
        for sec in v.report.sections:
            self.assertIn(f'<a href="#{sec.id}">{sec.title}</a>', panel)
            self.assertIn(f'<section id="{sec.id}"><details class="chapter" open>'
                          f'<summary><h2>{sec.title}</h2></summary>', panel)
        chapter, sources = panel.split('id="sources"')
        self.assertNotIn(quote, chapter)
        self.assertIn('data-quote="quote-1"', chapter.split('class="more"')[1])
        self.assertIn(f'<p id="quote-1">{quote} <a href="#cite-1"', sources)
        self.assertIn('<details><summary>Цитируемые места (1)', sources)
        printed = _print_html(panel)
        disclosures = re.findall(r"<details([^>]*)>", printed)
        self.assertEqual(len(disclosures), 4)
        self.assertTrue(all("open" in attrs.split() for attrs in disclosures))
        self.assertIn("Протоколы совпали.", printed)
        self.assertIn(quote, printed)

    def test_details_and_trailing_source_excerpts(self):
        from knit.report.pdf import _print_html
        quote = "The projection included three distinct populations."
        question = "Какие клетки вошли в эту выборку?"
        self.store.ask(self.session, question, [("paper.md", quote)])
        body = (f'В выборке три группы. <src ref="d1">{quote}</src>\n\n'
                f'Состав важен. <src ref="s1.1">{question}</src>\n\n'
                '### Подробности\n\nМетод подсчёта.')
        sample = Section("Пример", '~~~\n### Подробности\n~~~\n\n<src ref="d1">'+quote+'</src>')
        report = Report("Тема", (Section("Обзор", body), sample))
        v = self.versions.save(report, "one", "", ["s1.1"])
        rendered = fragment_html(v, self.store.source)
        main, rest = rendered.split("</section>", 1)
        self.assertNotIn(quote, main)
        self.assertNotIn(question, main)
        self.assertIn('data-quote="quote-1"', main)
        self.assertIn('<details class="more"><summary>Подробности</summary>', main)
        self.assertIn('<details open class="more">', _print_html(main))
        self.assertIn('Метод подсчёта.', main)
        self.assertNotIn('class="more"', rest)
        self.assertIn(quote, rest.split('id="sources"')[0])
        self.assertIn(quote, rest.split('id="sources"')[1])
        self.assertIn(question, rest)
        self.assertIn(body, v.report.render())

    def test_fixture_table_and_links_to_exact_excerpts(self):
        path = Path(__file__).resolve().parents[1] / "eval/dialogs/render-fixture.json"
        fixture = json.loads(path.read_text(encoding="utf-8"))
        files = [(f["name"], f["text"]) for f in fixture["materials"]]
        for message in fixture["messages"]:
            if message["role"] == "user":
                self.store.ask(self.session, message["text"], files)
                files = []
            else:
                self.store.local_reply(self.session, message["text"])
        raw = fixture["report"]
        report = Report(raw["title"], tuple(Section(s["title"], s["body"]) for s in raw["sections"]))
        v = self.versions.save(report, "render-fixture", "Пример", ["s1.6"])
        self.assertNotIn("вымышлены", fragment_html(v, self.store.source))
        self.assertNotIn("вымышлены", page_html(v, [v], self.store.source))
        panel = fragment_html(v, self.store.source, demo=True)
        page = page_html(v, self.versions.history(), self.store.source, demo=True)
        self.assertLess(page.index("</h1>"), page.index("Оглавление"))
        self.assertLess(page.index("Оглавление"), page.index("<section"))
        for sec in v.report.sections:
            self.assertIn(f'<a href="#{sec.id}">{sec.title}</a>', page)
            self.assertIn(f'<section id="{sec.id}">', page)
        self.assertIn(panel, page)
        self.assertNotIn("<src", panel)
        self.assertIn("вымышлены", panel)
        self.assertIn("<strong>Расхождение не разрешено.</strong>", panel)
        self.assertIn("<h3>Сводка по работам</h3>", panel)
        table, = re.findall(r"<table>(.*?)</table>", panel, re.S)
        self.assertEqual((table.count("<tr>"), table.count("<td>")), (4, 12))
        self.assertNotIn("citation", table)
        links = re.findall(r'<a href="#([^"]+)" class="citation" data-ref="([^"]+)"[^>]*>([^<]+)</a>', panel)
        self.assertEqual(len(links), 11)
        self.assertEqual(len(set(links)), 4)
        for anchor, ref, label in links:
            self.assertEqual(label, "↗" if ref.startswith("s") else "[1]")
            self.assertEqual(page.count(f'id="{anchor}"'), 1)
        anchors = re.findall(r'data-anchor="([^"]+)"', panel)
        self.assertEqual(len(anchors), 10)
        for anchor in anchors:
            self.versions.open_source(anchor)
        self.assertIn("Ассистент", page)
        self.assertLess(page.index("Литература"), page.index("Из разговора"))
        self.assertNotRegex(re.sub("<[^>]+>", "", panel), r"\b(d\d+|s\d+\.\d+)\b")
        self.assertNotIn("Вымышленная работа для проверки", panel)

    def test_untrusted_markup_cannot_insert_html_or_load_remote_resources(self):
        attack = '</title><script>alert("x")</script><img src=x onerror=alert(1)>'
        self.store.ask(self.session, attack, [("note", attack)])
        section = Section(attack, f'<src ref="s1.1 d1">{attack}</src> '
                           '![img](https://example.org/a.png) [link](javascript:alert(1))')
        v = self.versions.save(Report(attack, (section,)), "a", attack, [])
        page = page_html(v, [v], self.store.source)
        self.assertNotRegex(page.replace(f"<script>{CITATION_JS}</script>", ""),
                            r"<(script|img|iframe)\b|href=.javascript:")
        self.assertNotRegex(v.report.render(self.store.source), r"<(script|img|iframe)\b|javascript:")
        self.assertIn("Вы", page)
        self.assertIn(f"<p>{escape(attack)}</p>", page)
        self.assertNotIn("вымышлены", page)

    def test_preview_whole_sources_once_and_keep_explicit_quotes(self):
        message = "Я" * 450
        quote = "Б" * 451
        material = "А" * 400 + "Не для краткого показа" + quote
        self.store.ask(self.session, message, [("note", material)])
        self.store.local_reply(self.session, quote)
        body = ('<src ref="s1.1 d1">Данные</src> <src ref="d1">Ещё данные</src> '
                f'<src ref="d1" q="{quote}">Цитата</src> '
                f'<src ref="s1.2" q="{quote}">Целая реплика с q</src> '
                '[Сайт](https://example.org)')
        v = self.versions.save(Report("Анализ", (Section("Метод", body),)), "x", "", [])
        self.assertNotIn("К сообщению в чате", page_html(v, [v], self.store.source))
        page = page_html(v, [v], self.store.source, chat_link=lambda ref: f"/chat?m={ref}&show=1")
        self.assertNotIn(f"весь источник — {len(material)} знаков", page)
        self.assertNotIn("А" * 400, page)
        self.assertNotIn("Не для краткого показа", page)
        self.assertIn(f"<p>{message}</p>", page)
        self.assertEqual(page.count(quote), 1)
        self.assertIn("Цитируемые места (1)", page)
        self.assertEqual(page.count("К сообщению в чате"), 2)
        self.assertIn('href="/chat?m=s1.2&amp;show=1"', page)
        self.assertNotIn("m=d1", page)
        self.assertIn('href="https://example.org" target="_blank" rel="noopener noreferrer"', page)
        self.assertEqual(self.versions.open_source(v.fragments[1])[0], material)

    def test_version_selection_and_print_actions(self):
        self.store.ask(self.session, "Тема")
        first = self.versions.save(Report("Было", ()), "a", "Начало", [], .12)
        self.versions.save(Report("Стало", ()), "b", "[sec-1] Уточнение", ["s1.1"])
        page = page_html(first, self.versions.history(), self.store.source)
        self.assertIn("<h1>Было</h1>", page)
        self.assertNotIn("<h1>Стало</h1>", page)
        self.assertIn('href="?version=1" aria-current="page"', page)
        self.assertIn('href="?version=2"', page)
        local = datetime.fromisoformat(first.created).replace(tzinfo=timezone.utc).astimezone()
        self.assertNotIn("[sec-1]", page)
        self.assertNotIn(" UTC", page)
        for text in ("Версия 1", local.strftime("%d.%m.%Y %H:%M"), "0,12 ₽", "Уточнение", "Реплик: 1",
                     "window.print()", "?version=1&amp;format=pdf", "@media print", "size:A4"):
            self.assertIn(text, page)

    def test_per_version_numbers_metadata_filenames_and_quotes(self):
        class Exchange(list):
            pass

        self.store.ask(self.session, "Сравни d1 и d2", [("a.md", "Скрытый текст работы"),
                       ("b.md", "Первый d1 пример. Второй пример."), ("notes.txt", "Файл")])
        self.store.local_reply(self.session, "В s1.1 просят сравнить d1 и d2.")
        info = {
            "d1": dict(name="a.md", url="javascript:alert(1)"),
            "d2": dict(title="Метод <B>", year=2024, authors="Ли и др.", journal="Nature",
                       doi="10.1234/567", url="https://example.org"),
            "d3": dict(name="notes.txt"),
            "s1.2": dict(role="assistant", created="2026-03-16 12:00:00"),
        }

        def source(ref):
            text, rows = self.store.source(ref)
            exchange = Exchange(rows)
            exchange.metadata = info[ref]
            return text, exchange

        self.assertEqual(reader_text("В отчёте d2", source), "В отчёте Ли и др. (2024)")
        self.assertEqual(reader_text("в материале d7", source), "в материале")
        a = Section("Данные d2", '<src ref="d2" q="Первый d1 пример">Работа d2</src> '
                    '<src ref="s1.2">См. s1.2.</src>')
        b = Section("Итог", '<src ref="d1 d3">Сравнение</src> '
                    '<src ref="d2" q="Второй пример">Повтор</src>')
        v = self.versions.save(Report("Обзор d1", (a, b)), "one", "По s1.2 и d3", ["s1.2"])
        page = page_html(v, [v], source, chat_link=lambda _: "javascript:alert(1)")
        export = v.report.render(source)
        self.assertIn("[[1]](#paper-1)", export)
        self.assertIn("[[2]](#paper-2)[[3]](#paper-3)", export)
        self.assertIn("## Литература", export)
        self.assertIn("## Из разговора", export)
        self.assertIn("Ассистент,", page)
        self.assertIn("марта,", page)
        self.assertIn("Цитируемые места (2)", page)
        self.assertNotIn('href="#paper-1"', page)
        self.assertEqual(page.count('id="paper-1"'), 1)
        for i in [1, 5]:
            self.assertIn(f'href="#quote-{i}"', page)
            self.assertIn(f'data-quote="quote-{i}"', page)
            self.assertIn(f'id="quote-{i}"', page)
            self.assertIn(f'href="#cite-{i}"', page)
        for text in [re.sub("<[^>]+>", "", page), export]:
            self.assertNotRegex(text, r"\b(d\d+|s\d+\.\d+)\b|<src|javascript:")
            self.assertNotIn("Скрытый текст работы", text)
            for label in ["Ли и др. (2024).", "Метод &lt;B&gt;", "Nature.", "a.md", "notes.txt"]:
                self.assertIn(label, text)
        for text in [page, export]:
            self.assertIn("https://doi.org/10.1234/567", text)
            self.assertNotIn("javascript:", text)
        self.assertIn('ref="d2"', v.report.render())
        second = self.versions.save(Report("Обзор", v.report.sections[::-1]), "two", "", [])
        self.assertIn('href="#quote-4" class="citation" data-ref="d2"', fragment_html(second, source))
        self.assertIn("[[3]](#paper-3)", second.report.render(source))
        self.assertEqual(reader_text("D2-рецепторы, abc_d1, [sec-1]текст"), "D2-рецепторы, abc_d1, текст")
