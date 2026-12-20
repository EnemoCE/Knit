# SPDX-License-Identifier: AGPL-3.0-only
"""Задача 12 «Интеграция»: inspect_fact связывает слой фактов и сырые цитаты.

inspect_fact(memory, subject, key) возвращает состояние Facts.resolve
(status/facts), явный флаг конфликта и поле evidence из
answer(memory, subject, mode="system"). Активные факты и сырые цитаты
разведены, конфликт показан явно. Ниже также проверка совместной работы
обоих bench.
"""
import tempfile
import unittest
from pathlib import Path

from knit.bench import run
from knit.facts import Facts
from knit.memory import Memory
from knit.notebook import inspect_fact


class InspectFactIntegration(unittest.TestCase):
    """Полный сценарий: unknown -> supported -> конфликт -> отзыв."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "facts.sqlite"
        self.mem = Memory(self.path, "A")
        self.addCleanup(self.mem.close)
        self.facts = Facts(self.mem)

    def test_inspect_fact_separates_active_facts_from_raw_quotes(self):
        # Граница: до любых записей пара неизвестна, сырых цитат нет.
        result = inspect_fact(self.mem, "отки", "перепонок")
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["conflict"])
        self.assertEqual(result["facts"], [])
        self.assertEqual(result["evidence"]["status"], "insufficient_evidence")
        self.assertEqual(result["evidence"]["citations"], [])
        self.assertEqual(result["evidence"]["answer"], "Недостаточно данных.")

        self.mem.put("черновик",
                     "отки имеют много перепонок\nу отки мало перепонок")
        honest = self.facts.record("отки", "перепонок", "много",
                                   "черновик", 1, 1)
        result = inspect_fact(self.mem, "отки", "перепонок")
        self.assertEqual(result["status"], "supported")
        self.assertFalse(result["conflict"])
        self.assertEqual([f["id"] for f in result["facts"]], [honest])
        # Сырые цитаты лежат в evidence, активные факты — в facts:
        # слои раздельны и не подменяют друг друга.
        self.assertEqual(result["evidence"]["status"], "found")
        self.assertEqual([c["quote"] for c in result["evidence"]["citations"]],
                         ["отки имеют много перепонок",
                          "у отки мало перепонок"])
        fact = result["facts"][0]
        self.assertEqual((fact["value"], fact["source"],
                          fact["version"], fact["line"]),
                         ("много", "черновик", 1, 1))

        # Конфликт показан явно: второе живое значение поднимает флаг.
        poison = self.facts.record("отки", "перепонок", "мало",
                                   "черновик", 1, 2)
        result = inspect_fact(self.mem, "отки", "перепонок")
        self.assertEqual(result["status"], "conflict")
        self.assertTrue(result["conflict"])
        self.assertEqual(sorted(f["value"] for f in result["facts"]),
                         ["мало", "много"])
        # Сырые цитаты от слоя фактов не зависят: те же две строки.
        self.assertEqual([c["quote"] for c in result["evidence"]["citations"]],
                         ["отки имеют много перепонок",
                          "у отки мало перепонок"])

        # Отзыв обоих живых фактов: active-слой пустеет до unknown,
        # сырые цитаты из источников остаются нетронутыми.
        self.assertTrue(self.facts.retract(honest))
        self.assertTrue(self.facts.retract(poison))
        result = inspect_fact(self.mem, "отки", "перепонок")
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["conflict"])
        self.assertEqual(result["facts"], [])
        self.assertEqual(result["evidence"]["status"], "found")
        self.assertEqual(len(result["evidence"]["citations"]), 2)


class InspectFactValidationAndIsolation(unittest.TestCase):
    """Границы ввода и изоляция тетрадей."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "facts.sqlite"
        self.mem = Memory(self.path, "A")
        self.addCleanup(self.mem.close)
        self.facts = Facts(self.mem)

    def test_empty_identifiers_raise_valueerror(self):
        self.mem.put("doc", "строка про отки")
        # Пустые или некорректные subject/key — ошибка, как у resolve.
        with self.assertRaises(ValueError):
            inspect_fact(self.mem, "", "k")
        with self.assertRaises(ValueError):
            inspect_fact(self.mem, "   ", "k")
        with self.assertRaises(ValueError):
            inspect_fact(self.mem, "s", "")
        with self.assertRaises(ValueError):
            inspect_fact(self.mem, "s", "  ")
        with self.assertRaises(ValueError):
            inspect_fact(self.mem, None, "k")
        with self.assertRaises(ValueError):
            inspect_fact(self.mem, "s", None)
        # Валидный поиск неизвестной пары — не ошибка, просто unknown.
        result = inspect_fact(self.mem, "нет", "такого")
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["conflict"])
        self.assertEqual(result["facts"], [])
        self.assertEqual(result["evidence"]["status"], "insufficient_evidence")

    def test_facts_and_quotes_do_not_leak_between_books(self):
        self.mem.put("doc", "отки имеют много перепонок")
        self.facts.record("отки", "перепонок", "много", "doc", 1, 1)
        other_mem = Memory(self.path, "B")
        self.addCleanup(other_mem.close)
        # Чужая тетрадь B: ни активных фактов, ни цитат из тетради A.
        result = inspect_fact(other_mem, "отки", "перепонок")
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["conflict"])
        self.assertEqual(result["facts"], [])
        self.assertEqual(result["evidence"]["status"],
                         "insufficient_evidence")
        # Своя тетрадь A видит и факт, и сырую цитату.
        result = inspect_fact(self.mem, "отки", "перепонок")
        self.assertEqual(result["status"], "supported")
        self.assertEqual(len(result["facts"]), 1)
        self.assertEqual(result["evidence"]["status"], "found")
        self.assertEqual(result["evidence"]["citations"][0]["quote"],
                         "отки имеют много перепонок")


