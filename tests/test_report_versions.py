# SPDX-License-Identifier: AGPL-3.0-only
import hashlib
import json
import sqlite3
import unittest
from pathlib import Path

from knit.report.markup import escape_source, parse
from knit.report.versions import Report, Section, Versions


class Journal:
    """Same source contract as T1, without importing the chat branch."""
    def __init__(self, db, book="a"):
        self.db, self.book = db, book
        self.exchange = [("s1.1", "user", "Что получено?"),
                         ("s1.2", "assistant", "Итог — разница 2 %, выборка 412.")]
        self.texts = {ref: text for ref, _, text in self.exchange}
        self.texts["d1"] = "Данные таблицы"

    def source(self, ref):
        if ref not in self.texts:
            raise ValueError(f"Источник {ref} не существует")
        return self.texts[ref], self.exchange


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.store = Journal(self.db)
        self.v = Versions(self.store)
        self.section = Section("Итог", '<src ref="s1.2" q="разница 2 %">Разница 2 %.</src>')
        self.report = Report("Опыт", (self.section,))

    def test_fragment_and_open(self):
        v = self.v.save(self.report, "op", "начало", ["s1.1"], 0.3, 12)
        f, = v.fragments
        text = self.store.texts["s1.2"]
        self.assertEqual((f.offset, f.length, f.text), (7, 11, "разница 2 %"))
        self.assertEqual(f.checksum, hashlib.sha256(text.encode()).hexdigest())
        self.assertEqual(self.v.open_source(f), (f.text, self.store.exchange))
        self.assertEqual(self.v.open_source("s1.2"), (text, self.store.exchange))
        self.assertEqual(self.v.open_source("#s1.2:7:11"), self.v.open_source(f))
        self.assertEqual((v.cost, v.elapsed_ms, v.triggers), (0.3, 12, ("s1.1",)))
        self.store.texts["s1.2"] += "!"
        with self.assertRaisesRegex(ValueError, "не совпадает"):
            self.v.open_source(f)

    def test_invalid_markup(self):
        cases = [
            ('<src ref="s2.1">Да</src>', "не существует"),
            ('<src ref="s1.1" q="что">Да</src>', "не найдена"),
            ('<src ref="s1.1 d1" q="Что">Да</src>', "одного адреса"),
            ('<src ref="s1.1"><src ref="d1">Да</src></src>', "Вложенный"),
            ('<src ref="s1.1">Да', "Незакрытый"),
            ('<src ref="s1.1"></src>', "Пустой"),
            ('<src ref="s1.1"> …?! — . </src>', "препинания"),
            ('<src ref="s1.1" q="">Да</src>', "пустой"),
            ('<src>Да</src>', "адрес"),
            ('<src ref="d1" ref="s1.1">Да</src>', "Повтор"),
            ('<src ref="s0.1">Да</src>', "Неверный адрес"),
            ('Да</src>', "Лишний"),
            ('<src ref="d1"', "незакрытый"),
        ]
        for body, error in cases:
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, error):
                parse(body, self.store.source)

    def test_table(self):
        table = "| Сон |\n|---|\n| 10 минут |"
        body = f'<src ref="s1.2 d1">\n{table}\n</src>'
        human, fragments = parse(body, self.store.source)
        self.assertIn(table + "\n\n[↗ 1·2]", human)
        self.assertIn("[↗ d1]", human)
        self.assertEqual([f.text for f in fragments],
                         [self.store.texts["s1.2"], self.store.texts["d1"]])
        self.assertEqual(self.v.open_source(fragments[1]), ("Данные таблицы", self.store.exchange))

    def test_escape(self):
        raw = '<src ref="s1.1">Да</src> <SRC> < 2'
        safe = escape_source(raw)
        self.assertEqual(safe, '&lt;src ref="s1.1">Да&lt;/src> &lt;SRC> < 2')
        self.assertEqual(parse(safe, self.store.source), (safe, ()))
