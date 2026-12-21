# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 1: regression tests for the existing verified memory layer.

These tests exercise the *public* APIs of ``knit.memory.Memory``,
``knit.research.Book`` and ``knit.facts.Facts`` without modifying them.
Every test uses a temporary SQLite file and closes all connections.
"""
import os
import tempfile
import unittest

from knit.memory import Memory
from knit.research import Book

DOC_A = (
    "Елочка стоит 42 метра\n"
    "Кот спит на подоконнике\n"
    "Собака бегает 10 километров\n"
)
DOC_B = (
    "Елочка стоит 43 метра\n"
    "Пёс бежит 10 километров\n"
)


class MemoryTestBase(unittest.TestCase):
    """Temporary database, book ``t``, automatic connection cleanup."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "mem.sqlite")
        self.mem = self.open_memory(book="t")
        self.book = Book(self.mem)

    def open_memory(self, book="t", path=None):
        """Open a Memory on the temporary file and track it for cleanup."""
        mem = Memory(path or self.path, book)
        self.addCleanup(mem.close)
        return mem

    def seed(self, name="src", body=DOC_A):
        """Store one source and return its version."""
        return self.mem.put(name, body)

    def _conflict(self):
        """Create two sources that contradict on (елочка, высота)."""
        self.mem.put("a", DOC_A)
        self.mem.put("b", DOC_B)
        self.book.confirm(
            "a", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.9)
        self.book.confirm(
            "b", 1, 1, "елочка", "высота", "43", "2024-01-16", 0.9)
        return self.book.groups()[("елочка", "высота")]


class TestConfirmSuccess(MemoryTestBase):
    def test_confirm_with_valid_evidence(self):
        self.seed()
        fid = self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.9)
        self.assertIsInstance(fid, int)
        self.assertGreaterEqual(fid, 1)
        state = self.book.inspect("елочка", "высота")
        self.assertEqual(state["status"], "supported")
        self.assertEqual(state["value"], "42")
        self.assertEqual(state["current"], fid)

    def test_confirm_boundary_confidence_values(self):
        self.seed()
        lo = self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0)
        hi = self.book.confirm(
            "src", 1, 3, "собака", "дистанция", "10", "2024-01-15", 1)
        self.assertGreaterEqual(lo, 1)
        self.assertGreaterEqual(hi, 1)

    def test_confirm_subject_key_are_casefolded(self):
        self.seed()
        self.book.confirm(
            "src", 1, 1, "Елочка", "Высота", "42", "2024-01-15", 0.5)
        state = self.book.inspect("ЕЛОЧКА", "высота")
        self.assertEqual(state["status"], "supported")
        self.assertEqual(state["subject"], "елочка")
        self.assertEqual(state["key"], "высота")

    def test_confirm_on_second_line(self):
        self.seed()
        fid = self.book.confirm(
            "src", 1, 2, "кот", "место", "спит", "2024-01-15", 0.5)
        self.assertEqual(
            self.book.inspect("кот", "место")["status"], "supported")
        self.assertGreaterEqual(fid, 1)

    def test_confirm_quote_is_returned_by_inspect(self):
        self.seed()
        self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.5)
        state = self.book.inspect("елочка", "высота")
        self.assertEqual(state["facts"][0]["quote"], DOC_A.splitlines()[0])


