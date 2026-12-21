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
