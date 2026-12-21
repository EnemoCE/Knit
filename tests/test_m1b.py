# SPDX-License-Identifier: AGPL-3.0-only
"""Offline open exam, two-pass screening, original M1 cut points and exports."""
import csv
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from bench import m1b
from bench.open_questions import ABSENT, validate
from knit.report.store import Store

QUOTE = "Первоначальный расчёт оказался завышен вдвое"
FIRST = {"s1.2": QUOTE, "s1.4": QUOTE}


def question(i):
    return dict(id=f"q{i}", kind="update", question=f"Как исправили расчёт {i}?", answer="Уменьшили вдвое.",
                key_points=["Вдвое"], wrong_if="", sources=[dict(ref="s1.2", quote=QUOTE)])


class FakePilot:
    def __init__(self):
        self.exam = []
        self.reads = []

    async def call(self, kind, key, messages, instruction, check):
        self.exam.append((kind, key, messages))
        return check(dict(questions=[question(i) for i in range(1,21)])), key

    async def read(self, method, context, questions, repeat):
        self.reads.append((method, repeat, context))
        grades, answers = {}, {}
        wrong = dict(verdict="incorrect", error="other", missing="Нет объяснения")
        good = dict(verdict="correct", error="none", missing="")
        for i, q in enumerate(questions):
            split = method == "blind-1" and repeat == 2 and i < 11
            grades[q["id"]] = dict(**wrong, votes=[wrong, good if split else wrong], agree=not split)
            answers[q["id"]] = "Не знаю"
        return dict(method=method, repeat=repeat, trace=f"{method}/{repeat}", grades=grades,
                    answers=answers, context_tokens=len(context), judge_traces=["a", "b"])


class M1b(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)

    def test_exact_evidence(self):
        q = question(1)
        self.assertEqual(validate(q, FIRST), q)
        for changes in (dict(options={}), dict(kind="link", sources=q["sources"]*2),
                        dict(key_points=[]), dict(sources=[dict(ref="s1.1", quote=QUOTE)]),
                        dict(sources=[dict(ref="s1.2", quote="другие слова о сорока животных")] )):
            with self.assertRaises(ValueError):
                validate(dict(q, **changes), FIRST)
        link = dict(q, kind="link", sources=q["sources"]+[dict(ref="s1.4", quote=QUOTE)])
        self.assertEqual(validate(link, FIRST), link)
        absent = dict(q, kind="absent", answer=ABSENT, key_points=[], sources=[])
        self.assertEqual(validate(absent, {}), absent)
        with self.assertRaises(ValueError):
            validate(dict(absent, answer=ABSENT+"."), {})
        items, rejected = m1b.validated([q, q, {}], FIRST)
        self.assertEqual((len(items),len(rejected)), (1,2))

    async def test_regeneration_and_csv(self):
        pilot = FakePilot()
        initial, trace = await m1b.examine(pilot, FIRST)
        kept, history = await m1b.screen(pilot, FIRST, initial, trace, self.out)
        self.assertEqual(len(history[0]["dropped"]), 11)
        self.assertEqual(len(kept), 20)
        self.assertEqual([x[1] for x in pilot.exam], ["exam/1", "exam/2"])
        self.assertIn(question(1)["question"], pilot.exam[-1][2][0]["content"])
        self.assertNotIn(question(20)["question"], pilot.exam[-1][2][0]["content"])
        self.assertEqual([x[1:] for x in pilot.reads], [(1,""), (2,"")]*2)
        with closing(Store(":memory:")) as store:
            rows = []
            for method in m1b.METHODS:
                reply = await pilot.read(method, "текст", kept, 1)
                for key in [reply["trace"], *reply["judge_traces"]]:
                    store.db.execute("INSERT INTO model_calls(trace_id,cost_rub,elapsed_ms) VALUES(?,.2,100)", (key,))
                rows.append(m1b.measured(reply, "текст", store.db))
            m1b.export(self.out, "m1b", store.db, history, kept, rows, "reader")
        with (self.out/"questions.csv").open() as f:
            data = list(csv.DictReader(f))
        self.assertEqual(len(data), 100)
        self.assertEqual(json.loads(data[0]["actual"])["answer"], "Не знаю")
        with (self.out/"review.csv").open() as f:
            sample = list(csv.reader(f))[1:]
        self.assertEqual(len(sample),30)
        self.assertTrue(all(r[-2:] == ["",""] for r in sample))

    def test_cache_is_read_only(self):
        cache = self.out/"articles"
        cache.mkdir()
        (cache/"PMC1.txt").write_text("abcdef")
        messages = dict(FIRST, **{"s2.1": "Ещё один вопрос"})
        paper = dict(ref="d1", text="Текст")
        hit = dict(id="P1", pmcid="PMC1", title="Title", url="example")
        a, b = m1b.transcript(FIRST), m1b.transcript(messages)
        c = b+"\n\n[d1] Текст"
        d = c+"\n\n[P1] Title example\nab"
        e = d+"cdef"
        with closing(sqlite3.connect(self.out/"journal.sqlite")) as db, db:
            db.execute("CREATE TABLE model_calls (request,user_ref,outcome)")
            db.executemany("INSERT INTO model_calls VALUES(?,?,'ok')",
                           [(json.dumps([dict(content=t)]), m+"/1") for m,t in zip(m1b.METHODS,[a,b,c,d,e])])
        with patch.object(m1b, "load_dialog", return_value=(FIRST, messages, [paper], [hit])):
            self.assertEqual(list(m1b.cached_contexts(self.out,cache).values()), [a,b,c,d,e])
            (cache/"PMC1.txt").write_text("изменено")
            with self.assertRaises(m1b.StopRun):
                m1b.cached_contexts(self.out,cache)
