# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 11: tests for ``knit.mi_timeline``.

Every database test uses a temporary SQLite file and closes all connections.
The view is read-only: these tests never mutate existing modules.
"""
import json
import os
import tempfile
import unittest

from knit.memory import Memory
from knit.mi_timeline import HISTORY_REASONS, timeline
from knit.research import Book

# bodies for ``Book.confirm``-based tests: the cited line must contain the
# subject and the value, so the sources carry them explicitly
BODY_A = "ёлка 42\nстарое значение\n"
BODY_B = "ёлка 43\n"


class TimelineTestBase(unittest.TestCase):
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


class TestEmptyTimeline(TimelineTestBase):
    """An unknown pair yields an empty but valid timeline."""

    def test_unknown_pair_is_empty(self):
        rows = timeline(self.book, "нет", "такого")
        self.assertEqual(rows, [])
        # the timeline is JSON-compatible even when empty
        self.assertEqual(json.loads(json.dumps(rows)), rows)

    def test_empty_book(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(os.path.join(tmp, "mem.sqlite"), "t")
            self.addCleanup(mem.close)
            self.assertEqual(timeline(Book(mem), "ёлка", "размер"), [])


class TestValidation(unittest.TestCase):
    """``timeline`` rejects bad arguments with clear errors."""

    def test_non_book_raises_type_error(self):
        for bad in (None, "t", 42, object(), Memory(":memory:", "t")):
            with self.assertRaises(TypeError):
                timeline(bad, "ёлка", "размер")

    def test_empty_fields_raise_value_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(os.path.join(tmp, "mem.sqlite"), "t")
            self.addCleanup(mem.close)
            book = Book(mem)
            for bad in ("", "   ", None, 42):
                with self.assertRaises(ValueError):
                    timeline(book, bad, "размер")
                with self.assertRaises(ValueError):
                    timeline(book, "ёлка", bad)


class TestSingleFact(TimelineTestBase):
    """One confirmed fact produces one complete, live row."""

    def setUp(self):
        super().setUp()
        self.version = self.put("a")
        self.fid = self.confirm("a", self.version, 1,
                                "ёлка", "размер", "42")

    def test_row_shape(self):
        rows = timeline(self.book, "ёлка", "размер")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["event"], "fact")
        self.assertEqual(row["fact_id"], self.fid)
        self.assertEqual(row["subject"], "ёлка")
        self.assertEqual(row["key"], "размер")
        self.assertEqual(row["value"], "42")
        self.assertEqual(row["source"], "a")
        self.assertEqual(row["version"], 1)
        self.assertEqual(row["line"], 1)
        self.assertEqual(row["quote"], "ёлка 42")
        self.assertEqual(row["status"], "live")
        self.assertTrue(row["current"])
        self.assertEqual(row["observed_day"], "2024-01-01")
        self.assertEqual(row["confidence"], 1.0)
        self.assertIsInstance(row["recorded_utc"], str)
        self.assertIsNone(row["retracted_utc"])

    def test_casefold_query_finds_the_same_history(self):
        # ``Book.confirm`` stores casefolded fields; any query case matches
        canonical = timeline(self.book, "ёлка", "размер")
        self.assertEqual(timeline(self.book, "ЁЛКА", "РАЗМЕР"), canonical)
        self.assertEqual(json.dumps(timeline(self.book, "ёлка", "размер")),
                         json.dumps(canonical))

    def test_other_pair_is_not_reported(self):
        version = self.mem.put("b", "ёлка белый\n")
        self.confirm("b", version, 1, "ёлка", "цвет", "белый")
        rows = timeline(self.book, "ёлка", "размер")
        self.assertEqual([row["fact_id"] for row in rows], [self.fid])


class TestVersionChange(TimelineTestBase):
    """A new source version supersedes the old one without deleting it."""

    def setUp(self):
        super().setUp()
        self.v1 = self.put("a", BODY_A)
        self.old_fid = self.confirm("a", self.v1, 1,
                                    "ёлка", "размер", "42")
        self.v2 = self.mem.put("a", "ёлка 43\nновый текст\n")
        self.new_fid = self.confirm("a", self.v2, 1,
                                    "ёлка", "размер", "43")

    def test_supersession_is_visible(self):
        rows = timeline(self.book, "ёлка", "размер")
        self.assertEqual([row["fact_id"] for row in rows],
                         [self.old_fid, self.new_fid])
        old, new = rows
        self.assertEqual(old["status"], "superseded")
        self.assertFalse(old["current"])
        self.assertEqual(old["version"], self.v1)
        # the exact quote comes from the superseded version's own body
        self.assertEqual(old["quote"], "ёлка 42")
        self.assertEqual(new["status"], "live")
        self.assertTrue(new["current"])
        self.assertEqual(new["version"], self.v2)
        self.assertEqual(new["quote"], "ёлка 43")

    def test_superseded_row_keeps_its_observation_date(self):
        rows = timeline(self.book, "ёлка", "размер")
        # nothing is ever deleted: the old observation date stays on record
        self.assertEqual(rows[0]["observed_day"], "2024-01-01")
        self.assertIsNone(rows[0]["retracted_utc"])


class TestRetraction(TimelineTestBase):
    """A retracted fact keeps its row and its history."""

    def setUp(self):
        super().setUp()
        version = self.mem.put("a", BODY_A)
        self.fid = self.confirm("a", version, 1,
                                "ёлка", "размер", "42")
        self.assertTrue(self.book.facts.retract(self.fid))

    def test_retracted_status(self):
        rows = timeline(self.book, "ёлка", "размер")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["status"], "retracted")
        self.assertFalse(row["current"])
        self.assertIsNotNone(row["retracted_utc"])
        # the row itself is never deleted, quote included
        self.assertEqual(row["quote"], "ёлка 42")
        self.assertEqual(row["observed_day"], "2024-01-01")

    def test_retraction_wins_over_unverified(self):
        # HISTORY_REASONS order: the first reason applies to the row
        version = self.mem.put("b", BODY_B)
        unverified_fid = self.book.facts.record(
            "ёлка", "размер", "43", "b", version, 1)
        self.assertTrue(self.book.facts.retract(unverified_fid))
        row = next(row for row in timeline(self.book, "ёлка", "размер")
                   if row["fact_id"] == unverified_fid)
        self.assertEqual(row["status"], "retracted")


class TestUnverifiedFact(TimelineTestBase):
    """A fact without a verification row never becomes live evidence."""

    def test_unverified_row(self):
        version = self.mem.put("a", BODY_A)
        fid = self.book.facts.record("ёлка", "размер", "42",
                                     "a", version, 1)
        rows = timeline(self.book, "ёлка", "размер")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["fact_id"], fid)
        self.assertEqual(row["status"], "unverified")
        self.assertFalse(row["current"])
        # no verification means no observation date: nothing is invented
        self.assertIsNone(row["observed_day"])
        self.assertIsNone(row["retracted_utc"])
        self.assertIsInstance(row["recorded_utc"], str)


class TestDecisions(TimelineTestBase):
    """Explicit decisions appear as rows and are invalidated on retraction."""

    def setUp(self):
        super().setUp()
        self.v1 = self.mem.put("a", BODY_A)
        self.v2 = self.mem.put("b", BODY_B)
        self.fid_a = self.confirm("a", self.v1, 1,
                                  "ёлка", "размер", "42")
        self.fid_b = self.confirm("b", self.v2, 1,
                                  "ёлка", "размер", "43")

    def decision_rows(self):
        return [row for row in timeline(self.book, "ёлка", "размер")
                if row["event"] == "decision"]

    def test_new_choice_replaces_previous(self):
        self.book.choose(self.fid_a, "first")
        self.book.choose(self.fid_b, "second")
        self.assertEqual([r["valid"] for r in self.decision_rows()], [False, True])

    def test_new_evidence_reopens_conflict(self):
        self.book.choose(self.fid_a, "first")
        v = self.mem.put("c", "ёлка 44")
        self.confirm("c", v, 1, "ёлка", "размер", "44")
        self.assertFalse(self.decision_rows()[0]["valid"])

    def test_unresolved_conflict_has_no_current_fact(self):
        rows = timeline(self.book, "ёлка", "размер")
        self.assertEqual(self.decision_rows(), [])
        self.assertFalse(any(row["current"] for row in rows))
        self.assertTrue(all(row["status"] == "live" for row in rows))

    def test_decision_appears_after_explicit_choice(self):
        self.book.choose(self.fid_b, "версия 43 новее")
        decisions = self.decision_rows()
        self.assertEqual(len(decisions), 1)
        decision = decisions[0]
        self.assertEqual(decision["winner"], self.fid_b)
        self.assertEqual(decision["members"], [self.fid_a, self.fid_b])
        self.assertEqual(decision["reason"], "версия 43 новее")
        self.assertIsInstance(decision["decided"], str)
        self.assertTrue(decision["decided"])
        self.assertTrue(decision["valid"])
        # the engine marks the winner as current, the loser stays live
        rows = timeline(self.book, "ёлка", "размер")
        by_id = {row["fact_id"]: row for row in rows
                 if row["event"] == "fact"}
        self.assertTrue(by_id[self.fid_b]["current"])
        self.assertFalse(by_id[self.fid_a]["current"])
        self.assertEqual(by_id[self.fid_a]["status"], "live")

    def test_decision_is_invalidated_by_retraction(self):
        self.book.choose(self.fid_b, "версия 43 новее")
        self.assertTrue(self.decision_rows()[0]["valid"])
        self.book.facts.retract(self.fid_b)
        decision = self.decision_rows()[0]
        self.assertFalse(decision["valid"])
        # the winner's own row reports the retraction, never disappears
        winner = next(row for row in timeline(self.book, "ёлка", "размер")
                      if row["fact_id"] == self.fid_b)
        self.assertEqual(winner["status"], "retracted")

    def test_decision_of_another_pair_does_not_leak(self):
        # ``Book.choose`` requires a real value clash, so the other pair
        # carries two conflicting facts of its own
        v_c = self.mem.put("c", "ёлка белый\n")
        v_d = self.mem.put("d", "ёлка чёрный\n")
        white = self.confirm("c", v_c, 1, "ёлка", "цвет", "белый")
        black = self.confirm("d", v_d, 1, "ёлка", "цвет", "чёрный")
        self.book.choose(black, "цвет решён")
        # the decision belongs to ("ёлка", "цвет"), never to ("ёлка", "размер")
        self.assertEqual(self.decision_rows(), [])
        color_rows = timeline(self.book, "ёлка", "цвет")
        decisions = [row for row in color_rows if row["event"] == "decision"]
        self.assertEqual(len(decisions), 1)
        self.assertEqual(decisions[0]["winner"], black)
        self.assertTrue(decisions[0]["valid"])


class TestObservationVsRecording(TimelineTestBase):
    """Observation date and recording time are distinct, never invented."""

    def test_each_fact_keeps_its_own_observation_date(self):
        v1 = self.mem.put("a", BODY_A)
        v2 = self.mem.put("b", BODY_B)
        self.confirm("a", v1, 1, "ёлка", "размер", "42",
                     day="2024-01-01")
        self.confirm("b", v2, 1, "ёлка", "размер", "43",
                     day="2024-06-15")
        rows = timeline(self.book, "ёлка", "размер")
        self.assertEqual([row["observed_day"] for row in rows],
                         ["2024-01-01", "2024-06-15"])
        for row in rows:
            # recorded_utc is the engine-stamped recording time; its exact
            # format depends on the writer (ISO via Facts.record, SQLite's
            # CURRENT_TIMESTAMP via Book.confirm) — never invent one here
            self.assertIsInstance(row["recorded_utc"], str)
            self.assertTrue(row["recorded_utc"])
            self.assertNotEqual(row["observed_day"], row["recorded_utc"])


class TestIsolation(TimelineTestBase):
    """Two notebooks sharing one file never see each other's timeline."""

    def test_notebooks_do_not_leak(self):
        other = Memory(self.path, "other")
        self.addCleanup(other.close)
        other_book = Book(other)

        # book ``t``: one fact; book ``other``: a clash of its own, so that
        # ``choose`` has something to decide there
        v1 = self.mem.put("shared", BODY_A)
        va = other.put("shared", BODY_A)
        vb = other.put("other", BODY_B)
        self.confirm("shared", v1, 1, "ёлка", "размер", "42")
        other_book.confirm("shared", va, 1, "ёлка", "размер", "42",
                           "2024-01-01", 1.0)
        other_fid = other_book.confirm("other", vb, 1,
                                       "ёлка", "размер", "43",
                                       "2024-01-01", 1.0)
        other_book.choose(other_fid, "версия новее")

        rows_a = timeline(self.book, "ёлка", "размер")
        rows_b = timeline(other_book, "ёлка", "размер")
        self.assertEqual([row["value"] for row in rows_a
                          if row["event"] == "fact"], ["42"])
        self.assertEqual([row["value"] for row in rows_b
                          if row["event"] == "fact"], ["42", "43"])
        # the decision made in the other book stays there
        self.assertEqual(
            [row for row in rows_a if row["event"] == "decision"], [])
        decisions_b = [row for row in rows_b if row["event"] == "decision"]
        self.assertEqual(len(decisions_b), 1)
        self.assertEqual(decisions_b[0]["winner"], other_fid)
        # and the winner is current only inside the other book
        self.assertTrue(
            next(row for row in rows_b
                 if row["fact_id"] == other_fid)["current"])


