# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 4: tests for ``knit.conflict_analysis``.

Every database test uses a temporary SQLite file and closes all connections.
The analyzer is read-only: these tests never mutate existing modules.
"""
import json
import os
import tempfile
import unittest

from knit.conflict_analysis import (CONFLICT_KINDS, SEVERITIES, Conflict,
                                    ConflictAnalyzer, classify, severity)
from knit.facts import Facts
from knit.memory import Memory
from knit.research import Book

DOC = "Первое значение\nВторое значение\nТретье значение"
OTHER = "Иное значение\nЕщё строка"
# bodies for ``Book.confirm``-based tests: the cited line must contain the
# subject and the value, so the sources carry them explicitly
BODY_A = "ёлка 42\nстарое значение\n"
BODY_B = "ёлка 43\n"


class AnalyzerTestBase(unittest.TestCase):
    """Temporary database, book ``t``, automatic connection cleanup."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "mem.sqlite")
        self.mem = Memory(self.path, "t")
        self.addCleanup(self.mem.close)
        self.book = Book(self.mem)
        self.facts = Facts(self.mem)
        self.analyzer = ConflictAnalyzer(self.mem)

    def put(self, name, body=DOC):
        """Store a source and return its version number."""
        return self.mem.put(name, body)

    def record(self, subject, key, value, source, version, line=1):
        """Record a fact and return its id."""
        return self.facts.record(subject, key, value, source, version, line)


class TestClassify(unittest.TestCase):
    """The pure value-shape classifier."""

    def test_numeric_all_values(self):
        self.assertEqual(classify(["42", "43"]), "numeric")

    def test_numeric_negatives_and_exponents(self):
        self.assertEqual(classify(["-1", "1e3", "0.5"]), "numeric")

    def test_single_value_numeric(self):
        self.assertEqual(classify(["42"]), "numeric")

    def test_single_value_textual(self):
        self.assertEqual(classify(["кот"]), "textual")

    def test_non_finite_numbers_are_textual(self):
        self.assertEqual(classify(["42", "nan"]), "textual")
        self.assertEqual(classify(["inf", "1"]), "textual")

    def test_temporal_all_dates(self):
        self.assertEqual(classify(["2024-01-01", "2024-06-15"]), "temporal")

    def test_mixed_numeric_text_is_textual(self):
        self.assertEqual(classify(["42", "кот"]), "textual")

    def test_mixed_date_text_is_textual(self):
        self.assertEqual(classify(["2024-01-01", "кот"]), "textual")

    def test_basic_format_date_counts_as_numeric(self):
        # documented check order: numeric first, so "20240101" (parseable as
        # both a float and a date) makes the group numeric
        self.assertEqual(classify(["20240101", "20240102"]), "numeric")

    def test_tuple_input_accepted(self):
        self.assertEqual(classify(("42", "43")), "numeric")

    def test_empty_sequence_raises(self):
        with self.assertRaises(ValueError):
            classify([])

    def test_string_input_raises(self):
        # a bare string is a sequence of characters: rejected explicitly
        with self.assertRaises(ValueError):
            classify("42")

    def test_non_string_element_raises(self):
        with self.assertRaises(ValueError):
            classify(["42", 43])

    def test_none_input_raises(self):
        with self.assertRaises(ValueError):
            classify(None)

    def test_generator_input_raises(self):
        with self.assertRaises(ValueError):
            classify(iter(["42", "43"]))


class TestSeverity(unittest.TestCase):
    """The pure disagreement-shape classifier."""

    def test_low_two_values_one_source(self):
        self.assertEqual(severity(2, 1), "low")

    def test_medium_two_values_two_sources(self):
        self.assertEqual(severity(2, 2), "medium")

    def test_medium_three_values_one_source(self):
        self.assertEqual(severity(3, 1), "medium")

    def test_high_three_values_two_sources(self):
        self.assertEqual(severity(3, 2), "high")

    def test_high_two_values_three_sources(self):
        self.assertEqual(severity(2, 3), "high")

    def test_high_four_values_one_source(self):
        self.assertEqual(severity(4, 1), "high")

    def test_zero_values_raises(self):
        with self.assertRaises(ValueError):
            severity(0, 1)

    def test_zero_sources_raises(self):
        with self.assertRaises(ValueError):
            severity(2, 0)

    def test_negative_raises(self):
        with self.assertRaises(ValueError):
            severity(-1, 1)

    def test_bool_raises(self):
        with self.assertRaises(ValueError):
            severity(True, 1)

    def test_non_int_raises(self):
        with self.assertRaises(ValueError):
            severity(2.0, 1)
        with self.assertRaises(ValueError):
            severity("2", 1)


