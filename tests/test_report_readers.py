# SPDX-License-Identifier: AGPL-3.0-only
import json
import unittest

from bench.questions import ABSENT, decode_answers, prepare, validate


class Questions(unittest.TestCase):
    def test_literal_citations_and_shuffling(self):
        quote = "в каждой группе было семь животных"
        source = {"s1.2": "В работе " + quote + "."}
        candidate = dict(id="q1", kind="detail", question="Сколько?", answer="A",
                         sources=[dict(ref="s1.2", quote=quote)],
                         options=dict(A="7", B="10", C="6", D="13"))
        q = validate(candidate, source)
        with self.assertRaises(ValueError):
            validate(candidate, {"s1.2": quote.upper()})
        with self.assertRaises(ValueError):
            validate(candidate, {"s1.1": quote})
        self.assertEqual(q["options"]["E"], ABSENT)
        for repeat in range(3):
            text, mapping = prepare([q], repeat)
            item = json.loads(text)[0]
            self.assertEqual(set(item), {"id", "question", "options"})
            key = next(k for k, v in item["options"].items() if v == "7")
            self.assertEqual(decode_answers({"answers": {"q1": key}}, mapping), {"q1": "A"})
            self.assertEqual(mapping["q1"]["E"], "E")


class MicroPilot(unittest.IsolatedAsyncioTestCase):
    async def test_offline_screening_resume_and_exports(self):
        import csv
        import os
        import tempfile
        from decimal import Decimal
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from xml.etree import ElementTree
        from bench import readers

        class Model:
            model_name = "mimo-v2.6-pro"
            temperature = 1
            extra_body = {"max_tokens": 131072}
            calls = 0

            async def astream(self, messages):
                self.calls += 1
                items = json.loads(messages[-1]["content"].split("\n\n")[-1])
                target = "7" if len(messages) == 2 and messages[0]["content"] == "first" else "10"
                keys = {q["id"]: next(k for k,v in q["options"].items() if v == target) for q in items}
                yield SimpleNamespace(text=json.dumps(dict(answers=keys)), response_metadata={
                    "finish_reason": "stop", "raw_usage": {"cost": .5, "prompt_tokens": 10,
                    "prompt_tokens_details": {"cached_tokens": 7}, "completion_tokens": 2}})

        class Counter:
            def encode(self, text, **kwargs):
                return SimpleNamespace(ids=text.split())

        async def sample(*args):
            yield "session", "first"
            yield "full-chat", "first and second"

        text = "в каждой группе было семь животных"
        q = dict(id="q1", kind="detail", question="Сколько?", answer="A",
                 sources=[dict(ref="s1.2", quote=text)],
                 options=dict(A="7", B="10", C="6", D="13", E=ABSENT))
        model = Model()
        with tempfile.TemporaryDirectory() as root:
            cwd = Path.cwd()
            try:
                os.chdir(root)
                args = SimpleNamespace(questions=Path("questions.json"), dialog=Path("."),
                                       max_rub=Decimal("300"), methods=["session","full-chat"], repeats=3)
                args.questions.write_text(json.dumps({"questions": [q]}))
                Path("dialog.md").write_text("**Открыта статья** · [[2]](https://europepmc.org/article/MED/1)")
                with patch.dict(os.environ, {"KNIT_MODEL": model.model_name}, clear=True), \
                     patch.object(readers, "load_dialog", return_value=({"s1.2":text+" по d2"},)), \
                     patch.object(readers, "transcript", return_value="first"), \
                     patch.object(readers, "model_client", return_value=model), \
                     patch.object(readers, "tokenizer", return_value=Counter()), \
                     patch.object(readers, "contexts", sample):
                    await readers.run(args)
                    await readers.run(args)
                self.assertEqual(model.calls, 8)
                with (readers.OUT/"questions.csv").open() as f:
                    rows = list(csv.DictReader(f))
                self.assertEqual([x["passed"] for x in rows], ["1"]*3+["0"]*3)
                self.assertEqual((readers.OUT/"cases.md").read_text().count("Ключ"), 3)
                self.assertIn("70.0%", (readers.OUT/"summary.md").read_text())
                example = (readers.OUT/"example.md").read_text()
                self.assertIn(text, example)
                self.assertIn("Ключ **A**",example)
                self.assertIn("[[2]](https://europepmc.org/article/MED/1)", example)
                for doc in (example, (readers.OUT/"cases.md").read_text()):
                    self.assertIn("чат 1, реплика 2", doc)
                    self.assertNotRegex(doc, r"\b(s1\.2|d2)\b")
                self.assertIn("full-chat",example)
                ElementTree.parse(readers.OUT/"curve.svg")
            finally:
                os.chdir(cwd)

    def test_strip_article_contact_before_tokenization(self):
        from bench.contexts import article_text
        text = "Сведения. Contact: example+lab@example.org. Samples: 42."
        self.assertEqual(article_text(text), "Сведения. Contact: [контакт удалён]. Samples: 42.")

    def test_long_context_targets(self):
        from bench.contexts import targets
        self.assertEqual(list(targets(250000)),[("articles-2x",500000),("articles-4x",800000)])
        self.assertEqual(list(targets(410000)),[("articles-2x",800000)])
        self.assertEqual(list(targets(810000)),[])