class TestReadOnly(TimelineTestBase):
    """The view never writes to the database."""

    def test_timeline_is_read_only(self):
        v1 = self.mem.put("a", BODY_A)
        v2 = self.mem.put("b", BODY_B)
        fid_a = self.confirm("a", v1, 1, "ёлка", "размер", "42")
        self.confirm("b", v2, 1, "ёлка", "размер", "43")
        self.book.choose(fid_a, "решение")
        self.book.facts.retract(fid_a)
        before = self.snapshot()
        for _ in range(3):
            timeline(self.book, "ёлка", "размер")
            timeline(self.book, "ёлка", "цвет")
        self.assertEqual(before, self.snapshot())


class TestJsonShape(TimelineTestBase):
    """The timeline is a flat, filterable, deterministic JSON list."""

    def setUp(self):
        super().setUp()
        self.v1 = self.mem.put("a", BODY_A)
        self.old_fid = self.confirm("a", self.v1, 1,
                                    "ёлка", "размер", "42")
        self.v2 = self.mem.put("a", "ёлка 43\nновый текст\n")
        self.new_fid = self.confirm("a", self.v2, 1,
                                    "ёлка", "размер", "43")
        self.unverified_fid = self.book.facts.record(
            "ёлка", "размер", "44", "a", self.v2, 1)
        # a second source carries a conflicting value, so ``Book.choose``
        # has a real clash to decide on
        self.v3 = self.mem.put("b", "ёлка 45\n")
        self.clash_fid = self.confirm("b", self.v3, 1,
                                      "ёлка", "размер", "45")
        self.book.choose(self.clash_fid, "решение")

    def test_json_round_trip(self):
        rows = timeline(self.book, "ёлка", "размер")
        self.assertEqual(json.loads(json.dumps(rows)), rows)

    def test_rebuild_is_byte_identical(self):
        first = json.dumps(timeline(self.book, "ёлка", "размер"),
                          ensure_ascii=False, sort_keys=True)
        second = json.dumps(timeline(self.book, "ёлка", "размер"),
                           ensure_ascii=False, sort_keys=True)
        self.assertEqual(first, second)

    def test_filtering(self):
        rows = timeline(self.book, "ёлка", "размер")
        # fact rows come first, ordered by creation; decisions follow
        self.assertEqual([row["event"] for row in rows],
                         ["fact", "fact", "fact", "fact", "decision"])
        self.assertEqual(set(row["status"] for row in rows[:4]),
                         {"superseded", "live", "unverified"})
        live = [row for row in rows
                if row["event"] == "fact" and row["status"] == "live"]
        self.assertEqual([row["fact_id"] for row in live],
                         [self.new_fid, self.clash_fid])
        # every declared history reason is reachable through the view
        self.assertEqual(set(HISTORY_REASONS),
                         {"retracted", "superseded", "unverified"})


if __name__ == "__main__":
    unittest.main()