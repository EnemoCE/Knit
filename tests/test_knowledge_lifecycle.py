# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 3: tests for ``knit.knowledge_lifecycle.Lifecycle``.

Every test uses a temporary SQLite database and closes all connections.
The lifecycle view is read-only: these tests never mutate existing modules.
"""
import os
import tempfile
import unittest

from knit.facts import Facts
from knit.knowledge_lifecycle import ROW_STATES, Lifecycle
from knit.memory import Memory
from knit.research import Book

DOC = "Первое значение\nВторое значение\nТретье значение"
OTHER = "Иное значение\nЕщё строка"
# bodies for ``Book.confirm``-based tests: the cited line must contain the
# subject and the value, so the sources carry them explicitly
BODY_A = "ёлка 42\nстарое значение\n"
BODY_B = "ёлка 43\n"


class LifecycleTestBase(unittest.TestCase):
    """Temporary database, book ``t``, automatic connection cleanup."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "mem.sqlite")
        self.mem = Memory(self.path, "t")
        self.addCleanup(self.mem.close)
        self.book = Book(self.mem)
        self.facts = Facts(self.mem)
        self.life = Lifecycle(self.mem)

    def put(self, name, body=DOC):
        """Store a source and return its version number."""
        return self.mem.put(name, body)

    def record(self, subject, key, value, source, version, line=1):
        """Record a fact and return its id."""
        return self.facts.record(subject, key, value, source, version, line)


