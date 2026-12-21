# SPDX-License-Identifier: AGPL-3.0-only
import tempfile
import unittest

from knit.memory import Memory
from knit.research import Book
from knit.memory_context import MemoryContext
from knit.mi_summary import summarize
from knit.mi_related import related
from knit.mi_provenance import build
from knit.mi_export import snapshot
from knit.mi_timeline import timeline

LONG = "ventral tegmental area"
A = "VTA dopamine neurons make up 65% of cells"
B = "In the ventral tegmental area, 55% of neurons are dopaminergic"


class Synonyms(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = tmp.name + "/test.db"
        self.b = self.open("one")

    def open(self, name):
        m = Memory(self.path, name)
        self.addCleanup(m.close)
        return Book(m)

    def put(self, source, text, subject, value, **kw):
        v = self.b.mem.put(source, text)
        return self.b.confirm(source, v, 1, subject, "share", value,
                              "2026-12-21", 0.9, **kw)

    def pair(self):
        self.put("a", A, "vta", "65%")
        return self.put("b", B, LONG, "55%")

    def test_literal_mentions(self):
        self.put("a", A, "vta", "65%")
        self.put("b", B, "vta", "55%", mention=LONG)
        result = self.b.inspect("VTA", "share")
        self.assertEqual(result["status"], "conflict")
        self.assertEqual([r["quote"] for r in result["facts"]], [A, B])
        self.assertEqual(result["facts"][1]["mention"], LONG)

    def test_invalid_mentions(self):
        for kw in [dict(mention="TA"), dict(value_mention="5%"), dict(mention="")]:
            with self.assertRaises(ValueError):
                self.put("a", A, "vta", "65%", **kw)
        self.assertFalse(self.b.groups())

    def test_views_and_search(self):
        fid = self.pair()
        self.b.add_alias(LONG, "VTA", "same region")
        self.assertEqual(self.b.subjects(), [dict(subject="vta", aliases=[LONG], keys=["share"])])
        self.assertEqual(self.b.inspect(LONG, "share")["status"], "conflict")
        self.assertEqual(summarize(self.b, LONG)["keys"][0]["status"], "conflict")
        self.assertEqual(len(build(self.b)["entities"]), 1)
        self.assertEqual(len(snapshot(self.b)["conflicts"]), 1)
        self.assertEqual(len(timeline(self.b, LONG, "share")), 2)
        ctx = MemoryContext(self.b)
        self.assertFalse(ctx.build("VTA")["items"])
        self.assertFalse(related(self.b, LONG))
        self.b.choose(fid, "review")
        self.assertEqual([r["quote"] for r in ctx.build("VTA")["items"]], [B])
        self.assertEqual(related(self.b, LONG)[0]["value"], "55%")
        self.assertTrue(timeline(self.b, "vta", "share")[-1]["valid"])
        self.b.remove_alias(LONG, "correction")
        self.assertEqual(len(self.b.groups()), 2)
        self.assertEqual(self.b.inspect("vta", "share")["status"], "supported")
        self.b.add_alias(LONG, "vta", "review again")
        self.assertEqual(self.b.inspect("vta", "share")["status"], "conflict")
        self.assertFalse(timeline(self.b, LONG, "share")[-1]["valid"])

    def test_object_mentions(self):
        self.put("x", "VTA projects to NAc", "vta", "nucleus accumbens", value_mention="NAc")
        self.assertEqual(self.b.inspect("vta", "share")["facts"][0]["value_mention"], "NAc")

    def test_value_alias(self):
        self.put("x", "VTA projects to NAc", "vta", "NAc")
        self.put("y", "VTA projects to nucleus accumbens", "vta", "nucleus accumbens")
        self.b.add_alias("nucleus accumbens", "NAc", "name")
        self.assertEqual(self.b.inspect("vta", "share")["status"], "supported")
        self.b.remove_alias("nucleus accumbens", "split")
        self.assertEqual(self.b.inspect("vta", "share")["status"], "conflict")

    def test_equivalent_numbers(self):
        for n, value in enumerate(["65,5%", "65.5 %", "65.5%"]):
            self.put(str(n), "VTA " + value, "vta", value)
        self.assertEqual(self.b.inspect("vta", "share")["status"], "supported")
        self.assertEqual(len(build(self.b)["claims"]), 1)

    def test_scope_and_history(self):
        self.b.add_alias(LONG, "VTA", "name")
        self.assertFalse(self.open("other").aliases())
        self.assertEqual(self.open("one").canonical(LONG), "vta")
        self.b.remove_alias(LONG, "split")
        self.assertEqual([r["action"] for r in self.b.alias_history()], ["add", "remove"])

    def test_bad_alias(self):
        self.b.add_alias(LONG, "VTA", "name")
        for a, c, r in [("vta", LONG, "cycle"), ("x", "X", "self"), ("x", "vta", " ")]:
            with self.assertRaises(ValueError):
                self.b.add_alias(a, c, r)
