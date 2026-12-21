# SPDX-License-Identifier: AGPL-3.0-only
import io
import json
import os
import tempfile
import unittest
from contextlib import closing, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from knit.report import spend
from knit.report.store import Store


class Spending(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(folder.name)
        for target in (patch.dict(os.environ, {"KNIT_BUDGET_RUB": "10"}, clear=True),
                       patch.object(spend, "_warned", set())):
            target.start()
            self.addCleanup(target.stop)

    def test_journal_rebuild_and_chat_scope(self):
        with closing(Store()) as store:
            store.new_session()
            store.ask(1, "q")
            usage = dict(prompt_tokens=20, completion_tokens=15, cost=2, balance=54,
                         prompt_tokens_details=dict(cached_tokens=4))
            store.finish(1, "s1.1", "m", [], "a", usage, 10)
            store.finish(1, "s1.1", "m", [], "", {"cost": .5}, 10, caller="editor")
            store.finish(10, "s10.1", "m", [], "", {"cost": 1}, 10, caller="title")
            self.assertEqual(spend.chat_costs(store, 1),
                             dict(chat=2.5, assistant=2, editor=.5, title=0))
            self.assertEqual(store.db.execute("SELECT max(cached_tokens) FROM model_calls").fetchone()[0], 4)
        os.environ["KNIT_STAGE"] = "readers"
        with closing(Store("runs/bench/journal.sqlite")) as store:
            store.finish(1, "s1.1", "m", [], "", {"cost": 3}, 15, caller="reader")
            store.finish(1, "s1.1", "m", [], "", {}, 15, "timeout", caller="reader")
            store.finish(1, "s1.1", "m", [], "", {"cost": 0}, 0, "budget", caller="reader")
        path = Path("runs/spend.json")
        data = json.loads(path.read_text())
        self.assertEqual((data["total_rub"], data["unpriced"], data["balance_rub"]), (6.5, 1, 54))
        self.assertEqual(data["stages"]["readers"]["calls"], 2)
        self.assertEqual(data["stages"]["dev"]["input_tokens"], 20)
        self.assertEqual(data["stages"]["dev"]["cache_fraction"], .2)
        path.write_text("{}")
        self.assertIn("54.00 ₽", spend.report(spend.refresh()))
        self.assertEqual(json.loads(path.read_text())["total_rub"], 6.5)

    def test_thresholds(self):
        buf = io.StringIO()
        with closing(Store()) as store, redirect_stderr(buf):
            for cost in (5, 3):
                store.finish(1, "s1.1", "m", [], "", {"cost": cost}, 1, caller="reader")
                spend.check()
                spend.check()
            self.assertEqual(buf.getvalue().count("50%"), 1)
            self.assertEqual(buf.getvalue().count("80%"), 1)
            store.finish(1, "s1.1", "m", [], "", {"cost": 2}, 1, caller="reader")
            with self.assertRaisesRegex(spend.BudgetReached, "10.*KNIT_BUDGET_RUB"):
                spend.check()

    def test_paid_budget_legacy_and_interrupt(self):
        with closing(Store()) as s:
            s.finish(1, "s1.1", "m", [], "", {"cost": 3, "balance": 22}, 1, "budget")
            s.finish(1, "s1.1", "m", [], "", {}, 1, "AuthenticationError")
            s.finish(1, "s1.1", "m", [], "part", {}, 5, "timeout", ttft_ms=3)
            self.assertEqual(s.db.execute("SELECT outcome FROM model_calls WHERE error='timeout'").fetchone()[0],
                             "interrupted")
            data = spend.refresh()
            self.assertEqual((data["total_rub"], data["unstarted"], data["unpriced"]), (3, 1, 1))
            self.assertGreater(data["reserve_rub"], 10)
            with self.assertRaisesRegex(spend.BudgetReached, "22.00"):
                spend.check()

    def test_failed_refresh_does_not_lose_reply(self):
        with closing(Store()) as s:
            spend.refresh()
            before = Path("runs/spend.json").read_bytes()
            Path("runs/unrelated.sqlite").write_bytes(b"unfinished sqlite file")
            ref = s.ask(s.new_session(), "q")
            with self.assertLogs("knit.report.store", level="WARNING"):
                s.finish(1, ref, "m", [], "a", {"cost": 1}, 10)
            self.assertEqual(s.history(1)[-1][-1], "a")
            self.assertEqual(before, Path("runs/spend.json").read_bytes())
            with self.assertRaisesRegex(spend.BudgetReached, "журналы"):
                spend.check()

    def test_old_schema_and_parallel_refresh(self):
        import sqlite3
        from concurrent.futures import ThreadPoolExecutor
        Path("runs").mkdir()
        with closing(sqlite3.connect("runs/old.sqlite")) as db, db:
            db.execute("CREATE TABLE model_calls(caller TEXT,cost REAL)")
            db.execute("INSERT INTO model_calls VALUES ('chat',1.25)")
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(spend.refresh) for _ in range(2)]
        for job in jobs:
            self.assertEqual(job.result()["stages"]["chat"]["cost_rub"], 1.25)
        self.assertEqual(json.loads(Path("runs/spend.json").read_text())["total_rub"], 1.25)

    def test_cli_and_refuse_before_call(self):
        import runpy
        from contextlib import redirect_stdout
        from knit.report import llm
        with closing(Store()) as s:
            s.finish(1, "s1.1", "m", [], "", {"cost": 12}, 10, caller="reader")
        with patch.object(llm, "settings"), patch.object(llm, "load_env"), patch.object(llm, "_call") as call:
            with self.assertRaises(spend.BudgetReached):
                llm.chat([], model="m")
            call.assert_not_called()
            with patch("sys.argv", ["spend", "--md", "results/report/SPEND.md"]), redirect_stdout(io.StringIO()):
                runpy.run_module("knit.report.spend", run_name="__main__")
            self.assertIn("12.00 ₽", Path("results/report/SPEND.md").read_text())

    def test_expense_card_totals(self):
        with closing(Store()) as s:
            user = s.ask(s.new_session(), "Тест")
            for stage, caller, amount in (("chat", "chat", 2), ("chat", "title", .1),
                                          ("chat", "editor", .9), ("t9-calibration", "chat", 1),
                                          ("pilot-m1", "reader", 1.1)):
                with patch.dict(os.environ, KNIT_STAGE=stage):
                    s.finish(1,user,"model",[],"ok",dict(cost=amount,balance=10),1,caller=caller)
            card = spend.card(spend.refresh(),spend.chat_costs(s,1))
            self.assertEqual((card["total"],card["conversations"],card["reports"],card["tests"]),
                             (5.1, 2.1, .9, 2.1))
            self.assertEqual(card["stages"],{"Калибровка":1,"Длинный контекст":1.1})
            self.assertEqual(card["extra"],0)
            self.assertEqual(card["limit"],10)
