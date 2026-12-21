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
        self.assertEqual((v.cost_rub, v.elapsed_ms, v.triggers), (0.3, 12, ("s1.1",)))
        self.store.texts["s1.2"] += "!"
        with self.assertRaisesRegex(ValueError, "не совпадает"):
            self.v.open_source(f)

    def test_invalid_markup(self):
        cases = [
            ('<src ref="s2.1">Да</src>', "не существует"),
            ('<src ref="s1.1" q="когда">Да</src>', "не найдена"),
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
        self.assertIn(table + "\n\n[↗](#message-1)", human)
        self.assertIn("[[1]](#paper-1)", human)
        self.assertEqual([f.text for f in fragments],
                         [self.store.texts["s1.2"], self.store.texts["d1"]])
        self.assertEqual(self.v.open_source(fragments[1]), ("Данные таблицы", self.store.exchange))

    def test_escape(self):
        raw = '<src ref="s1.1">Да</src> <SRC> < 2'
        safe = escape_source(raw)
        self.assertEqual(safe, '&lt;src ref="s1.1">Да&lt;/src> &lt;SRC> < 2')
        self.assertEqual(parse(safe, self.store.source), (safe.replace("s1.1", "сообщение"), ()))

    def test_editor_probe(self):
        path = Path(__file__).resolve().parents[1] / "eval/dialogs/editor-probe.json"
        fixture = json.loads(path.read_text(encoding="utf-8"))
        report = Report.from_editor(fixture["report"])
        self.assertEqual(report.render(), fixture["report"])
        self.store.texts = {ref: exchange.split("ассистент]\n")[1]
                            for ref, exchange in fixture["sources"].items()}
        human = report.render(self.store.source)
        self.assertNotIn("<src", human)
        self.assertNotIn("sec-", human)
        self.assertIn("## Что уже известно", human)
        self.assertIn("[↗](#message-1)", human)
        self.assertIn("[↗](#message-2)", human)
        del self.store.texts["s1.2"]
        with self.assertRaisesRegex(ValueError, "s1.2"):
            report.render(self.store.source)

    def test_retry_after_new_version_and_conflict(self):
        self.assertIsNone(self.v.get())
        first = self.v.save(self.report, "one", "создан", ["s1.1"], base=0)
        second = self.v.save(first.report, "two", "сверено", ["s1.2"], base=1)
        writes = self.db.total_changes
        retry = self.v.save(self.report, "one", "создан", ["s1.1"], base=0)
        self.assertEqual(retry, first)
        self.assertEqual(writes, self.db.total_changes)
        with self.assertRaisesRegex(ValueError, "ID операции"):
            self.v.save(Report("Другой", ()), "one", "создан", ["s1.1"], base=0)
        with self.assertRaisesRegex(ValueError, "Конфликт версий"):
            self.v.save(first.report, "late", "правка", ["s1.2"], base=1)
        self.assertEqual(self.v.get(), second)
        self.assertEqual(self.v.history(), [first, second])

    def test_atomic_rollback_on_second_fragment(self):
        first = self.v.save(self.report, "one", "создан", ["s1.1"])
        self.db.execute("""
            CREATE TRIGGER fail_second BEFORE INSERT ON report_fragments
            WHEN NEW.ordinal=1 BEGIN SELECT RAISE(ABORT, 'second fragment'); END
        """)
        updated = Report("Опыт", (*first.report.sections, self.section))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "second fragment"):
            self.v.save(updated, "two", "правка", ["s1.2"])
        self.assertEqual(self.v.history(), [first])
        self.assertEqual(self.db.execute("SELECT count(*) FROM report_fragments").fetchone()[0], 1)
        self.db.execute("DROP TRIGGER fail_second")
        second = self.v.save(updated, "two", "правка", ["s1.2"])
        self.assertEqual((second.number, second.report.sections[1].id), (2, "sec-2"))

    def test_ids_and_diff(self):
        first = self.v.save(Report("Опыт", (self.section, self.section)), "1", "два", [])
        a, b = first.report.sections
        edit = Section("Правка", "Без ссылки", a.id)
        self.v.save(Report("Опыт", (edit,)), "2", "удалён второй", [])
        v = Versions(self.store)
        third = v.save(Report("Опыт", (edit, self.section)), "3", "добавлен", [])
        self.assertEqual(third.report.sections[1].id, "sec-3")
        self.assertEqual(v.diff(1, 2), {a.id: ((0, a), (0, edit)), b.id: ((1, b), None)})
        self.assertEqual(v.diff(2, 3), {"sec-3": (None, (1, third.report.sections[1]))})
        self.assertEqual(v.get(1), first)
        for sections in ((b,), (a, a), (Section("Подмена", "текст", "sec-4"),)):
            with self.assertRaisesRegex(ValueError, "раздел"):
                v.save(Report("Опыт", sections), "4", "ошибка", [])
        self.assertEqual(v.get(), third)

    def test_books_and_missing_triggers(self):
        self.v.save(self.report, "one", "создан", ["s1.1"])
        other = Journal(self.db, "b")
        other.texts.pop("s1.2")
        v = Versions(other)
        self.assertIsNone(v.get())
        with self.assertRaisesRegex(ValueError, "не существует"):
            v.open_source("#s1.2:7:11")
        with self.assertRaisesRegex(ValueError, "s1.2"):
            v.save(self.report, "one", "создан", ["s1.1"])
        with self.assertRaisesRegex(ValueError, "s1.2"):
            v.save(Report("Тема", ()), "one", "создан", ["s1.2"])
        self.assertEqual(v.save(Report("Тема", ()), "one", "создан", ["s1.1"]).number, 1)

    def test_two_quotes_from_same_message(self):
        body = self.section.body + ' <src ref="s1.2" q="412">Участников 412.</src>'
        saved = self.v.save(Report("Опыт", (Section("Итог", body),)), "one", "создан", [])
        first, second = saved.fragments
        self.assertNotEqual(first.anchor(), second.anchor())
        self.assertEqual(self.v.open_source(second)[0], "412")
        self.assertEqual(saved.report.render(self.store.source).count("[↗](#message-1)"), 2)
