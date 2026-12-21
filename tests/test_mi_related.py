# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 12: tests for ``knit.mi_related``.

Every database test uses a temporary SQLite file and closes all connections.
The view is read-only: these tests never mutate existing modules.
"""
import json
import os
import tempfile
import unittest

from knit.memory import Memory
from knit.mi_related import related
from knit.research import Book

# bodies for ``Book.confirm``-based tests: the cited line must contain the
# subject and the value, so the sources carry them explicitly
BODY_ELKA = "ёлка 42\nстарое значение\n"
BODY_BELYI = "ёлка белый\n"
BODY_43 = "ёлка 43\n"
BODY_SNEG = "снежинка 42\n"
BODY_SHARED = "ёлка 42 снежинка 42\n"


class RelatedTestBase(unittest.TestCase):
    """Temporary database, book ``t``, automatic connection cleanup."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "mem.sqlite")
        self.mem = Memory(self.path, "t")
        self.addCleanup(self.mem.close)
        self.book = Book(self.mem)

    def put(self, name, body):
        """Store a source and return its version number."""
        return self.mem.put(name, body)

    def confirm(self, source, version, line, subject, key, value,
                day="2024-01-01", confidence=1.0):
        """Confirm a fact and return its id."""
        return self.book.confirm(source, version, line,
                                 subject, key, value, day, confidence)

    def snapshot(self):
        """Full database state, for read-only comparisons."""
        return [
            list(self.mem.db.execute(sql))
            for sql in (
                "SELECT id,book,subject,key,value,source,version,line,"
                "recorded_utc,retracted_utc FROM facts ORDER BY id",
                "SELECT fid,day,confidence FROM verified ORDER BY fid",
                "SELECT book,members,winner,reason FROM decisions",
                "SELECT book,name,version,body FROM sources ORDER BY name",
            )
        ]


class TestValidation(unittest.TestCase):
    """``related`` rejects bad arguments with clear errors."""

    def test_non_book_raises_type_error(self):
        mem = Memory(":memory:", "t")
        self.addCleanup(mem.close)
        for bad in (None, "t", 42, object(), mem):
            with self.assertRaises(TypeError):
                related(bad, "ёлка")

    def test_non_str_question_raises_type_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(os.path.join(tmp, "mem.sqlite"), "t")
            self.addCleanup(mem.close)
            book = Book(mem)
            for bad in (None, 42, ["ёлка"], b"42"):
                with self.assertRaises(TypeError):
                    related(book, bad)

    def test_invalid_limit_raises_value_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(os.path.join(tmp, "mem.sqlite"), "t")
            self.addCleanup(mem.close)
            book = Book(mem)
            for bad in (0, -1, 1.5, "5", True, False, None):
                with self.assertRaises(ValueError):
                    related(book, "ёлка", bad)


class TestSeeds(RelatedTestBase):
    """BM25 retrieval over the current evidence of one book."""

    def setUp(self):
        super().setUp()
        self.version = self.put("a", BODY_ELKA)
        self.fid = self.confirm("a", self.version, 1,
                                "ёлка", "размер", "42")

    def test_seed_shape(self):
        rows = related(self.book, "ёлка 42")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["subject"], "ёлка")
        self.assertEqual(row["key"], "размер")
        self.assertEqual(row["value"], "42")
        self.assertEqual(row["status"], "supported")
        self.assertEqual(row["reason"], "")
        self.assertEqual(row["depth"], 0)
        self.assertIsNone(row["via"])
        self.assertEqual(row["evidence"], [{
            "source": "a", "version": 1, "line": 1,
            "quote": "ёлка 42", "date": "2024-01-01",
            "confidence": 1.0,
        }])

    def test_empty_book(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(os.path.join(tmp, "mem.sqlite"), "t")
            self.addCleanup(mem.close)
            self.assertEqual(related(Book(mem), "ёлка"), [])

    def test_no_overlap_question(self):
        self.assertEqual(related(self.book, "привет мир"), [])

    def test_empty_and_whitespace_questions(self):
        self.assertEqual(related(self.book, ""), [])
        self.assertEqual(related(self.book, "   \n\t "), [])

    def test_casefold_question_matches(self):
        canonical = related(self.book, "ёлка 42")
        self.assertEqual(related(self.book, "ЁЛКА 42"), canonical)

    def test_value_retrieves_the_slot(self):
        # the values are part of the label: a question carrying only the
        # value still retrieves the slot
        self.assertEqual(len(related(self.book, "42")), 1)

    def test_key_retrieves_the_slot(self):
        self.assertEqual(len(related(self.book, "размер")), 1)

    def test_stronger_match_comes_first(self):
        # the question carries two tokens; the slot matching both scores
        # higher than the slot matching only the subject, and a longer
        # label only lowers the BM25 norm further
        version = self.put("b", "ёлка белый снег\n")
        self.confirm("b", version, 1, "ёлка", "цвет", "белый снег")
        rows = related(self.book, "ёлка 42")
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[0]["subject"], rows[0]["key"]),
                         ("ёлка", "размер"))
        self.assertEqual(rows[0]["depth"], 0)
        self.assertEqual(rows[1]["depth"], 0)

    def test_limit_truncates_the_result(self):
        version = self.put("b", BODY_BELYI)
        self.confirm("b", version, 1, "ёлка", "цвет", "белый")
        version = self.put("c", BODY_SNEG)
        self.confirm("c", version, 1, "снежинка", "размер", "42")
        self.assertEqual(len(related(self.book, "ёлка 42", limit=1)), 1)
        self.assertEqual(len(related(self.book, "ёлка 42", limit=2)), 2)
        self.assertEqual(len(related(self.book, "ёлка 42", limit=100)), 3)


