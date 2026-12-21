# SPDX-License-Identifier: AGPL-3.0-only
"""No provider, article lookup or tokenizer download."""
import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bench import m3
from bench.m3_cases import cases
from bench.judge import select
from knit.report.store import Store


def good():
    return dict(verdict="correct", error="none", missing="")


def wrong():
    return dict(verdict="incorrect", error="stale", missing="Прежнее значение")


class FakePilot:
    def __init__(self, store):
        self.store = store
        self.reads = []

    async def read(self, method, context, questions, repeat):
        self.reads.append((method, context, repeat, [q["id"] for q in questions]))
        trace = method + "/" + str(repeat)
        grades = {}
        for i, q in enumerate(questions):
            ok = bool(context) or q["kind"] == "absent"
            if method == "reversal/append-notes" and q.get("focus"):
                ok = False
            grade = good() if ok else wrong()
            split = not context and repeat == 2 and i == 0
            grades[q["id"]] = dict(**grade, votes=[grade, good() if split else grade], agree=not split)
        with self.store.db:
            self.store.db.execute("""INSERT INTO model_calls(trace_id,elapsed_ms,cost_rub,input_tokens)
                                     VALUES (?,750,0.2,110)""", (trace,))
        return dict(answers={q["id"]: "Тестовый ответ" for q in questions}, grades=grades,
                    method=method, repeat=repeat, trace=trace, context_tokens=len(context.split()),
                    judge_traces=[trace+"/a", trace+"/b"])


class M3(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name)
        self.data = cases(self.out)
        store = Store(":memory:")
        self.addCleanup(store.close)
        self.pilot = FakePilot(store)

    async def test_screen_without_report(self):
        with patch("socket.socket.connect", side_effect=AssertionError):
            results = await m3.evaluate(self.pilot,self.data,select,True)
        self.assertEqual(len(self.pilot.reads), 6)
        for case in self.data:
            self.assertEqual(len(case["questions"]), 7)
            self.assertTrue(all("options" not in q for q in case["questions"]))
            controls = results[case["id"]]["controls"]
            self.assertEqual([x["repeat"] for x in controls], [1,2])
            self.assertNotIn(case["questions"][0]["id"], results[case["id"]]["kept"])
            self.assertTrue(all(q["id"] in results[case["id"]]["kept"]
                                for q in case["questions"] if q["kind"] == "absent"))

    async def test_missing_documents_stop_before_spend(self):
        with self.assertRaises(m3.StopRun):
            await m3.evaluate(self.pilot,self.data,select)
        self.assertEqual(self.pilot.reads, [])

    async def test_final_comparison(self):
        for case in self.data:
            case.update(notes="Заметки", report="Отчёт")
        with patch("socket.socket.connect", side_effect=AssertionError):
            results = await m3.evaluate(self.pilot,self.data,select)
            m3.report(self.out,self.pilot.store.db,self.data,results,"reader","judge")
        self.assertEqual(len(self.pilot.reads),15)
        self.assertEqual(len({(m,r) for m,_,r,_ in self.pilot.reads}),15)
        for method, context, _, keys in self.pilot.reads:
            key, label = method.split("/")
            if label == "no-context":
                self.assertEqual(context,"")
            else:
                self.assertEqual(keys,results[key]["kept"])
                case = next(c for c in self.data if c["id"] == key)
                self.assertEqual(context,case[m3.METHODS[label]])
        with (self.out/"questions.csv").open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows),sum(len(group["kept"]) * 4 for group in results.values()))
        self.assertEqual(set(row["method"] for row in rows),set(m3.METHODS))
        self.assertIn("stale",{json.loads(row["actual"])["error"] for row in rows})
        with (self.out/"review.csv").open() as f:
            review = list(csv.reader(f))
        self.assertEqual(len(review),31)
        self.assertTrue(all(row[-2:]==["",""] for row in review[1:]))
        self.assertIn("точнее заметок — да",(self.out/"summary.md").read_text())
        self.assertIn("Тестовый ответ",(self.out/"example.md").read_text())
        self.assertIn("Прежнее значение",(self.out/"cases.md").read_text())
