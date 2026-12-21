# SPDX-License-Identifier: AGPL-3.0-only
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import re
import unittest

from knit.report.render import fragment_html, page_html
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions


class Render(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.session = self.store.new_session()
        self.versions = Versions(self.store)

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
        self.assertEqual(len(set(links)), 10)
        for anchor, ref, label in links:
            self.assertEqual(label, "↗ " + ref.removeprefix("s").replace(".", "·"))
            self.assertEqual(page.count(f'id="{anchor}"'), 1)
            text, _ = self.versions.open_source(anchor)
            self.assertIn(f"<p>{escape(text)}</p>", page)
        self.assertIn("· Ассистент", page)
        self.assertIn("· Материал", page)

    def test_untrusted_markup_cannot_insert_html_or_load_remote_resources(self):
        attack = '</title><script>alert("x")</script><img src=x onerror=alert(1)>'
        self.store.ask(self.session, attack, [("note", attack)])
        section = Section(attack, f'<src ref="s1.1 d1">{attack}</src> '
                           '![img](https://example.org/a.png) [link](javascript:alert(1))')
        v = self.versions.save(Report(attack, (section,)), "a", attack, [])
        page = page_html(v, [v], self.store.source)
        self.assertNotRegex(page, r"<(script|img|iframe)\b|href=.javascript:")
        self.assertIn("· Пользователь", page)
        self.assertEqual(page.count(f"<p>{escape(attack)}</p>"), 2)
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
        self.assertEqual(page.count(f"весь источник — {len(material)} знаков"), 1)
        self.assertEqual(page.count("<p>" + "А" * 400 + "…</p>"), 1)
        self.assertNotIn("Не для краткого показа", page)
        self.assertIn(f"<p>{message}</p>", page)
        self.assertEqual(page.count(f"<p>{quote}</p>"), 2)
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
        for text in ("Версия 1", local.strftime("%d.%m.%Y %H:%M"), "0,12 ₽", "Уточнение", "s1.1",
                     "window.print()", "?version=1&amp;format=pdf", "@media print", "size:A4"):
            self.assertIn(text, page)