class TestExpansion(RelatedTestBase):
    """Exactly one hop beyond the BM25 seeds, with an explained link."""

    def setUp(self):
        super().setUp()
        self.v_a = self.put("a", BODY_ELKA)
        self.fid_a = self.confirm("a", self.v_a, 1,
                                  "ёлка", "размер", "42")

    def test_shared_subject_expansion(self):
        # the question carries only the value, so the colour slot of the
        # same subject is linked by subject, not by BM25
        version = self.put("b", BODY_BELYI)
        self.confirm("b", version, 1, "ёлка", "цвет", "белый")
        rows = related(self.book, "42")
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[0]["subject"], rows[0]["key"]),
                         ("ёлка", "размер"))
        self.assertEqual(rows[0]["depth"], 0)
        self.assertEqual((rows[1]["subject"], rows[1]["key"]),
                         ("ёлка", "цвет"))
        self.assertEqual(rows[1]["depth"], 1)
        self.assertEqual(rows[1]["via"],
                         {"type": "shared-subject",
                          "seed": ["ёлка", "размер"]})

    def test_shared_key_expansion(self):
        # the question carries only the value; another subject keeps the
        # same key, so the link is shared-key
        version = self.put("b", "снежинка белый\n")
        self.confirm("b", version, 1, "снежинка", "размер", "белый")
        rows = related(self.book, "42")
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[1]["subject"], rows[1]["key"]),
                         ("снежинка", "размер"))
        self.assertEqual(rows[1]["depth"], 1)
        self.assertEqual(rows[1]["via"],
                         {"type": "shared-key",
                          "seed": ["ёлка", "размер"]})

    def test_shared_evidence_expansion(self):
        # one source line carries both claims: the shared
        # (source, version, line) links the two slots even though the
        # subject and the key both differ
        version = self.put("c", BODY_SHARED)
        self.confirm("c", version, 1, "ёлка", "размер", "42")
        self.confirm("c", version, 1, "снежинка", "цвет", "42")
        rows = related(self.book, "ёлка")
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[0]["subject"], rows[0]["key"]),
                         ("ёлка", "размер"))
        self.assertEqual(rows[0]["depth"], 0)
        self.assertEqual((rows[1]["subject"], rows[1]["key"]),
                         ("снежинка", "цвет"))
        self.assertEqual(rows[1]["depth"], 1)
        self.assertEqual(rows[1]["via"],
                         {"type": "shared-evidence",
                          "seed": ["ёлка", "размер"]})

    def test_seeds_are_never_expansions(self):
        # both slots match the question, so both are seeds: nothing is
        # reported twice and no expansion appears
        version = self.put("b", BODY_BELYI)
        self.confirm("b", version, 1, "ёлка", "цвет", "белый")
        rows = related(self.book, "ёлка 42")
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row["depth"] == 0 for row in rows))
        self.assertTrue(all(row["via"] is None for row in rows))


