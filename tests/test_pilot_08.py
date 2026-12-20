# SPDX-License-Identifier: AGPL-3.0-only
import tempfile
import unittest
from pathlib import Path

from knit.facts import Facts
from knit.memory import Memory


class FactStorage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "facts.sqlite"
        self.mem = Memory(self.path, "A")
        self.addCleanup(self.mem.close)
        self.facts = Facts(self.mem)

    def test_record_is_idempotent_and_keeps_provenance(self):
        self.mem.put("отки", "отки имеют перепонок\nвторая строка")
        first = self.facts.record("отки", "перепонок", "много", "отки", 1, 1)
        second = self.facts.record("отки", "перепонок", "много", "отки", 1, 1)
        self.assertIsInstance(first, int)
        # idempotency: repeating the exact same record returns the same id
        self.assertEqual(first, second)
        rows = self.facts.list_facts("отки", "перепонок")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["id"], first)
        self.assertEqual(row["book"], "A")
        self.assertEqual(row["subject"], "отки")
        self.assertEqual(row["key"], "перепонок")
        self.assertEqual(row["value"], "много")
        self.assertEqual(row["source"], "отки")
        self.assertEqual(row["version"], 1)
        self.assertEqual(row["line"], 1)
        # UTC observation date is stored and is genuinely UTC
        self.assertTrue(row["recorded_utc"].endswith("+00:00"))
        # a different value is a different fact, not a duplicate
        other = self.facts.record("отки", "перепонок", "мало", "отки", 1, 1)
        self.assertNotEqual(other, first)
        self.assertEqual(len(self.facts.list_facts("отки", "перепонок")), 2)

    def test_record_rejects_a_line_that_does_not_exist(self):
        # boundary/error: the cited source, version or line must be real
        self.mem.put("doc", "одна\nдве")
        with self.assertRaises(ValueError):
            self.facts.record("s", "k", "v", "doc", 1, 3)  # only 2 lines
        with self.assertRaises(ValueError):
            self.facts.record("s", "k", "v", "ghost", 1, 1)  # unknown source
        with self.assertRaises(ValueError):
            self.facts.record("s", "k", "v", "doc", 9, 1)  # unknown version
        with self.assertRaises(ValueError):
            self.facts.record("s", "k", "v", "doc", 1, 0)  # line below 1
        # a real line is accepted
        self.assertIsInstance(self.facts.record("s", "k", "v", "doc", 1, 2), int)

    def test_facts_are_isolated_per_book(self):
        self.mem.put("doc", "строка")
        self.facts.record("s", "k", "v", "doc", 1, 1)
        other_mem = Memory(self.path, "B")
        self.addCleanup(other_mem.close)
        other_facts = Facts(other_mem)
        # book B sees neither the facts of book A nor its sources
        self.assertEqual(other_facts.list_facts("s", "k"), [])
        with self.assertRaises(ValueError):
            other_facts.record("s", "k", "v", "doc", 1, 1)


class FactRestart(unittest.TestCase):
    def test_facts_survive_a_restart(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "facts.sqlite"
        mem = Memory(path, "A")
        facts = Facts(mem)
        mem.put("doc", "первая\nвторая")
        fid = facts.record("s", "k", "v", "doc", 1, 2)
        mem.close()
        # reopening the file keeps the fact and its provenance intact
        reopened = Memory(path, "A")
        self.addCleanup(reopened.close)
        rows = Facts(reopened).list_facts("s", "k")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], fid)
        self.assertEqual(rows[0]["source"], "doc")
        self.assertEqual(rows[0]["version"], 1)
        self.assertEqual(rows[0]["line"], 2)
        self.assertEqual(rows[0]["value"], "v")
        self.assertTrue(rows[0]["recorded_utc"].endswith("+00:00"))


if __name__ == "__main__":
    unittest.main()