class TestEmptyBook(AnalyzerTestBase):
    """An empty book reports nothing and never fails."""

    def test_analyze_empty(self):
        self.assertEqual(self.analyzer.analyze(), {})

    def test_open_conflicts_empty(self):
        self.assertEqual(self.analyzer.open_conflicts(), [])

    def test_report_missing_group_is_none(self):
        self.assertIsNone(self.analyzer.report("ёлка", "высота"))

    def test_summary_all_zero(self):
        summary = self.analyzer.summary()
        self.assertEqual(summary["groups"], 0)
        self.assertEqual(summary["open"], 0)
        self.assertEqual(summary["resolved"], 0)
        self.assertEqual(summary["by_kind"],
                         {kind: 0 for kind in CONFLICT_KINDS})
        self.assertEqual(summary["by_severity"],
                         {level: 0 for level in SEVERITIES})

    def test_report_empty_subject_raises(self):
        with self.assertRaises(ValueError):
            self.analyzer.report("", "высота")

    def test_report_empty_key_raises(self):
        with self.assertRaises(ValueError):
            self.analyzer.report("ёлка", "")

    def test_report_whitespace_subject_raises(self):
        with self.assertRaises(ValueError):
            self.analyzer.report("   ", "высота")


class TestDetection(AnalyzerTestBase):
    """Which groups count as conflicts."""

    def test_single_value_no_conflict(self):
        v = self.put("src-a")
        self.record("ёлка", "высота", "42", "src-a", v)
        self.assertEqual(self.analyzer.analyze(), {})

    def test_same_value_two_sources_no_conflict(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        self.record("ёлка", "высота", "42", "src-a", va)
        self.record("ёлка", "высота", "42", "src-b", vb)
        self.assertEqual(self.analyzer.analyze(), {})

    def test_two_values_two_sources_numeric_medium(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        self.record("ёлка", "высота", "42", "src-a", va)
        self.record("ёлка", "высота", "43", "src-b", vb)
        conflicts = self.analyzer.analyze()
        self.assertEqual(list(conflicts), [("ёлка", "высота")])
        conflict = conflicts[("ёлка", "высота")]
        self.assertEqual(conflict.values, ("42", "43"))
        self.assertEqual(conflict.sources, ("src-a", "src-b"))
        self.assertEqual(conflict.n_values, 2)
        self.assertEqual(conflict.n_sources, 2)
        self.assertEqual(conflict.kind, "numeric")
        self.assertEqual(conflict.severity, "medium")
        self.assertFalse(conflict.resolved)
        self.assertIsNone(conflict.winner)
        self.assertEqual(conflict.reason, "")

    def test_two_values_one_source_low(self):
        v = self.put("src-a")
        self.record("ёлка", "высота", "42", "src-a", v)
        self.record("ёлка", "высота", "43", "src-a", v)
        conflict = self.analyzer.analyze()[("ёлка", "высота")]
        self.assertEqual(conflict.severity, "low")
        self.assertEqual(conflict.n_sources, 1)

    def test_three_values_two_sources_high(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        self.record("ёлка", "высота", "42", "src-a", va)
        self.record("ёлка", "высота", "43", "src-b", vb)
        self.record("ёлка", "высота", "44", "src-a", va)
        conflict = self.analyzer.analyze()[("ёлка", "высота")]
        self.assertEqual(conflict.n_values, 3)
        self.assertEqual(conflict.severity, "high")

    def test_two_values_three_sources_high(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        vc = self.put("src-c")
        self.record("ёлка", "высота", "42", "src-a", va)
        self.record("ёлка", "высота", "43", "src-b", vb)
        self.record("ёлка", "высота", "42", "src-c", vc)
        self.record("ёлка", "высота", "42", "src-c", vc)  # idempotent
        conflict = self.analyzer.analyze()[("ёлка", "высота")]
        self.assertEqual(conflict.n_values, 2)
        self.assertEqual(conflict.n_sources, 3)
        self.assertEqual(conflict.severity, "high")

    def test_textual_kind(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        self.record("животное", "порода", "кот", "src-a", va)
        self.record("животное", "порода", "пёс", "src-b", vb)
        conflict = self.analyzer.analyze()[("животное", "порода")]
        self.assertEqual(conflict.kind, "textual")

    def test_temporal_kind(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        self.record("ёлка", "дата", "2024-01-01", "src-a", va)
        self.record("ёлка", "дата", "2024-06-15", "src-b", vb)
        conflict = self.analyzer.analyze()[("ёлка", "дата")]
        self.assertEqual(conflict.kind, "temporal")

    def test_mixed_values_are_textual(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        self.record("ёлка", "высота", "42", "src-a", va)
        self.record("ёлка", "высота", "высокая", "src-b", vb)
        conflict = self.analyzer.analyze()[("ёлка", "высота")]
        self.assertEqual(conflict.kind, "textual")

    def test_duplicate_values_collapse(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        self.record("ёлка", "высота", "42", "src-a", va)
        self.record("ёлка", "высота", "42", "src-a", va)  # idempotent
        self.record("ёлка", "высота", "42", "src-b", vb)
        self.assertEqual(self.analyzer.analyze(), {})

    def test_groups_keyed_separately(self):
        v = self.put("src-a")
        self.record("ёлка", "высота", "42", "src-a", v)
        self.record("ёлка", "ширина", "42", "src-a", v)
        self.record("ёлка", "ширина", "43", "src-a", v)
        conflicts = self.analyzer.analyze()
        self.assertEqual(list(conflicts), [("ёлка", "ширина")])

    def test_subjects_differing_in_case_do_not_merge(self):
        v = self.put("src-a")
        self.record("ёлка", "высота", "42", "src-a", v)
        self.record("Ёлка", "высота", "43", "src-a", v)
        self.assertEqual(self.analyzer.analyze(), {})


class TestLiveness(AnalyzerTestBase):
    """Retracted and stale rows never take part in a conflict."""

    def test_retracted_value_removes_conflict(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        f1 = self.record("ёлка", "высота", "42", "src-a", va)
        self.record("ёлка", "высота", "43", "src-b", vb)
        self.assertEqual(len(self.analyzer.analyze()), 1)
        self.facts.retract(f1)
        self.assertEqual(self.analyzer.analyze(), {})

    def test_retracting_both_values_removes_conflict(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        f1 = self.record("ёлка", "высота", "42", "src-a", va)
        f2 = self.record("ёлка", "высота", "43", "src-b", vb)
        self.facts.retract(f1)
        self.facts.retract(f2)
        self.assertEqual(self.analyzer.analyze(), {})

    def test_stale_value_not_live(self):
        v1 = self.put("src-a")
        vb = self.put("src-b")
        self.record("ёлка", "высота", "42", "src-a", v1)
        self.record("ёлка", "высота", "43", "src-b", vb)
        self.assertEqual(len(self.analyzer.analyze()), 1)
        self.put("src-a", OTHER)  # src-a v1 is no longer current
        self.assertEqual(self.analyzer.analyze(), {})

    def test_stale_pair_leaves_no_live_values(self):
        v1 = self.put("src-a")
        v2 = self.put("src-b")
        self.record("ёлка", "высота", "42", "src-a", v1)
        self.record("ёлка", "высота", "43", "src-b", v2)
        self.put("src-a", OTHER)
        self.put("src-b", OTHER)
        self.assertEqual(self.analyzer.analyze(), {})

    def test_retraction_does_not_touch_other_groups(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        f1 = self.record("ёлка", "высота", "42", "src-a", va)
        self.record("ёлка", "высота", "43", "src-b", vb)
        self.record("кот", "вес", "4", "src-a", va)
        self.record("кот", "вес", "5", "src-b", vb)
        self.facts.retract(f1)
        # ёлка no longer conflicts; кот still does
        conflicts = self.analyzer.analyze()
        self.assertEqual(list(conflicts), [("кот", "вес")])


class TestDecisions(AnalyzerTestBase):
    """Explicit decisions are reported, never applied implicitly."""

    def _two_values(self):
        va = self.mem.put("src-a", BODY_A)
        vb = self.mem.put("src-b", BODY_B)
        f1 = self.book.confirm("src-a", va, 1, "ёлка", "высота",
                               "42", "2024-01-01", 0.9)
        f2 = self.book.confirm("src-b", vb, 1, "ёлка", "высота",
                               "43", "2024-01-01", 0.9)
        rows = self.book.groups()[("ёлка", "высота")]
        return f1, f2, rows

    def test_unresolved_conflict_is_open(self):
        self._two_values()
        conflicts = self.analyzer.analyze()
        self.assertFalse(conflicts[("ёлка", "высота")].resolved)
        self.assertEqual(len(self.analyzer.open_conflicts()), 1)

    def test_decision_marks_group_resolved(self):
        f1, f2, rows = self._two_values()
        self.mem.db.commit()  # Book.resolve leaves an open transaction
        self.book.resolve(rows, choose=f1, reason="решение")
        self.mem.db.commit()
        conflict = self.analyzer.analyze()[("ёлка", "высота")]
        self.assertTrue(conflict.resolved)
        self.assertEqual(conflict.winner, f1)
        self.assertEqual(conflict.reason, "решение")
        self.assertEqual(self.analyzer.open_conflicts(), [])

    def test_latest_decision_wins(self):
        f1, f2, rows = self._two_values()
        self.mem.db.commit()
        self.book.resolve(rows, choose=f1, reason="первое")
        self.mem.db.commit()
        self.book.resolve(rows, choose=f2, reason="второе")
        self.mem.db.commit()
        conflict = self.analyzer.analyze()[("ёлка", "высота")]
        self.assertEqual(conflict.winner, f2)
        self.assertEqual(conflict.reason, "второе")

    def test_resolved_group_summary_counts(self):
        f1, f2, rows = self._two_values()
        self.mem.db.commit()
        self.book.resolve(rows, choose=f1, reason="решение")
        self.mem.db.commit()
        summary = self.analyzer.summary()
        self.assertEqual(summary["groups"], 1)
        self.assertEqual(summary["open"], 0)
        self.assertEqual(summary["resolved"], 1)

    def test_retracting_the_winner_removes_the_group_entirely(self):
        # a decision stays recorded, but with the winner retracted only one
        # value is live, so the group no longer conflicts at all
        f1, f2, rows = self._two_values()
        self.mem.db.commit()
        self.book.resolve(rows, choose=f1, reason="решение")
        self.mem.db.commit()
        self.facts.retract(f1)
        self.assertEqual(self.analyzer.analyze(), {})


class TestIsolation(AnalyzerTestBase):
    """Two books sharing one file never see each other's conflicts."""

    def test_two_books_on_one_file_are_isolated(self):
        other = Memory(self.path, "u")
        self.addCleanup(other.close)
        vo = other.put("src-x", DOC)
        Facts(other).record("кот", "вес", "4", "src-x", vo, 1)
        Facts(other).record("кот", "вес", "5", "src-x", vo, 1)
        v = self.put("src-a")
        self.record("кот", "вес", "4", "src-a", v)
        self.record("кот", "вес", "5", "src-a", v)
        # both books conflict, but each only sees its own facts
        self.assertEqual(list(self.analyzer.analyze()), [("кот", "вес")])
        other_analyzer = ConflictAnalyzer(other)
        self.assertEqual(list(other_analyzer.analyze()), [("кот", "вес")])
        self.assertEqual(other_analyzer.summary()["groups"], 1)

    def test_book_without_conflicts_reports_nothing(self):
        other = Memory(self.path, "u")
        self.addCleanup(other.close)
        vo = other.put("src-x", DOC)
        Facts(other).record("кот", "вес", "4", "src-x", vo, 1)
        self.assertEqual(ConflictAnalyzer(other).summary()["groups"], 0)


class TestSummaryAndOutput(AnalyzerTestBase):
    """Aggregated counts, ordering and serialisation."""

    def _mixed_book(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        vc = self.put("src-c")
        # numeric medium: two values, two sources
        self.record("ёлка", "высота", "42", "src-a", va)
        self.record("ёлка", "высота", "43", "src-b", vb)
        # textual low: two values, one source
        self.record("кот", "порода", "кот", "src-a", va)
        self.record("кот", "порода", "пёс", "src-a", va)
        # temporal high: three values, three sources
        self.record("ёлка", "дата", "2024-01-01", "src-a", va)
        self.record("ёлка", "дата", "2024-06-15", "src-b", vb)
        self.record("ёлка", "дата", "2025-01-01", "src-c", vc)

    def test_summary_counts(self):
        self._mixed_book()
        summary = self.analyzer.summary()
        self.assertEqual(summary["groups"], 3)
        self.assertEqual(summary["open"], 3)
        self.assertEqual(summary["resolved"], 0)
        self.assertEqual(summary["by_kind"],
                         {"numeric": 1, "temporal": 1, "textual": 1})
        self.assertEqual(summary["by_severity"],
                         {"low": 1, "medium": 1, "high": 1})

    def test_analyze_keys_sorted(self):
        self._mixed_book()
        self.assertEqual(list(self.analyzer.analyze()),
                         sorted(self.analyzer.analyze()))

    def test_open_conflicts_ordered_by_group(self):
        self._mixed_book()
        pairs = [(c.subject, c.key) for c in self.analyzer.open_conflicts()]
        self.assertEqual(pairs, sorted(pairs))

    def test_analyze_is_deterministic(self):
        self._mixed_book()
        first = self.analyzer.analyze()
        second = self.analyzer.analyze()
        self.assertEqual(first, second)

    def test_reflects_new_facts_immediately(self):
        v = self.put("src-a")
        self.record("ёлка", "высота", "42", "src-a", v)
        self.assertEqual(self.analyzer.analyze(), {})
        self.record("ёлка", "высота", "43", "src-a", v)
        self.assertEqual(len(self.analyzer.analyze()), 1)

    def test_to_dict_is_json_serialisable(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        self.record("ёлка", "высота", "42", "src-a", va)
        self.record("ёлка", "высота", "43", "src-b", vb)
        conflict = self.analyzer.analyze()[("ёлка", "высота")]
        dumped = json.dumps(conflict.to_dict(), ensure_ascii=False,
                            sort_keys=True)
        self.assertIn("ёлка", dumped)
        self.assertIsInstance(conflict.to_dict(), dict)

    def test_conflict_is_frozen(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        self.record("ёлка", "высота", "42", "src-a", va)
        self.record("ёлка", "высота", "43", "src-b", vb)
        conflict = self.analyzer.analyze()[("ёлка", "высота")]
        with self.assertRaises(Exception):
            conflict.subject = "другое"

    def test_report_matches_analyze(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        self.record("ёлка", "высота", "42", "src-a", va)
        self.record("ёлка", "высота", "43", "src-b", vb)
        self.assertEqual(self.analyzer.report("ёлка", "высота"),
                         self.analyzer.analyze()[("ёлка", "высота")])

    def test_report_of_non_conflicting_group_is_none(self):
        v = self.put("src-a")
        self.record("ёлка", "высота", "42", "src-a", v)
        self.assertIsNone(self.analyzer.report("ёлка", "высота"))

    def test_row_ids_are_sorted_and_complete(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        ids = [self.record("ёлка", "высота", "42", "src-a", va),
               self.record("ёлка", "высота", "43", "src-b", vb),
               self.record("ёлка", "высота", "44", "src-a", va)]
        conflict = self.analyzer.analyze()[("ёлка", "высота")]
        self.assertEqual(list(conflict.row_ids), sorted(ids))


if __name__ == "__main__":
    unittest.main()