class BothBenchesStayHealthy(unittest.TestCase):
    """Совместная работа: оба bench проходят рядом со слоем фактов."""

    def test_baseline_and_system_benches_stay_healthy(self):
        for mode in ("baseline", "system"):
            with self.subTest(mode=mode):
                report = run(mode)
                self.assertEqual(report["mode"], mode)
                self.assertEqual(report["provider_cost_usd"], 0)
                self.assertTrue(report["turns"])
                # ровно шесть dev-цепочек в режиме этого прогона
                self.assertEqual(len(report["scenarios"]), 6)
                for entry in report["scenarios"]:
                    self.assertEqual(entry["mode"], mode)
                    self.assertEqual(entry["checks"]["accuracy"], 1.0)
                    self.assertTrue(entry["results"])

    def test_inspect_fact_interops_with_a_played_notebook(self):
        # Совместная работа: воспроизведение сценария и inspect_fact над
        # той же памятью не мешают друг другу.
        mem = Memory(":memory:", "dev")
        self.addCleanup(mem.close)
        facts = Facts(mem)
        mem.put("заметка", "кот видит мышь")
        fact_id = facts.record("кот", "видит", "мышь", "заметка", 1, 1)
        result = inspect_fact(mem, "кот", "видит")
        self.assertEqual(result["status"], "supported")
        self.assertFalse(result["conflict"])
        self.assertEqual([f["id"] for f in result["facts"]], [fact_id])
        self.assertEqual(result["evidence"]["status"], "found")
        self.assertEqual(result["evidence"]["citations"][0]["quote"],
                         "кот видит мышь")
        # После отзыва факта active-слой пустеет, цитата остаётся.
        self.assertTrue(facts.retract(fact_id))
        result = inspect_fact(mem, "кот", "видит")
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["facts"], [])
        self.assertEqual(len(result["evidence"]["citations"]), 1)


if __name__ == "__main__":
    unittest.main()