# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 10: tests for ``knit.mi_summary``.

Every database test uses a temporary SQLite file and closes all connections.
The builder is read-only: these tests never mutate existing modules.
"""
import json
import os
import tempfile
import unittest

from knit.memory import Memory
from knit.mi_summary import (KEY_STATUSES, SUBJECT_STATES, render_markdown,
                             summarize)
from knit.research import Book

# bodies for ``Book.confirm``-based tests: the cited line must contain the
# subject and the value, so the sources carry them explicitly
BODY_A = "ёлка 42\nстарое значение\n"
BODY_B = "ёлка 43\n"
BODY_C = "вступление\nёлка старое значение\nзаключение\n"


class SummaryTestBase(unittest.TestCase):
    """Temporary database, book ``t``, automatic connection cleanup."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "mem.sqlite")
        self.mem = Memory(self.path, "t")
        self.addCleanup(self.mem.close)
        self.book = Book(self.mem)

    def put(self, name, body=BODY_A):
        """Store a source and return its version number."""
        return self.mem.put(name, body)

    def confirm(self, source, version, line, subject, key, value,
                day="2024-01-01", confidence=1.0):
        """Confirm a fact and return its id."""
        return self.book.confirm(source, version, line,
                                 subject, key, value, day, confidence)


class TestEmptyBook(unittest.TestCase):
    """An empty notebook yields an unknown but valid summary."""

    def test_empty_book(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(os.path.join(tmp, "mem.sqlite"), "t")
            self.addCleanup(mem.close)
            summary = summarize(Book(mem), "ёлка")
        self.assertEqual(summary["book"], "t")
        self.assertEqual(summary["subject"], "ёлка")
        self.assertEqual(summary["state"], "unknown")
        self.assertEqual(summary["keys"], [])
        self.assertEqual(summary["key_count"], 0)
        self.assertEqual(summary["claim_count"], 0)
        # the summary is JSON-compatible even when empty
        self.assertEqual(json.loads(json.dumps(summary)), summary)


class TestSupported(SummaryTestBase):
    """One confirmed fact produces a supported key section."""

    def setUp(self):
        super().setUp()
        self.version = self.put("a")
        self.fid = self.confirm("a", self.version, 1,
                                "ёлка", "размер", "42")

    def test_summary_shape(self):
        summary = summarize(self.book, "ёлка")
        self.assertEqual(summary["state"], "known")
        self.assertEqual(summary["key_count"], 1)
        self.assertEqual(summary["claim_count"], 1)
        key = summary["keys"][0]
        self.assertEqual(key["key"], "размер")
        self.assertEqual(key["status"], "supported")
        self.assertEqual(key["reason"], "")
        self.assertEqual(key["accepted"]["id"], self.fid)
        self.assertEqual(key["accepted"]["value"], "42")
        self.assertEqual(key["alternatives"], [])
        self.assertEqual(len(key["evidence"]), 1)

    def test_claim_provenance(self):
        summary = summarize(self.book, "ёлка")
        claim = summary["keys"][0]["evidence"][0]
        self.assertEqual(claim["id"], self.fid)
        self.assertEqual(claim["value"], "42")
        self.assertEqual(claim["source"], "a")
        self.assertEqual(claim["version"], self.version)
        self.assertEqual(claim["line"], 1)
        self.assertEqual(claim["quote"], "ёлка 42")
        self.assertEqual(claim["date"], "2024-01-01")
        self.assertEqual(claim["confidence"], 1.0)
        # the accepted claim is exactly the winning evidence row
        self.assertEqual(summary["keys"][0]["accepted"], claim)

    def test_subject_is_case_insensitive(self):
        # ``Book.confirm`` casefolds the subject, so any casing finds it
        self.assertEqual(summarize(self.book, "ёлка")["state"], "known")
        self.assertEqual(summarize(self.book, "ЁЛКА")["state"], "known")
        # the returned subject is its casefolded form
        self.assertEqual(summarize(self.book, "ЁЛКА")["subject"], "ёлка")

    def test_unknown_subject(self):
        summary = summarize(self.book, "snowman")
        self.assertEqual(summary["state"], "unknown")
        self.assertEqual(summary["keys"], [])
        self.assertEqual(summary["claim_count"], 0)


class TestQuoteProvenance(SummaryTestBase):
    """Quotes are verbatim copies with exact source metadata."""

    def test_quote_version_line_date_confidence(self):
        version = self.put("c", BODY_C)
        self.confirm("c", version, 2, "ёлка", "размер",
                     "старое значение", "2024-05-05", 0.75)
        summary = summarize(self.book, "ёлка")
        claim = summary["keys"][0]["evidence"][0]
        # the quote is the cited line, character for character
        self.assertEqual(claim["line"], 2)
        self.assertEqual(claim["quote"], "ёлка старое значение")
        self.assertEqual(claim["version"], version)
        self.assertEqual(claim["date"], "2024-05-05")
        self.assertEqual(claim["confidence"], 0.75)


class TestConflicts(SummaryTestBase):
    """An undecided conflict becomes unresolved alternatives."""

    def setUp(self):
        super().setUp()
        self.v1 = self.mem.put("a", BODY_A)
        self.v2 = self.mem.put("b", BODY_B)
        self.fid_a = self.confirm("a", self.v1, 1,
                                  "ёлка", "размер", "42")
        self.fid_b = self.confirm("b", self.v2, 1,
                                  "ёлка", "размер", "43")

    def test_conflict_alternatives(self):
        summary = summarize(self.book, "ёлка")
        key = summary["keys"][0]
        self.assertEqual(key["status"], "conflict")
        self.assertIsNone(key["accepted"])
        self.assertEqual(key["reason"], "")
        self.assertEqual(summary["claim_count"], 2)
        # one alternative per distinct value, sorted by value
        self.assertEqual([alt["value"] for alt in key["alternatives"]],
                         ["42", "43"])
        # each alternative carries its own evidence rows
        self.assertEqual([claim["id"] for alt in key["alternatives"]
                          for claim in alt["facts"]],
                         [self.fid_a, self.fid_b])
        # nothing is overwritten: both claims stay in the evidence list
        self.assertEqual(sorted(claim["id"] for claim in key["evidence"]),
                         sorted([self.fid_a, self.fid_b]))

    def test_explicit_choice_resolves(self):
        self.book.choose(self.fid_b, "версия 43 новее")
        summary = summarize(self.book, "ёлка")
        key = summary["keys"][0]
        self.assertEqual(key["status"], "resolved")
        self.assertEqual(key["reason"], "версия 43 новее")
        self.assertEqual(key["accepted"]["id"], self.fid_b)
        self.assertEqual(key["accepted"]["value"], "43")
        self.assertEqual(key["alternatives"], [])
        # the losing claim keeps its evidence row
        self.assertEqual(sorted(claim["id"] for claim in key["evidence"]),
                         sorted([self.fid_a, self.fid_b]))

    def test_multiple_keys_sorted_by_name(self):
        version = self.mem.put("a", "ёлка 42\nёлка красный\n")
        self.confirm("a", version, 1, "ёлка", "размер", "42")
        self.confirm("a", version, 2, "ёлка", "цвет", "красный")
        summary = summarize(self.book, "ёлка")
        self.assertEqual(summary["key_count"], 2)
        self.assertEqual([key["key"] for key in summary["keys"]],
                         ["размер", "цвет"])


class TestUpdates(SummaryTestBase):
    """Superseded versions and retracted facts leave the summary."""

    def test_new_version_replaces_old_value(self):
        v1 = self.mem.put("a", BODY_A)
        self.confirm("a", v1, 1, "ёлка", "размер", "42")
        v2 = self.mem.put("a", "ёлка 43\nновый текст\n")
        new_fid = self.confirm("a", v2, 1, "ёлка", "размер", "43")
        summary = summarize(self.book, "ёлка")
        key = summary["keys"][0]
        # only the current version of the source stays in the summary
        self.assertEqual(key["status"], "supported")
        self.assertEqual(summary["claim_count"], 1)
        claim = key["evidence"][0]
        self.assertEqual(claim["id"], new_fid)
        self.assertEqual(claim["value"], "43")
        self.assertEqual(claim["version"], v2)
        self.assertEqual(claim["quote"], "ёлка 43")

    def test_retracted_fact_is_excluded(self):
        v1 = self.mem.put("a", BODY_A)
        v2 = self.mem.put("b", BODY_B)
        fid_a = self.confirm("a", v1, 1, "ёлка", "размер", "42")
        self.confirm("b", v2, 1, "ёлка", "размер", "43")
        self.assertTrue(self.book.facts.retract(fid_a))
        summary = summarize(self.book, "ёлка")
        key = summary["keys"][0]
        # the retracted value is gone; the remaining one is supported
        self.assertEqual(key["status"], "supported")
        self.assertEqual([claim["id"] for claim in key["evidence"]],
                         [key["accepted"]["id"]])
        self.assertEqual(key["accepted"]["value"], "43")
        self.assertEqual(key["alternatives"], [])

    def test_last_fact_retraction_makes_subject_unknown(self):
        version = self.mem.put("a", BODY_A)
        fid = self.confirm("a", version, 1, "ёлка", "размер", "42")
        self.assertTrue(self.book.facts.retract(fid))
        summary = summarize(self.book, "ёлка")
        self.assertEqual(summary["state"], "unknown")
        self.assertEqual(summary["keys"], [])
        self.assertEqual(summary["claim_count"], 0)


class TestIsolation(SummaryTestBase):
    """Two notebooks sharing one file never see each other's summary."""

    def test_notebooks_do_not_leak(self):
        other = Memory(self.path, "other")
        self.addCleanup(other.close)
        other_book = Book(other)

        v1 = self.mem.put("shared", BODY_A)
        v2 = other.put("shared", BODY_B)
        v3 = other.put("shared2", "ёлка 44\n")
        self.confirm("shared", v1, 1, "ёлка", "размер", "42")
        other_fid = other_book.confirm("shared", v2, 1,
                                       "ёлка", "размер", "43",
                                       "2024-01-01", 1.0)
        other_book.confirm("shared2", v3, 1,
                           "ёлка", "размер", "44",
                           "2024-01-01", 1.0)

        summary_a = summarize(self.book, "ёлка")
        summary_b = summarize(other_book, "ёлка")
        self.assertEqual(summary_a["book"], "t")
        self.assertEqual(summary_b["book"], "other")
        # each summary holds only its own notebook's values
        self.assertEqual(summary_a["claim_count"], 1)
        self.assertEqual(summary_b["claim_count"], 2)
        self.assertEqual(summary_a["keys"][0]["status"], "supported")
        self.assertEqual(summary_b["keys"][0]["status"], "conflict")
        # a decision in one book does not touch the other
        other_book.choose(other_fid, "версия новее")
        self.assertEqual(
            summarize(self.book, "ёлка")["keys"][0]["status"], "supported")
        self.assertEqual(
            summarize(other_book, "ёлка")["keys"][0]["status"], "resolved")

    def test_summarize_is_read_only(self):
        version = self.mem.put("a", BODY_A)
        self.confirm("a", version, 1, "ёлка", "размер", "42")
        queries = (
            "SELECT id,book,subject,key,value,source,version,line,"
            "recorded_utc,retracted_utc FROM facts ORDER BY id",
            "SELECT fid,day,confidence FROM verified ORDER BY fid",
            "SELECT book,members,winner,reason FROM decisions",
            "SELECT book,name,version,body FROM sources ORDER BY name",
        )
        snapshot = [
            list(self.mem.db.execute(sql)) for sql in queries
        ]
        summarize(self.book, "ёлка")
        render_markdown(summarize(self.book, "ёлка"))
        after = [
            list(self.mem.db.execute(sql)) for sql in queries
        ]
        self.assertEqual(snapshot, after)


class TestValidation(unittest.TestCase):
    """``summarize`` rejects bad arguments, ``render_markdown`` bad data."""

    def test_summarize_rejects_non_book(self):
        for bad in (None, "t", 42, object()):
            with self.assertRaises(TypeError):
                summarize(bad, "ёлка")

    def test_summarize_rejects_bad_subject(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(os.path.join(tmp, "mem.sqlite"), "t")
            self.addCleanup(mem.close)
            book = Book(mem)
            for bad in ("", "   ", None, 42):
                with self.assertRaises(ValueError):
                    summarize(book, bad)

    def test_render_rejects_non_dict(self):
        for bad in (None, "t", 42, []):
            with self.assertRaises(TypeError):
                render_markdown(bad)

    def test_render_rejects_malformed_summary(self):
        def valid_summary():
            claim = {"id": 1, "value": "42", "source": "a", "version": 1,
                     "line": 1, "quote": "ёлка 42", "date": "2024-01-01",
                     "confidence": 1.0}
            return {
                "book": "t", "subject": "ёлка", "state": "known",
                "keys": [{"key": "размер", "status": "supported",
                          "reason": "", "accepted": claim,
                          "alternatives": [], "evidence": [claim]}],
                "key_count": 1, "claim_count": 1,
            }

        # a complete summary renders
        self.assertIsInstance(render_markdown(valid_summary()), str)
        # a missing top-level field is rejected
        for field in ("book", "subject", "state", "keys",
                      "key_count", "claim_count"):
            broken = valid_summary()
            del broken[field]
            with self.assertRaises(ValueError):
                render_markdown(broken)
        # an unknown state is rejected
        broken = valid_summary()
        broken["state"] = "weird"
        with self.assertRaises(ValueError):
            render_markdown(broken)
        # a key section without a known status is rejected
        broken = valid_summary()
        broken["keys"][0]["status"] = "bogus"
        with self.assertRaises(ValueError):
            render_markdown(broken)


class TestRenderMarkdown(SummaryTestBase):
    """Rendering is deterministic and escapes untrusted source text."""

    def test_render_of_supported_summary(self):
        version = self.put("a")
        self.confirm("a", version, 1, "ёлка", "размер", "42")
        text = render_markdown(summarize(self.book, "ёлка"))
        self.assertTrue(text.startswith("# Сводка знаний"))
        # the verbatim quote is present, indented as a code block
        self.assertIn("    ёлка 42", text)
        # rendering the same summary twice is byte-identical
        self.assertEqual(text, render_markdown(summarize(self.book, "ёлка")))

    def test_render_marks_unresolved_alternatives(self):
        v1 = self.mem.put("a", BODY_A)
        v2 = self.mem.put("b", BODY_B)
        self.confirm("a", v1, 1, "ёлка", "размер", "42")
        self.confirm("b", v2, 1, "ёлка", "размер", "43")
        text = render_markdown(summarize(self.book, "ёлка"))
        self.assertIn("Альтернатива (не разрешено):", text)
        self.assertIn("Принятое значение: нет", text)

    def test_untrusted_content_never_injects_markdown(self):
        # end-to-end: the source text itself carries Markdown structure
        version = self.put("a", "ёлка # заголовок\nёлка <b>жирный</b>\n")
        self.confirm("a", version, 1, "ёлка", "размер", "# заголовок")
        self.confirm("a", version, 2, "ёлка", "оживание",
                     "<b>жирный</b>")
        text = render_markdown(summarize(self.book, "ёлка"))
        # every line carrying untrusted text is indented (a code block),
        # so none of it can become a heading, list or emphasis at column 0
        for line in text.splitlines():
            if "заголовок" in line or "жирный" in line:
                self.assertTrue(line.startswith("    "), repr(line))
        # HTML-significant characters are escaped as well
        self.assertIn("&lt;b&gt;", text)
        self.assertNotIn("<b>", text)

    def test_declared_states(self):
        self.assertEqual(
            set(KEY_STATUSES), {"supported", "conflict", "resolved"})
        self.assertEqual(set(SUBJECT_STATES), {"unknown", "known"})


if __name__ == "__main__":
    unittest.main()