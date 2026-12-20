# SPDX-License-Identifier: AGPL-3.0-only
import tempfile
import unittest
from pathlib import Path

from knit.facts import Facts
from knit.memory import Memory


class ResolveStatusAndConflict(unittest.TestCase):
    """resolve() classifies live facts: unknown / supported / conflict."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "facts.sqlite"
        self.mem = Memory(self.path, "A")
        self.addCleanup(self.mem.close)
        self.facts = Facts(self.mem)

    def test_repeat_keeps_supported_and_two_values_make_a_conflict(self):
        # Boundary: an untouched pair resolves as unknown with no facts.
        self.assertEqual(self.facts.resolve("отки", "перепонок"),
                         {"status": "unknown", "facts": []})
        self.mem.put("черновик", "первая редакция\nвторая строка")
        first = self.facts.record("отки", "перепонок", "много",
                                  "черновик", 1, 1)
        # Повтор: the exact same record is idempotent (same id, one row)...
        self.assertEqual(self.facts.record("отки", "перепонок", "много",
                                           "черновик", 1, 1), first)
        result = self.facts.resolve("отки", "перепонок")
        self.assertEqual(result["status"], "supported")
        self.assertEqual(len(result["facts"]), 1)
        self.assertEqual(result["facts"][0]["id"], first)
        self.assertEqual(result["facts"][0]["value"], "много")
        # Разные значения не затирай: the second, distinct value is kept
        # as an extra live fact and flips the status to conflict...
        second = self.facts.record("отки", "перепонок", "мало",
                                   "черновик", 1, 2)
        self.assertNotEqual(first, second)
        result = self.facts.resolve("отки", "перепонок")
        self.assertEqual(result["status"], "conflict")
        self.assertEqual([f["value"] for f in result["facts"]],
                         ["много", "мало"])
        # ...and repeating either record afterwards still does not hide it.
        self.facts.record("отки", "перепонок", "мало", "черновик", 1, 2)
        self.assertEqual(self.facts.resolve("отки", "перепонок")["status"],
                         "conflict")

    def test_retraction_resolves_the_status_back(self):
        self.mem.put("doc", "строка")
        a = self.facts.record("s", "k", "v1", "doc", 1, 1)
        b = self.facts.record("s", "k", "v2", "doc", 1, 1)
        self.assertEqual(self.facts.resolve("s", "k")["status"], "conflict")
        # Отзыв: retracting one side of a conflict leaves a single live value.
        self.assertTrue(self.facts.retract(b))
        result = self.facts.resolve("s", "k")
        self.assertEqual(result["status"], "supported")
        self.assertEqual([f["id"] for f in result["facts"]], [a])
        # Repeated retract is a no-op and changes nothing.
        self.assertFalse(self.facts.retract(b))
        self.assertEqual(self.facts.resolve("s", "k")["status"], "supported")
        # Retracting the last live fact returns the pair to unknown, while
        # the audit trail keeps both rows.
        self.assertTrue(self.facts.retract(a))
        self.assertEqual(self.facts.resolve("s", "k"),
                         {"status": "unknown", "facts": []})
        self.assertEqual(len(self.facts.list_facts("s", "k",
                                                   include_history=True)), 2)

    def test_resolve_rejects_empty_identifiers(self):
        # Error/boundary: resolve validates subject/key like record does.
        with self.assertRaises(ValueError):
            self.facts.resolve("", "k")
        with self.assertRaises(ValueError):
            self.facts.resolve("   ", "k")
        with self.assertRaises(ValueError):
            self.facts.resolve("s", "")
        with self.assertRaises(ValueError):
            self.facts.resolve(None, "k")
        # A valid lookup of an unknown pair is not an error, just unknown.
        self.assertEqual(self.facts.resolve("нет", "такого")["status"],
                         "unknown")


class ResolveConflictIsPerBook(unittest.TestCase):
    """A conflict in one book never leaks into another book's resolution."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "facts.sqlite"
        self.mem = Memory(self.path, "A")
        self.addCleanup(self.mem.close)
        self.facts = Facts(self.mem)

    def test_conflict_stays_inside_its_own_book(self):
        self.mem.put("doc", "строка")
        self.facts.record("s", "k", "v1", "doc", 1, 1)
        self.assertEqual(self.facts.resolve("s", "k")["status"], "supported")
        other_mem = Memory(self.path, "B")
        self.addCleanup(other_mem.close)
        other_facts = Facts(other_mem)
        other_mem.put("doc", "строка")
        other_facts.record("s", "k", "v1", "doc", 1, 1)
        # A distinct value in book B creates a conflict there...
        other_facts.record("s", "k", "v2", "doc", 1, 1)
        self.assertEqual(other_facts.resolve("s", "k")["status"], "conflict")
        self.assertEqual(len(other_facts.list_facts("s", "k")), 2)
        # ...while book A still sees a single supported value.
        result = self.facts.resolve("s", "k")
        self.assertEqual(result["status"], "supported")
        self.assertEqual([f["value"] for f in result["facts"]], ["v1"])


if __name__ == "__main__":
    unittest.main()