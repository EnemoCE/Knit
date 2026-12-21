# SPDX-License-Identifier: AGPL-3.0-only
import csv
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bench.limits import Budget, StopRun, spent, unknown_reserve


class BudgetTest(unittest.TestCase):
    def test_refuse_unpriced_calls_and_reserve(self):
        with closing(sqlite3.connect(":memory:")) as db, patch.dict(
                "os.environ", {"KNIT_MODEL": "mimo-v2.6-pro"}, clear=True):
            db.execute("CREATE TABLE model_calls(cost_rub REAL, request TEXT, max_tokens INTEGER, error TEXT)")
            budget = Budget(db, 300)
            budget([], {})
            db.execute("INSERT INTO model_calls(cost_rub) VALUES (290)")
            with self.assertRaises(StopRun):
                budget([], {})
            db.execute("INSERT INTO model_calls(cost_rub) VALUES (NULL)")
            with self.assertRaises(StopRun):
                unknown_reserve(db)


class CalibrationTest(unittest.IsolatedAsyncioTestCase):
    def test_reader_citations_preserve_receptor_names(self):
        from bench.export import reader_text
        url = "https://europepmc.org/article/MED/123"
        self.assertEqual(reader_text("D2 · d2 [d2] s1.4 d9", {"2": url}),
                         f"D2 · [[2]]({url}) [[2]]({url}) чат 1, реплика 4 [источник не найден]")

    async def test_resume_and_session_boundary(self):
        from bench import calibrate as c
        from knit.report.store import Store

        class Model:
            model_name = "mimo-v2.6-pro"
            temperature = 1
            extra_body = {"max_tokens": 131072}
            requests = []

            async def astream(self, messages, **params):
                self.requests.append(messages)
                yield SimpleNamespace(text="Ответ" if params else "Вопрос",
                                      response_metadata={"finish_reason": "stop",
                                          "raw_usage": {"prompt_tokens": 12, "completion_tokens": 4,
                                                        "cost": 0.1}})

        class Counter:
            def encode(self, text, **kwargs):
                return SimpleNamespace(ids=text.split())

        old = Path.cwd()
        with tempfile.TemporaryDirectory() as root:
            import os
            args = SimpleNamespace(plan=old/"eval/dialogs/agendas/reward-long.json",
                                   exchanges=10, max_rub=Decimal(300))
            try:
                os.chdir(root)
                model = Model()
                with patch.object(c, "checks", return_value=(Decimal(1), Decimal(0))), patch.object(
                        c, "model_client", return_value=model), patch.object(
                        c, "tokenizer", return_value=Counter()), patch.dict(
                        "os.environ", {"KNIT_MODEL": model.model_name, "KNIT_ALLOW_REMOTE": "1"}):
                    await c.run(args)
                    args.exchanges = 11
                    gap = Path("runs/calibration/reward-long/missing-calls.json")
                    gap.write_text(json.dumps([dict(reserve_rub=299, reason="SQLite")]))
                    with self.assertRaises(StopRun):
                        await c.run(args)
                    self.assertEqual(len(model.requests),20)
                    gap.write_text(json.dumps([dict(reserve_rub=25, reason="SQLite")]))
                    await c.run(args)
                    await c.run(args)
                self.assertEqual(len(model.requests), 22)
                self.assertEqual(len(model.requests[-1]), 2)
                self.assertEqual(model.requests[-2][-1]["content"].count("Ответ"), 3)
                folder = Path("runs/calibration/reward-long")
                with closing(Store(folder/"journal.sqlite", "reward-long")) as s:
                    self.assertEqual(s.sessions(), [2, 1])
                    self.assertEqual(len(s.history(2)), 2)
                    self.assertEqual(spent(s.db), Decimal("2.2"))
                    self.assertEqual(s.db.execute(
                        "SELECT count(DISTINCT trace_id) FROM model_calls").fetchone()[0], 11)
                with (folder/"stats.csv").open() as f:
                    data = list(csv.DictReader(f))
                self.assertEqual(data[-1]["chat_tokens"], "2")
                self.assertEqual(data[-1]["all_tokens"], "22")
                self.assertEqual(data[-1]["with_docs"], "22")
                self.assertEqual(json.loads((folder/"manifest.json").read_text())["plan_exchanges"], 40)
                self.assertIn("чат 2, реплика 2", (folder/"dialog.md").read_text())
                self.assertIn("до 25.00 ₽", (folder/"stats.md").read_text())
                self.assertIn("2.20", (folder/"stats.md").read_text())
            finally:
                os.chdir(old)
