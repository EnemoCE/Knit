# SPDX-License-Identifier: AGPL-3.0-only
import tempfile
import unittest
from pathlib import Path

from knit.memory import Memory
from knit.search import answer


class TopK(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mem = Memory(Path(tmp.name) / "data.sqlite", "A")
        self.addCleanup(self.mem.close)

    def test_limit_returns_the_k_best_lines_and_truncates_the_rest(self):
        self.mem.put("doc", "\n".join([
            "кот",                                        # line 1: short
            "кот и мышь и собака и паук и ещё много слов",  # line 2: long
            "кот",                                          # line 3: short
            "кот очень очень очень лохматый и длинный",        # line 4: long
        ]))
        result = answer(self.mem, "кот", mode="system", limit=2)
        self.assertEqual(len(result["citations"]), 2)
        # BM25 length normalisation puts the two short lines on top
        self.assertEqual([hit["line"] for hit in result["citations"]], [1, 3])
        self.assertEqual(result["answer"], "кот")
        # growing k only appends lower-ranked lines; the top stays stable
        full = answer(self.mem, "кот", mode="system", limit=4)
        self.assertEqual(len(full["citations"]), 4)
        self.assertEqual([hit["line"] for hit in full["citations"][:2]], [1, 3])
        self.assertEqual([hit["line"] for hit in full["citations"][2:]], [4, 2])
        # baseline never reorders: document order is kept before truncation
        baseline = answer(self.mem, "кот", limit=2)
        self.assertEqual([hit["line"] for hit in baseline["citations"]], [1, 2])


class ForeignNotebook(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "data.sqlite"
        self.mine = Memory(self.path, "moya-tetrad")
        self.addCleanup(self.mine.close)

    def test_another_notebook_never_leaks_into_the_answer(self):
        self.assertEqual(self.mine.put("дневник", "первая запись"), 1)
        self.assertEqual(self.mine.put("дневник", "вторая запись"), 2)
        theirs = Memory(self.path, "chuzhaya-tetrad")
        self.addCleanup(theirs.close)
        self.assertEqual(theirs.put("дневник", "чужая запись"), 1)
        result = answer(self.mine, "запись", mode="system")
        self.assertEqual(result["status"], "found")
        self.assertEqual([hit["quote"] for hit in result["citations"]],
                         ["вторая запись"])
        self.assertEqual([hit["version"] for hit in result["citations"]], [2])
        # the other notebook answers with its own data only
        their_result = answer(theirs, "запись", mode="system")
        self.assertEqual([hit["quote"] for hit in their_result["citations"]],
                         ["чужая запись"])
        self.assertEqual([hit["version"] for hit in their_result["citations"]], [1])
        # a third, empty notebook stays on insufficient evidence
        empty = Memory(self.path, "pustaya-tetrad")
        self.addCleanup(empty.close)
        self.assertEqual(answer(empty, "запись", mode="system")["status"],
                         "insufficient_evidence")


class VersionedCitation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mem = Memory(Path(tmp.name) / "data.sqlite", "A")
        self.addCleanup(self.mem.close)

    def test_citation_reports_the_latest_version_body_and_line(self):
        self.mem.put("doc", "первая\nцитата")
        self.assertEqual(self.mem.put("doc", "цитата"), 2)
        result = answer(self.mem, "цитата", mode="system")
        self.assertEqual(result["status"], "found")
        # the citation points at version 2, line 1, not the superseded body
        self.assertEqual(result["citations"],
                         [dict(source="doc", version=2, line=1,
                               quote="цитата", matches=1)])
        self.assertEqual(result["answer"], "цитата")
        # the old body is only reachable through history(), never quoted
        self.assertEqual(self.mem.history("doc"),
                         [(1, "первая\nцитата"), (2, "цитата")])


class NumericWithoutAnswer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mem = Memory(Path(tmp.name) / "data.sqlite", "A")
        self.addCleanup(self.mem.close)

    def test_numeric_question_is_refused_when_top_k_has_no_numbers(self):
        self.mem.put("doc", "перепонок много\nу отки перепонок 3 штук")
        # baseline needs every query term; "ужа" appears in no line, so the
        # question stays ungrounded there ("сколько" is a stop word, free)
        baseline = answer(self.mem, "сколько перепонок ужа")
        self.assertEqual(baseline["status"], "insufficient_evidence")
        self.assertEqual(baseline["citations"], [])
        self.assertEqual(baseline["answer"], "Недостаточно данных.")
        # Neither k may treat a quantity for another species as evidence.
        for limit in (1, 2):
            wrong = answer(self.mem, "сколько перепонок ужа", mode="system",
                           limit=limit)
            self.assertEqual(wrong["status"], "insufficient_evidence")
            self.assertEqual(wrong["citations"], [])
            self.assertEqual(wrong["answer"], "Недостаточно данных.")
            right = answer(self.mem, "сколько перепонок у отки", mode="system",
                           limit=limit)
            self.assertEqual(right["status"], "found")
            self.assertEqual(right["answer"], "у отки перепонок 3 штук")
            self.assertEqual([x["line"] for x in right["citations"]], [2])


if __name__ == "__main__":
    unittest.main()