class TestConfirmValidation(MemoryTestBase):
    def test_confirm_rejects_confidence_above_one(self):
        self.seed()
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 1.5)

    def test_confirm_rejects_negative_confidence(self):
        self.seed()
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 1, 1, "елочка", "высота", "42", "2024-01-15", -0.1)

    def test_confirm_rejects_non_numeric_confidence(self):
        self.seed()
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 1, 1, "елочка", "высота", "42", "2024-01-15", "abc")

    def test_confirm_rejects_nan_confidence(self):
        self.seed()
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 1, 1, "елочка", "высота", "42", "2024-01-15", "nan")

    def test_confirm_rejects_invalid_date(self):
        self.seed()
        for day in ("не дата", "2024-13-01", "2024-02-30", ""):
            with self.assertRaises(ValueError):
                self.book.confirm(
                    "src", 1, 1, "елочка", "высота", "42", day, 0.5)

    def test_confirm_rejects_missing_source(self):
        self.seed()
        with self.assertRaises(ValueError) as ctx:
            self.book.confirm(
                "нет-такого", 1, 1, "елочка", "высота",
                "42", "2024-01-15", 0.5)
        self.assertIn("stale source", str(ctx.exception))

    def test_confirm_rejects_unknown_version(self):
        self.seed()
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 99, 1, "елочка", "высота", "42", "2024-01-15", 0.5)

    def test_confirm_rejects_line_out_of_range(self):
        self.seed()
        for line in (0, -1, 4):
            with self.assertRaises(ValueError):
                self.book.confirm(
                    "src", 1, line, "елочка", "высота", "42",
                    "2024-01-15", 0.5)

    def test_confirm_requires_evidence_on_cited_line(self):
        self.seed()
        # value "42" lives on line 1, not on line 2
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 1, 2, "елочка", "высота", "42",
                "2024-01-15", 0.5)

    def test_confirm_rejects_value_absent_from_line(self):
        self.seed()
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 1, 1, "елочка", "высота", "99",
                "2024-01-15", 0.5)

    def test_confirm_rejects_value_inside_longer_word(self):
        self.seed()
        self.mem.put("nums", "142 метра\n")
        # "42" must not match inside "142" (word-boundary evidence check)
        with self.assertRaises(ValueError):
            self.book.confirm(
                "nums", 1, 1, "метра", "длина", "42", "2024-01-15", 0.5)

    def test_confirm_rejects_empty_fields(self):
        self.seed()
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 1, 1, "", "высота", "42", "2024-01-15", 0.5)
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 1, 1, "елочка", "", "42", "2024-01-15", 0.5)
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 1, 1, "елочка", "высота", "", "2024-01-15", 0.5)

    def test_confirm_rejects_overlong_fields(self):
        self.seed()
        long = "x" * 121
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 1, 1, long, "высота", "42", "2024-01-15", 0.5)

    def test_confirm_rejects_unprintable_subject(self):
        self.seed()
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 1, 1, "ело\nчка", "высота", "42",
                "2024-01-15", 0.5)

    def test_put_rejects_empty_source_or_body(self):
        with self.assertRaises(ValueError):
            self.mem.put("  ", DOC_A)
        with self.assertRaises(ValueError):
            self.mem.put("src", "   ")


class TestDuplicateConfirmation(MemoryTestBase):
    def test_duplicate_confirm_is_idempotent(self):
        self.seed()
        first = self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.9)
        second = self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.9)
        self.assertEqual(first, second)
        self.assertEqual(
            len(self.book.inspect("елочка", "высота")["facts"]), 1)

    def test_duplicate_confirm_with_other_confidence_raises(self):
        self.seed()
        self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.9)
        with self.assertRaises(ValueError) as ctx:
            self.book.confirm(
                "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.5)
        self.assertIn("metadata differs", str(ctx.exception))

    def test_duplicate_confirm_with_other_day_raises(self):
        self.seed()
        self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.9)
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 1, 1, "елочка", "высота", "42", "2024-02-01", 0.9)

    def test_put_same_body_returns_same_version(self):
        self.assertEqual(self.mem.put("src", DOC_A), 1)
        self.assertEqual(self.mem.put("src", DOC_A), 1)
        self.assertEqual(self.mem.put("src", DOC_B), 2)
        self.assertEqual([v for v, _ in self.mem.history("src")], [1, 2])


