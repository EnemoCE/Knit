# SPDX-License-Identifier: AGPL-3.0-only
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from bench.judge import JUDGE, OpenPilot, answers, grades, select
from knit.report.store import Store


class Client:
    temperature = 1

    def __init__(self, judge=False):
        self.model_name = JUDGE if judge else "mimo-v2.6-pro"
        self.extra_body = {"max_tokens": 4096}
        self.calls = []

    async def astream(self, messages):
        self.calls.append(messages)
        items = json.loads(messages[-1]["content"].split("\n\n")[-1])
        if self.model_name == JUDGE:
            ok = len(self.calls)%2
            g = dict(verdict="correct" if ok else "partial",
                     error="none" if ok else "incomplete", missing="" if ok else "год")
            out = {"grades": {q["id"]:g for q in items}}
        else:
            out = {"answers": {q["id"]:"ответ" for q in items}}
        yield SimpleNamespace(text=json.dumps(out), response_metadata={
            "finish_reason":"stop","raw_usage":{"cost":.1,"prompt_tokens":12,"completion_tokens":12}})


class JudgeTest(unittest.IsolatedAsyncioTestCase):
    @patch.dict("os.environ", {"KNIT_MODEL":"mimo-v2.6-pro"})
    async def test_no_leaks_worst_vote_blind_filter_and_cache(self):
        store = Store(":memory:")
        self.addCleanup(store.close)
        model, other = Client(), Client(True)
        tok = SimpleNamespace(encode=lambda text, **kwargs:SimpleNamespace(ids=list(text)))
        pilot = OpenPilot(store, model, tok, 110, judge=other)
        questions = [dict(id=k, question="Какой срок?", kind=kind, answer="ключ-2024",
                          key_points=["год"], wrong_if="2021",sources=[{"ref":"secret"}])
                     for k, kind in [("r4","detail"),("z9","absent")]]
        with patch("bench.readers.spend.check"):
            controls = [await pilot.read("blind", "", questions, i) for i in [1,2]]
            record = await pilot.read("private-method","text-private",questions,1)
            again = await pilot.read("private-method","text-private",questions,1)
        self.assertEqual(record, again)
        self.assertEqual((len(model.calls), len(other.calls)), (3,6))
        self.assertNotIn("ключ-2024",str(model.calls))
        self.assertNotIn("secret",str(other.calls))
        self.assertNotIn("private-method",str(other.calls))
        self.assertNotIn("text-private",str(other.calls))
        self.assertEqual(record["grades"]["r4"]["verdict"],"partial")
        self.assertFalse(record["grades"]["z9"]["agree"])
        self.assertEqual(select(questions,controls),questions[1:])
        self.assertEqual(len(set(record["judge_traces"])),2)
        with self.assertRaises(ValueError):
            select(questions,[controls[0]]*2)

    def test_bad_ids_and_contradictory_grade(self):
        with self.assertRaises(ValueError):
            answers({"answers":{"q0":"да"}},{"q1"})
        with self.assertRaises(ValueError):
            grades({"grades":{"q1":dict(verdict="correct",error="invented",missing="")}},{"q1"})
