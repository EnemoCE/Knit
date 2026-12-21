# SPDX-License-Identifier: AGPL-3.0-only
from contextlib import closing
import csv
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from bench import m3, m3x3, m3_cases
from bench.judge import select
from knit.report.store import Store
from tests.test_m3 import FakePilot
from tests.test_m3_cases import Model


class Triple(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.data = m3x3.cases(self.base)
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("network")))
        self.enterContext(patch("builtins.print"))

    def test_no_drift_and_no_source_billing(self):
        for old, new in zip(m3_cases.cases(self.base),self.data):
            self.assertEqual(len(new["chat"]),3*len(old["chat"]))
            self.assertEqual(new["questions"][:7],old["questions"])
            self.assertEqual(len(new["exchanges"]),9)
            self.assertEqual(len(new["questions"]),21)
            for i in range(3):
                self.assertEqual(sum(q["kind"]=="absent" for q in new["questions"][i::3]),1)
        m3x3.seed(self.data,self.base)
        self.assertEqual(sum(m3x3.totals(self.base)),0)
        self.data[0]["chat"]="drift"
        with self.assertRaises(m3x3.StopRun):
            m3x3.seed(self.data,self.base)

    async def test_real_editor_stub_only_updates_new_pairs(self):
        client = Model()
        await m3x3.prepare(client, Decimal(500),self.data,self.base)
        self.assertEqual(len(client.requests),36)
        self.assertEqual(m3x3.totals(self.base), (Decimal("3.6"),0))
        for case in m3x3.cases(self.base):
            self.assertEqual(case["notes"].count("Новая заметка"),6)
            self.assertEqual(case["report"].count("Новая сводка"),6)
            with closing(Store(self.base/"journal.sqlite",case["id"])) as store:
                self.assertEqual(len(store.history(1)),18)
        await m3x3.prepare(client, Decimal(500),self.data,self.base)
        self.assertEqual(len(client.requests),36)

    async def test_pipeline_and_csv_trace_mapping(self):
        for case in self.data:
            case.update(notes="Заметки",report="Отчёт")
        with closing(Store(":memory:")) as s:
            fake = FakePilot(s)
            results = await m3.evaluate(m3x3.Batches(fake,self.data),self.data,select)
            self.assertEqual(len(fake.reads),45)
            self.assertTrue(all(1 <= len(q) <= 7 for _,_,_,q in fake.reads))
            m3x3.export(self.base,s.db,self.data,results,"fake",self.base)
            with (self.base/"questions.csv").open() as f:
                rows=list(csv.DictReader(f))
            self.assertEqual(len(rows),4*sum(len(g["kept"]) for g in results.values()))
            calls={method+"/"+str(repeat):ids for method,_,repeat,ids in fake.reads}
            for row in rows:
                self.assertIn(row["step"],calls[row["trace_id"]])
                self.assertEqual(row["protocol"],"report-m3x3")
            self.assertIn("М3×3",(self.base/"summary.md").read_text())

    def test_both_databases_and_reservations(self):
        prep,run=self.base/"prep",self.base/"run"
        for folder,cost in ((prep,22),(run,10)):
            with closing(Store(folder/"journal.sqlite")) as store,store.db:
                store.db.execute("INSERT INTO model_calls(cost_rub) VALUES(?)",(cost,))
                store.db.execute("""INSERT INTO model_calls(model,request,max_tokens,error)
                    VALUES('mimo-v2.6-pro','[]',32768,'timeout')""")
        self.assertEqual(m3x3.available(Decimal(500),"prepare",prep,run),500-sum(m3x3.totals(run)))
        self.assertEqual(m3x3.available(Decimal(500),"compare",prep,run),500-sum(m3x3.totals(prep)))
        self.assertLess(m3x3.available(Decimal(500),"screen",prep,run),478)
        for limit in [1,501]:
            with self.assertRaises(m3x3.StopRun):
                m3x3.available(Decimal(limit),"compare",prep,run)

    @patch.dict("os.environ", {"KNIT_MODEL":"mimo-v2.6-pro", "KNIT_MAX_TOKENS":"16384"})
    async def test_real_judge_stub_and_resume(self):
        from types import SimpleNamespace
        from tests.test_open_judge import Client
        s = Store(":memory:")
        self.addCleanup(s.close)
        model, judge = Client(), Client(True)
        model.extra_body["max_tokens"] = 16384
        tok = SimpleNamespace(encode=lambda text,**kwargs: SimpleNamespace(ids=list(text)))
        pilot = m3x3.readers(s,model,tok,Decimal(500),judge=judge)
        for case in self.data:
            case.update(notes="Фрагмент заметки",report="Фрагмент отчёта")
        with patch("bench.readers.spend.check"):
            for _ in range(2):
                result = await m3.evaluate(m3x3.Batches(pilot,self.data),self.data,select)
                self.assertEqual(len(result),3)
        self.assertEqual((len(model.calls),len(judge.calls)),(45,90))
        self.assertNotIn("key_points",str(model.calls))
        self.assertNotIn("Фрагмент отчёта",str(judge.calls))
        self.assertNotIn("append-notes",str(judge.calls))

    async def test_overlapping_calls_reserve_twice_and_release(self):
        import asyncio
        from types import SimpleNamespace
        from tests.test_open_judge import Client
        s = Store(":memory:")
        self.addCleanup(s.close)
        active = peak = 0
        async def call(*args):
            nonlocal active,peak
            active += 1
            peak=max(peak,active)
            await asyncio.sleep(.002)
            active -= 1
        for limit,expected in [(5,1),(500,3)]:
            peak=0
            pilot=SimpleNamespace(client=Client(True),call=call)
            reservations=m3x3.Reservations(s.db,Decimal(limit))
            reservations.wrap(pilot)
            await asyncio.gather(*(pilot.call("judge","",[],"",None) for i in range(3)))
            self.assertEqual(peak, expected)
            self.assertEqual(reservations.held,0)