class TestConflictsAndDecisions(MemoryTestBase):
    def test_contradictory_facts_are_reported_as_conflict(self):
        rows = self._conflict()
        self.assertEqual(len(rows), 2)
        state = self.book.inspect("елочка", "высота")
        self.assertEqual(state["status"], "conflict")
        self.assertIsNone(state["current"])
        self.assertIsNone(state["value"])

    def test_explicit_resolution_marks_status_resolved(self):
        rows = self._conflict()
        winner = rows[1]["id"]
        result = self.book.choose(winner, "источник b свежее")
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["current"], winner)
        self.assertEqual(result["value"], "43")
        self.assertEqual(result["reason"], "источник b свежее")

    def test_resolution_is_visible_through_inspect(self):
        rows = self._conflict()
        winner = rows[0]["id"]
        self.book.choose(winner, "доверяем a")
        state = self.book.inspect("елочка", "высота")
        self.assertEqual(state["status"], "resolved")
        self.assertEqual(state["current"], winner)
        self.assertEqual(state["value"], "42")
        self.assertEqual(state["reason"], "доверяем a")

    def test_resolve_with_choose_requires_real_clash(self):
        self.seed()
        self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.5)
        rows = self.book.groups()[("елочка", "высота")]
        with self.assertRaises(ValueError):
            self.book.resolve(rows, choose=rows[0]["id"], reason="нет")

    def test_resolve_with_choose_requires_reason(self):
        rows = self._conflict()
        with self.assertRaises(ValueError):
            self.book.resolve(rows, choose=rows[0]["id"], reason="   ")

    def test_resolve_with_choose_rejects_foreign_id(self):
        rows = self._conflict()
        with self.assertRaises(ValueError):
            self.book.resolve(rows, choose=10**6, reason="чужой")

    def test_choose_rejects_inactive_fact(self):
        self.seed()
        with self.assertRaises(ValueError) as ctx:
            self.book.choose(10**6, "нет такого")
        self.assertIn("inactive fact", str(ctx.exception))


