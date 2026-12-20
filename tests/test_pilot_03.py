# SPDX-License-Identifier: AGPL-3.0-only
import tempfile
import unittest
from pathlib import Path

from knit.memory import Memory
from knit.search import answer


class SearchModes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mem = Memory(Path(tmp.name) / "data.sqlite", "A")
        self.addCleanup(self.mem.close)

    def test_system_mode_ranks_by_relevance_not_document_order(self):
        self.mem.put("doc", "кот и мышь и собака и паук и ещё много слов\nкот")
        result = answer(self.mem, "кот", mode="system")
        self.assertEqual(result["status"], "found")
        # BM25 length normalisation prefers the short line over the long one
        self.assertEqual([hit["line"] for hit in result["citations"]], [2, 1])
        self.assertEqual(result["answer"], "кот")
        # baseline instead keeps document order (stable sort, equal matches)
        baseline = answer(self.mem, "кот")
        self.assertEqual(baseline["status"], "found")
        self.assertEqual([hit["line"] for hit in baseline["citations"]], [1, 2])
        self.assertEqual(baseline["answer"],
                         "кот и мышь и собака и паук и ещё много слов")

    def test_citations_carry_source_version_and_one_based_line(self):
        self.mem.put("doc", "первая\nвторая строка")
        self.mem.put("doc", "обновлённая\nвторая строка")
        result = answer(self.mem, "вторая", mode="system")
        self.assertEqual(result["status"], "found")
        self.assertEqual(set(result["citations"][0]),
                         {"source", "version", "line", "quote", "matches"})
        # current() exposes only the latest version of a source
        self.assertEqual(result["citations"][0]["source"], "doc")
        self.assertEqual(result["citations"][0]["version"], 2)
        self.assertEqual(result["citations"][0]["line"], 2)
        self.assertEqual(result["citations"][0]["quote"], "вторая строка")
        self.assertEqual(result["citations"][0]["matches"], 1)

    def test_limit_truncates_citations(self):
        self.mem.put("doc", "кот\nкот\nкот")
        result = answer(self.mem, "кот", mode="system", limit=2)
        self.assertEqual(len(result["citations"]), 2)
        self.assertEqual([hit["line"] for hit in result["citations"]], [1, 2])

    def test_invalid_mode_or_limit_raises(self):
        self.mem.put("doc", "кот")
        with self.assertRaises(ValueError):
            answer(self.mem, "кот", mode="nope")
        with self.assertRaises(ValueError):
            answer(self.mem, "кот", limit=0)
        with self.assertRaises(ValueError):
            answer(self.mem, "кот", limit=-1)

    def test_empty_question_has_no_evidence(self):
        self.mem.put("doc", "кот")
        for mode in ("baseline", "system"):
            result = answer(self.mem, "", mode=mode)
            self.assertEqual(result["status"], "insufficient_evidence")
            self.assertEqual(result["citations"], [])
            self.assertEqual(result["answer"], "Недостаточно данных.")


class NumericGuard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mem = Memory(Path(tmp.name) / "data.sqlite", "A")
        self.addCleanup(self.mem.close)

    def test_numeric_question_without_numeric_evidence_is_refused(self):
        self.mem.put("doc", "кот видит мышь")
        for mode in ("baseline", "system"):
            result = answer(self.mem, "сколько кот видит?", mode=mode)
            self.assertEqual(result["status"], "insufficient_evidence")
            self.assertEqual(result["citations"], [])
            self.assertEqual(result["answer"], "Недостаточно данных.")
        # the same document grounds a non-numeric question normally
        self.assertEqual(answer(self.mem, "кот видит", mode="system")["status"],
                         "found")

    def test_digit_evidence_satisfies_numeric_question(self):
        self.mem.put("doc", "у отки 3 перепонок")
        for mode in ("baseline", "system"):
            result = answer(self.mem, "сколько у отки перепонок?", mode=mode)
            self.assertEqual(result["status"], "found")
            self.assertEqual(result["citations"][0]["quote"], "у отки 3 перепонок")

    def test_numeral_word_counts_as_numeric_evidence(self):
        self.mem.put("doc", "перепонок три")
        for mode in ("baseline", "system"):
            result = answer(self.mem, "сколько перепонок?", mode=mode)
            self.assertEqual(result["status"], "found")
            self.assertEqual(result["citations"][0]["quote"], "перепонок три")

    def test_guard_follows_latest_version_not_history(self):
        self.mem.put("doc", "перепонок 3")
        self.assertEqual(answer(self.mem, "сколько перепонок?",
                                mode="system")["status"], "found")
        self.mem.put("doc", "перепонок много")
        self.assertEqual(answer(self.mem, "сколько перепонок?",
                                mode="system")["status"], "insufficient_evidence")
        # history still keeps both versions even though only the latest is searched
        self.assertEqual(self.mem.history("doc"),
                         [(1, "перепонок 3"), (2, "перепонок много")])

    def test_ordinal_question_is_not_numeric(self):
        # ordinals ("вторая") deliberately do not trigger the guard
        self.mem.put("doc", "Первая\nВторая строка")
        result = answer(self.mem, "вторая")
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["citations"][0]["line"], 2)


if __name__ == "__main__":
    unittest.main()