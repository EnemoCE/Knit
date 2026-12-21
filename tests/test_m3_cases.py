# SPDX-License-Identifier: AGPL-3.0-only
import asyncio
from contextlib import closing
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessageChunk

from bench.m3_cases import cases, generate
from knit.report.store import Store


class Model:
    model_name, temperature, extra_body = "mimo-v2.6-pro", 1, {"max_tokens": 131072}

    def __init__(self):
        self.requests = []

    async def astream(self, messages, **params):
        self.requests.append(messages.copy())
        await asyncio.sleep(.001)
        calls = [dict(name="write_section", id="write", args=dict(
            id="new", title="Обзор", body='<src ref="s1.2">Новая сводка</src>')),
                 dict(name="finish", id="done", args=dict(summary="Обновление"))] if params else []
        yield AIMessageChunk(content="" if calls else "Новая заметка", tool_calls=calls,
                             response_metadata=dict(raw_usage=dict(cost=.1),
                                                    finish_reason="tool_calls" if calls else "stop"))


class Cases(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.enterContext(patch("sys.stdout", new=StringIO()))

    def test_questions(self):
        data = cases(self.folder)
        ids = set()
        for case in data:
            self.assertEqual(len(case["exchanges"]), 3)
            self.assertEqual(sum(q["focus"] for q in case["questions"]), 3)
            self.assertEqual(sum(q["kind"] == "absent" for q in case["questions"]), 1)
            for q in case["questions"]:
                ids.add(q["id"])
                self.assertNotIn("options", q)
                for item in q["sources"]:
                    self.assertIn(item["quote"], case["sources"][item["ref"]])
        self.assertEqual(len(ids), 21)

    async def test_real_editor_offline_no_leaks_and_resume(self):
        model = Model()
        await generate(model, 100, self.folder)
        self.assertEqual(len(model.requests), 18)
        for case in cases(self.folder):
            self.assertEqual(case["notes"].count("Новая заметка"), 3)
            self.assertEqual(case["report"].count("Новая сводка"), 3)
            self.assertNotIn("Из разговора", case["report"])
            self.assertNotIn(case["exchanges"][0]["assistant"], case["report"])
            self.assertNotIn("<src", case["report"])
            for requests in model.requests:
                self.assertNotIn("key_points", str(requests))
            with closing(Store(self.folder/"journal.sqlite",case["id"])) as store:
                self.assertEqual([x[2] for x in store.history(1)], list(case["sources"].values()))
        await generate(model, 100, self.folder)
        self.assertEqual(len(model.requests), 18)

    async def test_limit_before_first_call(self):
        model = Model()
        with self.assertRaises(RuntimeError):
            await generate(model, .1, self.folder)
        self.assertEqual(model.requests, [])
        with self.assertRaises(ValueError):
            await generate(model, 101, self.folder)