class TestStaleVersionsAndRetraction(MemoryTestBase):
    def test_facts_citing_stale_version_are_not_live(self):
        self.seed()
        self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.5)
        self.mem.put("src", DOC_B)  # now version 2 is current
        self.assertEqual(self.book.groups(), {})
        self.assertEqual(self.book.inspect("елочка", "высота")["status"],
                         "unknown")

    def test_confirm_with_stale_version_raises(self):
        self.seed()
        self.mem.put("src", DOC_B)
        with self.assertRaises(ValueError):
            self.book.confirm(
                "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.5)

    def test_facts_list_facts_hides_superseded_by_default(self):
        self.mem.put("src", DOC_A)
        fid = self.mem  # noqa: F841 (keep linter calm about unused)
        facts_rows = self.book.facts
        facts_rows.record("елочка", "высота", "42", "src", 1, 1)
        self.mem.put("src", DOC_B)
        self.assertEqual(facts_rows.list_facts("елочка", "высота"), [])
        history = facts_rows.list_facts("елочка", "высота", True)
        self.assertEqual(len(history), 1)
        self.assertIsNone(history[0]["retracted_utc"])

    def test_retract_removes_fact_from_groups(self):
        self.seed()
        fid = self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.5)
        self.assertTrue(self.book.facts.retract(fid))
        self.assertEqual(self.book.groups(), {})
        self.assertEqual(self.book.inspect("елочка", "высота")["status"],
                         "unknown")

    def test_retract_is_idempotent(self):
        self.seed()
        fid = self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.5)
        self.assertTrue(self.book.facts.retract(fid))
        self.assertFalse(self.book.facts.retract(fid))

    def test_reconfirm_retracted_fact_raises(self):
        self.seed()
        fid = self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.5)
        self.book.facts.retract(fid)
        with self.assertRaises(ValueError) as ctx:
            self.book.confirm(
                "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.5)
        self.assertIn("retracted", str(ctx.exception))

    def test_retract_rejects_invalid_ids(self):
        for bad in (0, -1, "1", None):
            with self.assertRaises(ValueError):
                self.book.facts.retract(bad)

    def test_retract_unknown_id_returns_false(self):
        self.assertFalse(self.book.facts.retract(10**6))

    def test_decision_invalidated_by_new_evidence(self):
        rows = self._conflict()
        winner = rows[0]["id"]
        self.book.choose(winner, "решение")
        self.assertEqual(
            self.book.inspect("елочка", "высота")["status"], "resolved")
        # a third, different value arrives -> the old decision no longer binds
        self.mem.put("c", "Елочка стоит 44 метра\n")
        self.book.confirm(
            "c", 1, 1, "елочка", "высота", "44", "2024-01-17", 0.5)
        state = self.book.inspect("елочка", "высота")
        self.assertEqual(state["status"], "conflict")
        self.assertIsNone(state["current"])

    def test_decision_invalidated_by_retraction_of_winner(self):
        rows = self._conflict()
        winner = rows[0]["id"]
        self.book.choose(winner, "решение")
        self.book.facts.retract(winner)
        state = self.book.inspect("елочка", "высота")
        # the winner is gone; only the remaining value is live again,
        # so the previous decision must not linger
        self.assertNotEqual(state["status"], "resolved")
        self.assertEqual(state["status"], "supported")


class TestIsolationAndPersistence(MemoryTestBase):
    def test_notebooks_do_not_leak_facts(self):
        self.seed()
        self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.5)
        other_mem = self.open_memory(book="other")
        other = Book(other_mem)
        self.assertEqual(other.groups(), {})
        self.assertEqual(other.inspect("елочка", "высота")["status"],
                         "unknown")
        self.assertEqual(other.facts.list_facts("елочка", "высота"), [])

    def test_notebooks_do_not_leak_sources(self):
        self.seed()
        other_mem = self.open_memory(book="other")
        other = Book(other_mem)
        self.assertEqual(other_mem.current(), [])
        self.assertEqual(other_mem.history("src"), [])

    def test_retract_cannot_cross_books(self):
        self.seed()
        fid = self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.5)
        other_mem = self.open_memory(book="other")
        other = Book(other_mem)
        self.assertFalse(other.facts.retract(fid))
        self.assertEqual(len(self.book.groups()), 1)

    def test_choose_cannot_cross_books(self):
        self.seed()
        fid = self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.5)
        other_mem = self.open_memory(book="other")
        other = Book(other_mem)
        with self.assertRaises(ValueError):
            other.choose(fid, "чужое решение")

    def test_data_persists_after_reopen(self):
        self.seed()
        fid = self.book.confirm(
            "src", 1, 1, "елочка", "высота", "42", "2024-01-15", 0.5)
        self.mem.put("src", DOC_B)
        self.mem.close()
        # remove from cleanup bookkeeping is unnecessary; closing twice is a
        # no-op for sqlite3 connections, so re-open a fresh one here
        mem2 = Memory(self.path, "t")
        self.addCleanup(mem2.close)
        book2 = Book(mem2)
        self.assertEqual(book2.inspect("елочка", "высота")["status"],
                         "unknown")  # stale version -> not live
        self.assertEqual(len(mem2.history("src")), 2)
        fid2 = book2.confirm(
            "src", 2, 1, "елочка", "высота", "43", "2024-01-15", 0.5)
        self.assertGreaterEqual(fid2, 1)
        self.assertEqual(book2.inspect("елочка", "высота")["status"],
                         "supported")
        self.assertGreaterEqual(fid, 1)

    def test_facts_record_validates_provenance(self):
        self.seed()
        facts = self.book.facts
        with self.assertRaises(ValueError):
            facts.record("елочка", "высота", "42", "нет", 1, 1)
        with self.assertRaises(ValueError):
            facts.record("елочка", "высота", "42", "src", 2, 1)
        with self.assertRaises(ValueError):
            facts.record("елочка", "высота", "42", "src", 1, 99)
        with self.assertRaises(ValueError):
            facts.record("елочка", "высота", "42", "src", 0, 1)

    def test_facts_resolve_statuses(self):
        self.seed()
        facts = self.book.facts
        self.assertEqual(facts.resolve("елочка", "высота")["status"],
                         "unknown")
        facts.record("елочка", "высота", "42", "src", 1, 1)
        self.assertEqual(facts.resolve("елочка", "высота")["status"],
                         "supported")
        self.mem.put("other", "Елочка стоит 43 метра\n")
        facts.record("елочка", "высота", "43", "other", 1, 1)
        self.assertEqual(facts.resolve("елочка", "высота")["status"],
                         "conflict")


if __name__ == "__main__":
    unittest.main()