class TestRowStates(LifecycleTestBase):
    """The five row states and their precedence."""

    def test_single_fact_is_active(self):
        v = self.put("src-a")
        fid = self.record("ёлка", "высота", "42", "src-a", v)
        self.assertEqual(self.life.state(fid), "active")
        self.assertEqual(self.life.states(), {fid: "active"})

    def test_same_value_two_sources_both_active(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        f1 = self.record("ёлка", "высота", "42", "src-a", va)
        f2 = self.record("ёлка", "высота", "42", "src-b", vb)
        self.assertEqual(self.life.states(), {f1: "active", f2: "active"})

    def test_different_values_are_disputed(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        f1 = self.record("ёлка", "высота", "42", "src-a", va)
        f2 = self.record("ёлка", "высота", "43", "src-b", vb)
        self.assertEqual(self.life.states(), {f1: "disputed", f2: "disputed"})

    def test_three_different_values_all_disputed(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        vc = self.put("src-c")
        ids = [self.record("кот", "вес", val, src, ver)
               for val, src, ver in
               [("4", "src-a", va), ("5", "src-b", vb), ("6", "src-c", vc)]]
        self.assertEqual(self.life.states(), {i: "disputed" for i in ids})

    def test_stale_when_cited_version_is_no_longer_current(self):
        v1 = self.put("src-a")
        fid = self.record("ёлка", "высота", "42", "src-a", v1)
        self.assertEqual(self.life.state(fid), "active")
        self.put("src-a", OTHER)  # version 2 now current
        self.assertEqual(self.life.state(fid), "stale")

    def test_stale_rows_do_not_create_dispute(self):
        v1 = self.put("src-a")
        v2 = self.put("src-a", OTHER)
        stale = self.record("ёлка", "высота", "42", "src-a", v1)
        live = self.record("ёлка", "высота", "42", "src-a", v2)
        self.assertEqual(self.life.states(), {stale: "stale", live: "active"})

    def test_retracted_row_state(self):
        v = self.put("src-a")
        fid = self.record("ёлка", "высота", "42", "src-a", v)
        self.assertTrue(self.facts.retract(fid))
        self.assertEqual(self.life.state(fid), "retracted")

    def test_retracted_beats_stale(self):
        v1 = self.put("src-a")
        fid = self.record("ёлка", "высота", "42", "src-a", v1)
        self.facts.retract(fid)
        self.put("src-a", OTHER)  # cited version becomes stale too
        # precedence: retracted wins over stale
        self.assertEqual(self.life.state(fid), "retracted")

    def test_retracting_one_of_two_disputed_leaves_active(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        f1 = self.record("ёлка", "высота", "42", "src-a", va)
        f2 = self.record("ёлка", "высота", "43", "src-b", vb)
        self.facts.retract(f1)
        self.assertEqual(self.life.states(), {f1: "retracted", f2: "active"})

    def test_group_of_only_retracted_rows_is_retracted(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        f1 = self.record("ёлка", "высота", "42", "src-a", va)
        f2 = self.record("ёлка", "высота", "43", "src-b", vb)
        self.facts.retract(f1)
        self.facts.retract(f2)
        self.assertEqual(self.life.group("ёлка", "высота")["state"], "retracted")

    def test_summary_lists_all_row_states_without_unknown(self):
        counts = self.life.summary()
        self.assertEqual(sorted(counts), sorted(ROW_STATES))
        self.assertNotIn("unknown", counts)
        self.assertEqual(sum(counts.values()), 0)

    def test_summary_counts_mixed_book(self):
        v1 = self.put("src-a")
        v2 = self.put("src-a", OTHER)
        v3 = self.put("src-b")
        active = self.record("a", "k", "x", "src-a", v2)
        stale = self.record("a", "k", "x", "src-a", v1)
        disputed = self.record("b", "k", "y", "src-b", v3)
        disputed2 = self.record("b", "k", "z", "src-b", v3)
        retracted = self.record("c", "k", "w", "src-b", v3)
        self.facts.retract(retracted)
        self.assertEqual(self.life.summary(),
                         {"active": 1, "stale": 1, "superseded": 0,
                          "retracted": 1, "disputed": 2})

    def test_empty_book_has_no_states(self):
        self.assertEqual(self.life.states(), {})
        self.assertEqual(self.life.group_states(), {})

    def test_repeated_calls_are_identical(self):
        v = self.put("src-a")
        self.record("ёлка", "высота", "42", "src-a", v)
        self.assertEqual(self.life.states(), self.life.states())
        again = Lifecycle(self.mem)
        self.assertEqual(self.life.states(), again.states())


class TestUnknownStates(LifecycleTestBase):
    """``unknown`` is a group-only state plus missing-id lookups."""

    def test_group_state_unknown_for_missing_pair(self):
        view = self.life.group("нет", "такого")
        self.assertEqual(view["state"], "unknown")
        self.assertEqual(view["rows"], [])
        self.assertEqual(view["counts"], {})

    def test_state_unknown_for_missing_id(self):
        self.assertEqual(self.life.state(999), "unknown")

    def test_state_rejects_zero(self):
        with self.assertRaises(ValueError):
            self.life.state(0)

    def test_state_rejects_negative(self):
        with self.assertRaises(ValueError):
            self.life.state(-3)

    def test_state_rejects_non_integer(self):
        for bad in ("1", None, 1.0, True):
            with self.assertRaises(ValueError):
                self.life.state(bad)

    def test_state_unknown_for_id_of_other_book(self):
        other = Memory(self.path, "u")
        self.addCleanup(other.close)
        v = other.put("src-x", DOC)
        fid = Facts(other).record("кот", "вес", "4", "src-x", v, 1)
        # same file, different book: the id belongs to book ``u`` only
        self.assertEqual(self.life.state(fid), "unknown")

    def test_group_rejects_empty_subject(self):
        for bad in ("", "   "):
            with self.assertRaises(ValueError):
                self.life.group(bad, "key")

    def test_group_rejects_empty_key(self):
        for bad in ("", "\t"):
            with self.assertRaises(ValueError):
                self.life.group("subject", bad)

    def test_group_rejects_non_string_fields(self):
        with self.assertRaises(ValueError):
            self.life.group(None, "key")
        with self.assertRaises(ValueError):
            self.life.group("subject", 42)


class TestGroupView(LifecycleTestBase):
    """Group rows, counts and group-state precedence."""

    def test_group_rows_ordered_by_id_with_expected_keys(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        f1 = self.record("ёлка", "высота", "42", "src-a", va)
        f2 = self.record("ёлка", "высота", "43", "src-b", vb)
        rows = self.life.group("ёлка", "высота")["rows"]
        self.assertEqual([r["id"] for r in rows], [f1, f2])
        for row in rows:
            self.assertEqual(sorted(row),
                             sorted(["id", "value", "source", "version",
                                     "line", "state"]))

    def test_group_counts_match_row_states(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        f1 = self.record("ёлка", "высота", "42", "src-a", va)
        f2 = self.record("ёлка", "высота", "43", "src-b", vb)
        view = self.life.group("ёлка", "высота")
        self.assertEqual(view["counts"], {"disputed": 2})
        self.assertEqual(view["state"], "disputed")

    def test_group_states_keys_are_sorted(self):
        for letter in ("c", "a", "b"):
            v = self.put("src-" + letter)
            self.record(letter, "key", "x", "src-" + letter, v)
        pairs = list(self.life.group_states())
        self.assertEqual(pairs, sorted(pairs))

    def test_group_state_disputed_beats_active(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        self.record("a", "k", "x", "src-a", va)
        self.record("a", "k", "y", "src-b", vb)
        self.record("a", "k", "x", "src-a", va)  # idempotent repeat
        self.assertEqual(self.life.group_states()[("a", "k")], "disputed")

    def test_group_state_active_beats_stale(self):
        v1 = self.put("src-a")
        v2 = self.put("src-a", OTHER)
        self.record("a", "k", "x", "src-a", v1)   # will be stale
        self.record("a", "k", "x", "src-a", v2)   # active
        self.assertEqual(self.life.group_states()[("a", "k")], "active")

    def test_group_state_retracted_when_all_retracted(self):
        v = self.put("src-a")
        fid = self.record("a", "k", "x", "src-a", v)
        self.facts.retract(fid)
        self.assertEqual(self.life.group_states()[("a", "k")], "retracted")

    def test_group_states_agree_with_states(self):
        va = self.put("src-a")
        vb = self.put("src-b")
        self.record("a", "k", "x", "src-a", va)
        self.record("a", "k", "y", "src-b", vb)
        self.record("b", "k", "z", "src-a", va)
        groups = self.life.group_states()
        # every group state must equal the precedence collapse of its rows
        self.assertEqual(groups[("a", "k")], "disputed")
        self.assertEqual(groups[("b", "k")], "active")


class TestDecisions(LifecycleTestBase):
    """Decisions made through ``Book.resolve`` drive superseded states."""

    def _two_values(self):
        va = self.mem.put("src-a", BODY_A)
        vb = self.mem.put("src-b", BODY_B)
        f1 = self.book.confirm("src-a", va, 1, "ёлка", "высота",
                               "42", "2024-01-01", 0.9)
        f2 = self.book.confirm("src-b", vb, 1, "ёлка", "высота",
                               "43", "2024-01-01", 0.9)
        rows = self.book.groups()[("ёлка", "высота")]
        return f1, f2, rows

    def test_decision_marks_winner_active_loser_superseded(self):
        f1, f2, rows = self._two_values()
        result = self.book.resolve(rows, choose=f1, reason="первый источник")
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(self.life.states(),
                         {f1: "active", f2: "superseded"})

    def test_group_state_active_after_decision(self):
        _f1, _f2, rows = self._two_values()
        self.book.resolve(rows, choose=_f1, reason="решение")
        self.assertEqual(self.life.group("ёлка", "высота")["state"], "active")

    def test_unresolved_conflict_stays_disputed(self):
        _f1, _f2, rows = self._two_values()
        result = self.book.resolve(rows)
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(self.life.group_states()[("ёлка", "высота")],
                         "disputed")

    def test_stale_beats_superseded(self):
        v1 = self.put("src-a")
        v2 = self.put("src-b")
        stale_loser = self.record("ёлка", "высота", "42", "src-a", v1)
        winner = self.record("ёлка", "высота", "43", "src-b", v2)
        self.put("src-a", OTHER)  # src-a v1 is no longer current
        # resolve only reads "id" and "value" from the rows it is given
        rows = [{"id": stale_loser, "value": "42"},
                {"id": winner, "value": "43"}]
        self.book.resolve(rows, choose=winner, reason="свежий источник")
        self.assertEqual(self.life.state(stale_loser), "stale")
        self.assertEqual(self.life.state(winner), "active")

    def test_retracted_beats_superseded(self):
        f1, f2, rows = self._two_values()
        self.book.resolve(rows, choose=f1, reason="решение")
        # ``Book.resolve`` leaves an implicit transaction open on the shared
        # connection; commit it before the facts layer starts its own (existing
        # research.py behaviour, worked around here without modifying it)
        self.mem.db.commit()
        self.facts.retract(f2)
        self.assertEqual(self.life.state(f2), "retracted")

    def test_last_decision_wins_when_redecided(self):
        f1, f2, rows = self._two_values()
        self.book.resolve(rows, choose=f1, reason="первое решение")
        self.assertEqual(self.life.state(f2), "superseded")
        self.book.resolve(rows, choose=f2, reason="второе решение")
        self.assertEqual(self.life.state(f1), "superseded")
        self.assertEqual(self.life.state(f2), "active")


class TestRecompute(LifecycleTestBase):
    """The view is recomputed on every call, never cached."""

    def test_new_source_version_flows_to_stale(self):
        v = self.put("src-a")
        fid = self.record("ёлка", "высота", "42", "src-a", v)
        self.assertEqual(self.life.state(fid), "active")
        self.put("src-a", OTHER)
        self.assertEqual(self.life.state(fid), "stale")

    def test_retract_flows_to_retracted(self):
        v = self.put("src-a")
        fid = self.record("ёлка", "высота", "42", "src-a", v)
        self.assertEqual(self.life.state(fid), "active")
        self.facts.retract(fid)
        self.assertEqual(self.life.state(fid), "retracted")

    def test_decision_flows_to_superseded(self):
        va = self.mem.put("src-a", BODY_A)
        vb = self.mem.put("src-b", BODY_B)
        f1 = self.book.confirm("src-a", va, 1, "ёлка", "высота",
                               "42", "2024-01-01", 0.9)
        f2 = self.book.confirm("src-b", vb, 1, "ёлка", "высота",
                               "43", "2024-01-01", 0.9)
        rows = self.book.groups()[("ёлка", "высота")]
        self.assertEqual(self.life.state(f2), "disputed")
        self.book.resolve(rows, choose=f1, reason="решение")
        self.assertEqual(self.life.state(f2), "superseded")

    def test_new_lifecycle_instance_sees_same_states(self):
        v = self.put("src-a")
        fid = self.record("ёлка", "высота", "42", "src-a", v)
        self.put("src-a", OTHER)
        fresh = Lifecycle(self.mem)
        self.assertEqual(fresh.state(fid), self.life.state(fid))
        self.assertEqual(fresh.summary(), self.life.summary())


class TestIsolation(LifecycleTestBase):
    """Books never see each other's facts, retractions or decisions."""

    def test_two_books_on_one_file_are_isolated(self):
        other = Memory(self.path, "u")
        self.addCleanup(other.close)
        v = other.put("src-x", DOC)
        other_fid = Facts(other).record("кот", "вес", "4", "src-x", v, 1)
        mine_v = self.put("src-a")
        my_fid = self.record("ёлка", "высота", "42", "src-a", mine_v)
        self.assertEqual(self.life.states(), {my_fid: "active"})
        self.assertNotIn(other_fid, self.life.states())
        self.assertEqual(Lifecycle(other).state(other_fid), "active")
        self.assertEqual(self.life.state(other_fid), "unknown")

    def test_explicit_facts_argument_is_equivalent(self):
        v = self.put("src-a")
        fid = self.record("ёлка", "высота", "42", "src-a", v)
        explicit = Lifecycle(self.mem, facts=Facts(self.mem))
        self.assertEqual(explicit.states(), self.life.states())
        self.assertEqual(explicit.summary(), self.life.summary())
        self.assertEqual(explicit.state(fid), "active")

    def test_book_without_book_object_has_no_decisions(self):
        # a raw Memory + Facts setup never creates the decisions table via
        # Book; the lifecycle must still work and report no decisions
        raw = Memory(os.path.join(self._tmp.name, "raw.sqlite"), "r")
        self.addCleanup(raw.close)
        v = raw.put("src-a", DOC)
        fid = Facts(raw).record("a", "k", "x", "src-a", v, 1)
        life = Lifecycle(raw)
        self.assertEqual(life.state(fid), "active")
        self.assertEqual(life.summary()["superseded"], 0)


if __name__ == "__main__":
    unittest.main()