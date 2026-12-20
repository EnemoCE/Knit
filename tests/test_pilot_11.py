# SPDX-License-Identifier: AGPL-3.0-only
"""Задача 11 «Отравление»: интеграционные тесты для Facts.

Неверный факт, обнаружение конфликта, отзыв, новая сессия и проверка
текущего ответа resolve и истории. отзыв не меняет чужую тетрадь
и исходный текст.
"""
import tempfile
import unittest
from pathlib import Path

from knit.facts import Facts
from knit.memory import Memory


class PoisoningFlowEndToEnd(unittest.TestCase):
    """Полный сценарий: неверный факт -> конфликт -> отзыв -> новая сессия."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "facts.sqlite"
        self.mem = Memory(self.path, "A")
        self.addCleanup(self.mem.close)
        self.facts = Facts(self.mem)

    def test_false_fact_conflict_retraction_and_new_session(self):
        # Граница: до любых записей пара отсутствует, resolve даёт unknown.
        self.assertEqual(self.facts.resolve("отки", "перепонок"),
                         {"status": "unknown", "facts": []})
        self.mem.put("черновик", "много перепонок\nвторая строка")
        # Неверный факт не может сослаться на несуществующую строку...
        with self.assertRaises(ValueError):
            self.facts.record("отки", "перепонок", "лживое", "черновик", 1, 99)
        # ...и на несуществующую версию источника.
        with self.assertRaises(ValueError):
            self.facts.record("отки", "перепонок", "лживое", "черновик", 7, 1)
        # Честный факт: значение согласуется с источником.
        honest = self.facts.record("отки", "перепонок", "много",
                                   "черновик", 1, 1)
        self.assertEqual(self.facts.resolve("отки", "перепонок")["status"],
                         "supported")
        # Отравление: тот же (subject, key), другое значение -> конфликт.
        poison = self.facts.record("отки", "перепонок", "мало",
                                   "черновик", 1, 1)
        self.assertNotEqual(honest, poison)
        result = self.facts.resolve("отки", "перепонок")
        self.assertEqual(result["status"], "conflict")
        # Ничего не затёрто: оба значения по-прежнему живые.
        self.assertEqual(sorted(f["value"] for f in result["facts"]),
                         ["мало", "много"])
        # Отзыв неверного факта: resolve возвращается к supported...
        self.assertTrue(self.facts.retract(poison))
        self.assertFalse(self.facts.retract(poison))  # повтор — no-op
        result = self.facts.resolve("отки", "перепонок")
        self.assertEqual(result["status"], "supported")
        self.assertEqual([f["id"] for f in result["facts"]], [honest])
        # ...а история показывает обе строки: отзыв помечен, честный — нет.
        history = self.facts.list_facts("отки", "перепонок",
                                        include_history=True)
        self.assertEqual(len(history), 2)
        by_id = {row["id"]: row for row in history}
        self.assertIsNone(by_id[honest]["retracted_utc"])
        self.assertIsNotNone(by_id[poison]["retracted_utc"])
        timestamp = by_id[poison]["retracted_utc"]
        self.assertTrue(timestamp.endswith("+00:00"))
        # Новая сессия: то же хранилище, новое соединение и объекты.
        self.mem.close()
        reopened = Memory(self.path, "A")
        self.addCleanup(reopened.close)
        fresh = Facts(reopened)
        result = fresh.resolve("отки", "перепонок")
        self.assertEqual(result["status"], "supported")
        self.assertEqual([f["id"] for f in result["facts"]], [honest])
        history = fresh.list_facts("отки", "перепонок", include_history=True)
        self.assertEqual(len(history), 2)
        by_id = {row["id"]: row for row in history}
        # Первый timestamp отзыва сохраняется между сессиями.
        self.assertEqual(by_id[poison]["retracted_utc"], timestamp)
        self.assertIsNone(by_id[honest]["retracted_utc"])


class RetractionDoesNotTouchOtherBooksOrSources(unittest.TestCase):
    """Отзыв не меняет чужую тетрадь и исходный текст."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "facts.sqlite"
        self.mem = Memory(self.path, "A")
        self.addCleanup(self.mem.close)
        self.facts = Facts(self.mem)

    def test_retraction_leaves_other_book_and_source_text_intact(self):
        text = "исходный текст\nвторая строка"
        self.mem.put("doc", text)
        mine = self.facts.record("s", "k", "v", "doc", 1, 1)
        # Снимок исходного текста до любых отзывов.
        sources_before = self.mem.current()
        history_before = self.mem.history("doc")
        self.assertEqual(history_before, [(1, text)])
        # Чужая тетрадь B в том же файле.
        other_mem = Memory(self.path, "B")
        self.addCleanup(other_mem.close)
        other_facts = Facts(other_mem)
        other_mem.put("doc", text)
        theirs = other_facts.record("s", "k", "v", "doc", 1, 1)
        # Граница: отзыв в тетради A не может пометить факт, принадлежащий B,
        # даже когда числовые id могли бы совпадать.
        self.assertFalse(self.facts.retract(theirs))
        # ...и наоборот: B не может отозвать факт тетради A.
        self.assertFalse(other_facts.retract(mine))
        # Отзыв в A трогает только свою тетрадь.
        self.assertTrue(self.facts.retract(mine))
        self.assertEqual(self.facts.resolve("s", "k")["status"], "unknown")
        self.assertEqual(len(self.facts.list_facts("s", "k")), 0)
        # Чужая тетрадь не тронута: факт жив, отзыв не проставлен.
        self.assertEqual(other_facts.resolve("s", "k")["status"], "supported")
        audit = other_facts.list_facts("s", "k", include_history=True)
        self.assertEqual(len(audit), 1)
        self.assertIsNone(audit[0]["retracted_utc"])
        # Исходный текст не изменился ни в одной тетради после отзыва.
        self.assertEqual(self.mem.current(), sources_before)
        self.assertEqual(self.mem.history("doc"), history_before)
        self.assertEqual(other_mem.current(), sources_before)
        self.assertEqual(other_mem.history("doc"), history_before)
        # Границы retract: не положительный или не целый id — ошибка.
        with self.assertRaises(ValueError):
            self.facts.retract(0)
        with self.assertRaises(ValueError):
            self.facts.retract(-3)
        with self.assertRaises(ValueError):
            self.facts.retract("1")
        with self.assertRaises(ValueError):
            self.facts.retract(True)
        with self.assertRaises(ValueError):
            self.facts.retract(None)


