# SPDX-License-Identifier: AGPL-3.0-only
import tempfile
import unittest
from pathlib import Path

from knit.facts import Facts
from knit.memory import Memory


class CurrentVersionsOnly(unittest.TestCase):
    """list_facts shows only current versions by default, history on request."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "facts.sqlite"
        self.mem = Memory(self.path, "A")
        self.addCleanup(self.mem.close)
        self.facts = Facts(self.mem)

    def test_version_change_hides_the_superseded_fact_by_default(self):
        # A fact citing v1 is live while v1 is the current version...
        self.mem.put("черновик", "первая редакция\nвторая строка")
        fid = self.facts.record("отки", "перепонок", "много", "черновик", 1, 1)
        self.assertEqual(len(self.facts.list_facts("отки", "перепонок")), 1)
        # ...but a version change supersedes it: the default view goes empty,
        # while the audit view still shows the superseded fact.
        self.mem.put("черновик", "первая редакция\nвторая строка\nтретья")
        self.assertEqual(self.facts.list_facts("отки", "перепонок"), [])
        history = self.facts.list_facts("отки", "перепонок", include_history=True)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["id"], fid)
        self.assertEqual(history[0]["version"], 1)
        self.assertIsNone(history[0]["retracted_utc"])
        # A fact citing the new current version is visible by default again.
        self.facts.record("отки", "перепонок", "ещё больше", "черновик", 2, 1)
        self.assertEqual(len(self.facts.list_facts("отки", "перепонок")), 1)
        self.assertEqual(len(self.facts.list_facts("отки", "перепонок",
                                                   include_history=True)), 2)

    def test_retract_keeps_the_row_and_hides_it_from_the_default_view(self):
        # Error/boundary: retract rejects non-positive and non-integer ids.
        self.mem.put("doc", "строка")
        fid = self.facts.record("s", "k", "v", "doc", 1, 1)
        with self.assertRaises(ValueError):
            self.facts.retract(0)
        with self.assertRaises(ValueError):
            self.facts.retract("1")
        with self.assertRaises(ValueError):
            self.facts.retract(True)
        # An unknown id is a no-op, not an error.
        self.assertFalse(self.facts.retract(fid + 100))
        # First retract performs the marking and returns True...
        self.assertTrue(self.facts.retract(fid))
        # ...repeated calls are idempotent: no new row, first timestamp kept.
        self.assertFalse(self.facts.retract(fid))
        self.assertFalse(self.facts.retract(fid))
        history = self.facts.list_facts("s", "k", include_history=True)
        self.assertEqual(len(history), 1)  # the row is never deleted
        self.assertEqual(history[0]["id"], fid)
        self.assertIsNotNone(history[0]["retracted_utc"])
        self.assertTrue(history[0]["retracted_utc"].endswith("+00:00"))
        # The default view hides the retracted fact, the audit view keeps it.
        self.assertEqual(self.facts.list_facts("s", "k"), [])
        self.assertEqual(len(self.facts.list_facts("s", "k",
                                                   include_history=True)), 1)


class RetractIsIsolatedPerBook(unittest.TestCase):
    """A retraction in one book never touches another book's facts."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "facts.sqlite"
        self.mem = Memory(self.path, "A")
        self.addCleanup(self.mem.close)
        self.facts = Facts(self.mem)

    def test_retract_in_one_book_does_not_leak_into_another(self):
        self.mem.put("doc", "строка")
        fid = self.facts.record("s", "k", "v", "doc", 1, 1)
        other_mem = Memory(self.path, "B")
        self.addCleanup(other_mem.close)
        other_facts = Facts(other_mem)
        # Books are isolated: B needs its own copy of the source before a fact
        # in B can cite it (record validates against this book only).
        other_mem.put("doc", "строка")
        other_fid = other_facts.record("s", "k", "v", "doc", 1, 1)
        # Retracting in book B leaves book A's fact live and vice versa.
        self.assertTrue(other_facts.retract(other_fid))
        self.assertEqual(other_facts.list_facts("s", "k"), [])
        self.assertEqual(len(self.facts.list_facts("s", "k")), 1)
        # Book A cannot retract a fact that belongs to book B...
        self.assertFalse(self.facts.retract(other_fid))
        # ...and B's retraction does not leak into A's audit view.
        audit = self.facts.list_facts("s", "k", include_history=True)
        self.assertEqual(len(audit), 1)
        self.assertIsNone(audit[0]["retracted_utc"])
        # After retracting in A, both books stay independent.
        self.assertTrue(self.facts.retract(fid))
        self.assertEqual(self.facts.list_facts("s", "k"), [])
        self.assertEqual(len(other_facts.list_facts("s", "k",
                                                    include_history=True)), 1)


if __name__ == "__main__":
    unittest.main()