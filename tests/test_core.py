# SPDX-License-Identifier: AGPL-3.0-only
import tempfile
import unittest
from pathlib import Path
from knit.memory import Memory
from knit.search import answer
from knit.bench import run


class Core(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "data.sqlite"
        self.mem = Memory(self.path, "A")
        self.addCleanup(self.mem.close)

    def test_isolation(self):
        self.mem.put("doc", "Факт")
        other = Memory(self.path, "B")
        self.addCleanup(other.close)
        self.assertEqual(other.current(), [])
        self.assertEqual(other.history("doc"), [])

    def test_restart(self):
        self.mem.put("doc", "Факт")
        self.mem.close()
        reopened = Memory(self.path, "A")
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.current(), [("doc", 1, "Факт")])

    def test_revision(self):
        for text, version in [("альфа", 1), ("альфа", 1), ("бета", 2)]:
            self.assertEqual(self.mem.put("doc", text), version)
        self.assertEqual(self.mem.history("doc"), [(1, "альфа"), (2, "бета")])
        self.assertFalse(answer(self.mem, "альфа")["citations"])

    def test_reference(self):
        self.mem.put("doc", "Первая\nВторая строка")
        self.assertEqual(answer(self.mem, "вторая")["citations"][0],
                         dict(source="doc", line=2, version=1, quote="Вторая строка", matches=1))

    def test_modes(self):
        self.mem.put("doc", "слово")
        self.assertFalse(answer(self.mem, "слово другое")["citations"])
        self.assertTrue(answer(self.mem, "слово другое", "system")["citations"])

    def test_visible_cases(self):
        for mode in ("baseline", "system"):
            rows = run(mode)["turns"]
            self.assertEqual([bool(x["citations"]) for x in rows],
                             [False, False, True, True, False, True])
            for row in rows:
                if row["citations"]:
                    self.assertIn("амёбы", row["answer"])
