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