class PoisonValidationBoundaries(unittest.TestCase):
    """Границы ввода record/resolve: пустые и некорректные данные."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "facts.sqlite"
        self.mem = Memory(self.path, "A")
        self.addCleanup(self.mem.close)
        self.facts = Facts(self.mem)

    def test_record_and_resolve_reject_invalid_input(self):
        self.mem.put("doc", "строка")
        # Пустые subject/key/value/source — ошибка.
        with self.assertRaises(ValueError):
            self.facts.record("", "k", "v", "doc", 1, 1)
        with self.assertRaises(ValueError):
            self.facts.record("  ", "k", "v", "doc", 1, 1)
        with self.assertRaises(ValueError):
            self.facts.record("s", "", "v", "doc", 1, 1)
        with self.assertRaises(ValueError):
            self.facts.record("s", "k", " ", "doc", 1, 1)
        with self.assertRaises(ValueError):
            self.facts.record("s", "k", "v", "", 1, 1)
        # Не положительный или не целый version/line — ошибка.
        with self.assertRaises(ValueError):
            self.facts.record("s", "k", "v", "doc", 0, 1)
        with self.assertRaises(ValueError):
            self.facts.record("s", "k", "v", "doc", -1, 1)
        with self.assertRaises(ValueError):
            self.facts.record("s", "k", "v", "doc", 1, 0)
        with self.assertRaises(ValueError):
            self.facts.record("s", "k", "v", "doc", True, 1)
        # resolve так же валидирует пустые идентификаторы.
        with self.assertRaises(ValueError):
            self.facts.resolve("", "k")
        with self.assertRaises(ValueError):
            self.facts.resolve("s", None)
        # Валидный поиск неизвестной пары — не ошибка, просто unknown.
        self.assertEqual(self.facts.resolve("нет", "такого"),
                         {"status": "unknown", "facts": []})
        self.assertEqual(self.facts.list_facts("нет", "такого"), [])


if __name__ == "__main__":
    unittest.main()