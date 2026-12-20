# SPDX-License-Identifier: AGPL-3.0-only
"""Задача 15 «Дашборд»: knit.dashboard — статический HTML по JSONL-трассам.

Проверяются пустой и непустой ввод: явное «нет данных» на пустом
файле, количество запросов, ошибки по статусам, перцентили p50/p95,
суммарный usage, таблица trace_id, экранирование HTML и ошибки на
испорченной строке.
"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from knit import dashboard


class DashboardEmptyInput(unittest.TestCase):
    """Пустой ввод: ноль запросов и явное «нет данных» везде."""

    def test_empty_file_renders_explicit_no_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "traces.jsonl"
            path.write_text("", encoding="utf-8")
            records = dashboard.read_records(path)
            self.assertEqual(records, [])
            page = dashboard.render_html(records)
        self.assertIn("Всего запросов: 0", page)
        self.assertIn("Ошибок нет", page)
        self.assertIn("Время отклика: нет данных", page)
        self.assertIn("usage: нет данных", page)
        self.assertIn("трасс нет", page)
        # Нечего показывать — ни одной таблицы.
        self.assertNotIn("<table", page)
        self.assertIn("<!DOCTYPE html>", page)


class DashboardRecords(unittest.TestCase):
    """Непустой ввод: счётчики, перцентили, usage, экранирование, ошибки."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "traces.jsonl"

    def write(self, records=(), raw_lines=()):
        """Записать JSONL-файл: dict-записи плюс готовые строки."""
        lines = [json.dumps(record, ensure_ascii=False) for record in records]
        lines.extend(raw_lines)
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.path

    def test_counts_percentiles_usage_and_escaping(self):
        self.write(records=[
            {"trace_id": "t1", "status": "found", "elapsed_ms": 10,
             "usage": {"prompt_tokens": 5}},
            {"trace_id": "<script>alert(1)</script>", "status": "timeout",
             "elapsed_ms": 30, "usage": {"completion_tokens": 7}},
            {"trace_id": "t3", "status": "transport_error",
             "elapsed_ms": None, "usage": {"prompt_tokens": 3}},
            {"trace_id": "t4", "status": "found", "elapsed_ms": 20},
        ])
        records = dashboard.read_records(self.path)
        self.assertEqual(len(records), 4)
        page = dashboard.render_html(records)
        # Количество запросов.
        self.assertIn("Всего запросов: 4", page)
        # Ошибки по статусам: успешные статусы не показываются.
        self.assertIn("<tr><td>timeout</td><td>1</td></tr>", page)
        self.assertIn("<tr><td>transport_error</td><td>1</td></tr>", page)
        self.assertNotIn("<td>found</td>", page)
        # Перцентили: значения 10/20/30, nearest-rank -> p50=20, p95=30.
        self.assertIn("p50: 20 мс, p95: 30 мс (измерений: 3)", page)
        # Usage суммируется по числовым полям.
        self.assertIn("<tr><td>prompt_tokens</td><td>8</td></tr>", page)
        self.assertIn("<tr><td>completion_tokens</td><td>7</td></tr>", page)
        # Экранирование: trace_id со скриптом не становится разметкой.
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertNotIn("<script>", page)
        # Таблица trace_id содержит идентификаторы.
        for trace_id in ("t1", "t3", "t4"):
            self.assertIn(f"<td>{trace_id}</td>", page)

    def test_malformed_line_and_missing_file_are_errors(self):
        # Граница: битая строка даёт ValueError с номером строки.
        self.write(raw_lines=["{not json"])
        with self.assertRaises(ValueError) as ctx:
            dashboard.read_records(self.path)
        self.assertIn("строка 1", str(ctx.exception))
        # Валидный JSON, но не объект, — тоже ошибка.
        self.write(raw_lines=["null"])
        with self.assertRaises(ValueError):
            dashboard.read_records(self.path)
        # Отсутствующий файл — OSError (CLI превратит её в ошибку входа).
        with self.assertRaises(OSError):
            dashboard.read_records(self.path.parent / "нет-файла.jsonl")

    def test_bool_elapsed_is_not_a_measurement(self):
        # Граница: True — не измерение времени; 0 — измерение.
        self.write(records=[
            {"trace_id": "b1", "status": "found", "elapsed_ms": True},
            {"trace_id": "b2", "status": "ok", "elapsed_ms": 0},
        ])
        records = dashboard.read_records(self.path)
        self.assertEqual(dashboard.latencies(records), [0.0])
        page = dashboard.render_html(records)
        self.assertIn("p50: 0 мс, p95: 0 мс (измерений: 1)", page)
        # Статус вне успешного множества считается ошибкой.
        self.assertIn("<tr><td>ok</td><td>1</td></tr>", page)

    def test_main_writes_html_to_stdout(self):
        # CLI-точка входа python -m knit.dashboard PATH.
        self.write(records=[{"trace_id": "t1", "status": "found",
                             "elapsed_ms": 5}])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = dashboard.main([str(self.path)])
        self.assertEqual(code, 0)
        page = out.getvalue()
        self.assertIn("<!DOCTYPE html>", page)
        self.assertIn("Всего запросов: 1", page)
        # Пустой ввод через CLI тоже даёт явное «нет данных».
        empty = self.path.parent / "empty.jsonl"
        empty.write_text("", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            dashboard.main([str(empty)])
        self.assertIn("Всего запросов: 0", out.getvalue())
        self.assertIn("трасс нет", out.getvalue())


if __name__ == "__main__":
    unittest.main()