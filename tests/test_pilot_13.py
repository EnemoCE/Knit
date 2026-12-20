# SPDX-License-Identifier: AGPL-3.0-only
"""Задача 13 «Трассы»: JSONL-хранилище метаданных прогонов агента.

traces.append(path, report) пишет один прогон одной JSON-строкой,
сохраняя только trace_id, статус, события (с usage), elapsed_ms и
идентификаторы цитат (source/version/line) — без текстов цитат,
вопросов и ключей. traces.replay(path, trace_id) возвращает запись
без сетевых вызовов. Ниже также проверка опционального --trace-file
CLI knit.agent (тесты CLI пропускаются без mcp).
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from knit import traces
from knit.memory import Memory

try:
    import httpx  # noqa: F401
    import mcp  # noqa: F401
except ModuleNotFoundError:
    agent = None
else:
    from knit import agent


def report(trace_id="a1", **extra):
    """Отчёт в форме, которую строит main() агента."""
    base = dict(trace_id=trace_id, status="found", elapsed_ms=12,
                events=[{"tool": "search", "step": 1},
                        {"model": "test",
                         "usage": {"prompt_tokens": 5,
                                   "completion_tokens": 2,
                                   "total_tokens": 7}}],
                citations=[{"source": "doc", "version": 1, "line": 3,
                           "quote": "ОТКИ ИМЕЮТ МНОГО ПЕРЕПОНОК",
                           "matches": 2}])
    base.update(extra)
    return base


class TraceStoreRoundTrip(unittest.TestCase):
    """append/replay по JSONL: метаданные сохраняются, контент — нет."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "traces.jsonl"

    def test_stored_record_keeps_metadata_and_drops_content(self):
        data = report(api_key="sk-42", question="СЕКРЕТНЫЙ ВОПРОС")
        data["events"][0]["question"] = "СЕКРЕТНЫЙ ВОПРОС"
        data["events"][1]["api_key"] = "sk-42"
        traces.append(self.path, data)

        record = traces.replay(self.path, "a1")
        self.assertEqual(record["trace_id"], "a1")
        self.assertEqual(record["status"], "found")
        self.assertEqual(record["elapsed_ms"], 12)
        # События и usage дошли, контент вычищен.
        self.assertEqual(record["events"][0], {"tool": "search", "step": 1})
        self.assertEqual(record["events"][1]["usage"]["total_tokens"], 7)
        self.assertNotIn("api_key", record["events"][1])
        # Цитаты сохранены только идентификаторами.
        self.assertEqual(record["citation_ids"],
                         [{"source": "doc", "version": 1, "line": 3}])
        # Ни текст цитаты, ни вопрос, ни ключ не попали на диск.
        raw = self.path.read_text(encoding="utf-8")
        for forbidden in ("ОТКИ ИМЕЮТ МНОГО ПЕРЕПОНОК",
                          "СЕКРЕТНЫЙ ВОПРОС", "sk-42",
                          "api_key", "question", "quote"):
            self.assertNotIn(forbidden, raw)

    def test_append_writes_one_jsonl_line_per_report(self):
        traces.append(self.path, report("a1"))
        traces.append(self.path, report("b2", status="timeout", elapsed_ms=99))
        lines = self.path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual([json.loads(line)["trace_id"] for line in lines],
                         ["a1", "b2"])
        # Replay выбирает запись по trace_id и не делает сети.
        self.assertEqual(traces.replay(self.path, "a1")["status"], "found")
        self.assertEqual(traces.replay(self.path, "b2")["status"], "timeout")
        self.assertEqual(traces.replay(self.path, "b2")["elapsed_ms"], 99)
        self.assertIsNone(traces.replay(self.path, "нет-такого"))


class TraceStoreErrors(unittest.TestCase):
    """Границы: некорректные идентификаторы и отсутствующие файлы."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "traces.jsonl"

    def test_append_rejects_reports_without_valid_trace_id(self):
        for bad in (report(trace_id=""), report(trace_id="   "),
                    report(trace_id=None), report(trace_id=42)):
            with self.assertRaises(ValueError):
                traces.append(self.path, bad)
        with self.assertRaises(ValueError):
            traces.append(self.path, ["не", "отчёт"])
        # Неверный отчёт не должен создавать файл.
        self.assertFalse(self.path.exists())

    def test_replay_boundaries(self):
        # Пустой файл и неизвестный trace_id — это None, не ошибка.
        self.path.touch()
        self.assertIsNone(traces.replay(self.path, "a1"))
        traces.append(self.path, report("a1"))
        self.assertIsNone(traces.replay(self.path, "zzz"))
        # Пустой или некорректный trace_id — ошибка ввода.
        for bad in ("", "   ", None, 7):
            with self.assertRaises(ValueError):
                traces.replay(self.path, bad)
        # Нет файла — FileNotFoundError.
        missing = self.path.parent / "no-such.jsonl"
        with self.assertRaises(FileNotFoundError):
            traces.replay(missing, "a1")


@unittest.skipIf(agent is None, "Install requirements-agent.txt")
class AgentTraceFileCLI(unittest.TestCase):
    """Флаг --trace-file CLI пишет воспроизводимую запись."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "note.sqlite"
        memory = Memory(self.db, "A")
        memory.put("doc", "Отки имеют много перепонок")
        memory.close()
        self.trace_file = Path(tmp.name) / "traces.jsonl"

    def run_cli(self, *extra):
        old = sys.argv
        sys.argv = ["knit.agent", "Кто такие отки?", "--db", str(self.db),
                    "--book", "A", *extra]
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = agent.main()
        finally:
            sys.argv = old
        return code, out.getvalue()

    def test_trace_file_flag_records_the_run(self):
        code, stdout = self.run_cli("--trace-file", str(self.trace_file))
        self.assertEqual(code, 0)
        self.assertTrue(self.trace_file.is_file())
        lines = self.trace_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        stored = json.loads(lines[0])
        self.assertEqual(stored["status"], "candidates")
        self.assertTrue(stored["trace_id"])
        self.assertEqual(stored["citation_ids"],
                         [{"source": "doc", "version": 1, "line": 1}])
        # Запись воспроизводится без сети и совпадает с stdout-отчётом.
        self.assertEqual(traces.replay(self.trace_file, stored["trace_id"]),
                         stored)
        self.assertEqual(json.loads(stdout)["trace_id"], stored["trace_id"])
        # Текст цитаты на диск не попал.
        self.assertNotIn("Отки имеют много перепонок",
                         self.trace_file.read_text(encoding="utf-8"))

    def test_without_trace_file_nothing_is_written(self):
        code, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertFalse(self.trace_file.exists())


if __name__ == "__main__":
    unittest.main()