class TestPolicy(RelatedTestBase):
    """Blocked evidence is never reported, in any status."""

    def test_retracted_fact_is_never_reported(self):
        version = self.put("a", BODY_ELKA)
        fid = self.confirm("a", version, 1,
                           "ёлка", "размер", "42")
        self.assertEqual(len(related(self.book, "ёлка 42")), 1)
        self.assertTrue(self.book.facts.retract(fid))
        self.assertEqual(related(self.book, "ёлка 42"), [])

    def test_unresolved_conflict_is_excluded(self):
        # two sources disagree about the value and nobody decided: the
        # whole slot is blocked, so nothing is reported
        version = self.put("a", BODY_ELKA)
        self.confirm("a", version, 1, "ёлка", "размер", "42")
        other = self.put("b", BODY_43)
        self.confirm("b", other, 1, "ёлка", "размер", "43")
        self.assertEqual(related(self.book, "ёлка 42"), [])
        self.assertEqual(related(self.book, "ёлка 43"), [])

    def test_resolved_conflict_reports_only_the_winner(self):
        version = self.put("a", BODY_ELKA)
        fid_a = self.confirm("a", version, 1,
                             "ёлка", "размер", "42")
        other = self.put("b", BODY_43)
        fid_b = self.confirm("b", other, 1,
                             "ёлка", "размер", "43")
        self.book.choose(fid_b, "версия новее")
        rows = related(self.book, "ёлка 42")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["value"], "43")
        self.assertEqual(row["status"], "resolved")
        self.assertEqual(row["reason"], "версия новее")
        self.assertEqual(row["evidence"], [{
            "source": "b", "version": 1, "line": 1,
            "quote": "ёлка 43", "date": "2024-01-01",
            "confidence": 1.0,
        }])


class TestIsolation(RelatedTestBase):
    """Two notebooks sharing one file never see each other's claims."""

    def test_notebooks_do_not_leak(self):
        other = Memory(self.path, "other")
        self.addCleanup(other.close)
        other_book = Book(other)

        version = self.put("shared", BODY_ELKA)
        self.confirm("shared", version, 1, "ёлка", "размер", "42")
        other_version = other.put("shared", BODY_43)
        other_book.confirm("shared", other_version, 1,
                           "ёлка", "размер", "43",
                           "2024-01-01", 1.0)

        rows_a = related(self.book, "ёлка")
        rows_b = related(other_book, "ёлка")
        self.assertEqual([row["value"] for row in rows_a], ["42"])
        self.assertEqual([row["value"] for row in rows_b], ["43"])


class TestVersionChange(RelatedTestBase):
    """A new source version supersedes the old one without deleting it."""

    def test_only_the_current_version_is_reported(self):
        v1 = self.put("a", BODY_ELKA)
        self.confirm("a", v1, 1, "ёлка", "размер", "42")
        v2 = self.mem.put("a", "ёлка 43\nновый текст\n")
        self.confirm("a", v2, 1, "ёлка", "размер", "43")
        rows = related(self.book, "ёлка 42")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["value"], "43")
        self.assertEqual([ev["version"] for ev in row["evidence"]], [v2])
        self.assertEqual(row["evidence"][0]["quote"], "ёлка 43")


class TestReadOnlyAndShape(RelatedTestBase):
    """The view never writes and always yields the same JSON."""

    def setUp(self):
        super().setUp()
        self.v1 = self.put("a", BODY_ELKA)
        self.fid_a = self.confirm("a", self.v1, 1,
                                  "ёлка", "размер", "42")
        self.v2 = self.put("b", BODY_BELYI)
        self.confirm("b", self.v2, 1, "ёлка", "цвет", "белый")

    def test_related_is_read_only(self):
        before = self.snapshot()
        for _ in range(3):
            related(self.book, "ёлка 42")
            related(self.book, "ёлка цвет")
            related(self.book, "нет такого")
        self.assertEqual(before, self.snapshot())

    def test_json_round_trip_and_determinism(self):
        first = json.dumps(related(self.book, "ёлка 42"),
                           ensure_ascii=False, sort_keys=True)
        second = json.dumps(related(self.book, "ёлка 42"),
                            ensure_ascii=False, sort_keys=True)
        self.assertEqual(first, second)
        rows = related(self.book, "ёлка 42")
        self.assertEqual(json.loads(json.dumps(rows)), rows)


if __name__ == "__main__":
    unittest.main()