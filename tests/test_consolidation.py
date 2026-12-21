# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 6: tests for ``knit.consolidation``.

Every database test uses a temporary SQLite file and closes all connections.
The consolidator is read-only: these tests never mutate existing modules and
verify that the database itself stays untouched by every view.
"""
import dataclasses
import json
import os
import tempfile
import unittest

from knit.consolidation import (CONSOLIDATION_KINDS, Consolidator, Proposal,
                                normalize)
from knit.facts import Facts
from knit.memory import Memory
from knit.research import Book

DOC = "Первое значение\nВторое значение\nТретье значение"
OTHER = "Иное значение\nЕщё строка"


class ConsolidatorTestBase(unittest.TestCase):
    """Temporary database, book ``t``, automatic connection cleanup."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "mem.sqlite")
        self.mem = Memory(self.path, "t")
        self.addCleanup(self.mem.close)
        self.book = Book(self.mem)
        self.facts = Facts(self.mem)
        self.consolidator = Consolidator(self.mem)

    def put(self, name, body=DOC):
        """Store a source and return its version number."""
        return self.mem.put(name, body)

    def record(self, subject, key, value, source, version, line=1):
        """Record a fact and return its id."""
        return self.facts.record(subject, key, value, source, version, line)

    def facts_snapshot(self):
        """The full facts table as a sorted list of tuples (for immutability)."""
        return self.mem.db.execute(
            "SELECT id,book,subject,key,value,source,version,line,"
            "retracted_utc FROM facts ORDER BY id").fetchall()


class TestNormalize(unittest.TestCase):
    """The pure duplicate-detection normalisation."""

    def test_casefold(self):
        self.assertEqual(normalize("ЁЛКА"), "ёлка")

    def test_whitespace_collapsed_to_single_spaces(self):
        self.assertEqual(normalize("a  b\tc\nd"), "a b c d")

    def test_ends_stripped(self):
        self.assertEqual(normalize("  x  "), "x")

    def test_idempotent(self):
        once = normalize("  ЁЛКА\t42  ")
        self.assertEqual(once, normalize(once))

    def test_unicode_casefold_sharp_s(self):
        self.assertEqual(normalize("STRASSE"), "strasse")
        self.assertEqual(normalize("ß"), "ss")

    def test_empty_string(self):
        self.assertEqual(normalize(""), "")

    def test_whitespace_only(self):
        self.assertEqual(normalize(" \t\n "), "")

    def test_non_string_raises(self):
        for bad in (None, 42, ["x"], b"x"):
            with self.assertRaises(ValueError):
                normalize(bad)

    def test_newlines_inside_collapse(self):
        self.assertEqual(normalize("a\n\nb"), "a b")


class TestCorroborations(ConsolidatorTestBase):
    """Values confirmed by two or more distinct sources."""

    def test_two_sources_same_value(self):
        v1 = self.put("a")
        v2 = self.put("b")
        self.record("ёлка", "высота", "42", "a", v1)
        self.record("ёлка", "высота", "42", "b", v2)
        proposals = self.consolidator.corroborations()
        self.assertEqual(len(proposals), 1)
        proposal = proposals[0]
        self.assertEqual(proposal.kind, "corroborate")
        self.assertEqual((proposal.subject, proposal.key),
                         ("ёлка", "высота"))
        self.assertEqual(proposal.values, ("42",))
        self.assertEqual(proposal.sources, ("a", "b"))
        self.assertEqual(len(proposal.fact_ids), 2)
        self.assertIsNone(proposal.keep_id)
        self.assertEqual(proposal.reason, "2 independent sources agree")

    def test_three_sources(self):
        versions = {name: self.put(name) for name in ("a", "b", "c")}
        for name in ("a", "b", "c"):
            self.record("ёлка", "высота", "42", name, versions[name])
        proposals = self.consolidator.corroborations()
        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0].sources, ("a", "b", "c"))
        self.assertEqual(len(proposals[0].fact_ids), 3)
        self.assertEqual(proposals[0].reason, "3 independent sources agree")

    def test_single_source_no_proposal(self):
        v = self.put("a")
        self.record("ёлка", "высота", "42", "a", v)
        self.assertEqual(self.consolidator.corroborations(), [])

    def test_same_source_different_lines_is_not_corroboration(self):
        v = self.put("a")
        self.record("ёлка", "высота", "42", "a", v, line=1)
        self.record("ёлка", "высота", "42", "a", v, line=2)
        self.assertEqual(self.consolidator.corroborations(), [])
        self.assertEqual(self.consolidator.proposals(), [])

    def test_different_values_are_not_corroborations(self):
        v1 = self.put("a")
        v2 = self.put("b")
        self.record("ёлка", "высота", "42", "a", v1)
        self.record("ёлка", "высота", "43", "b", v2)
        self.assertEqual(self.consolidator.corroborations(), [])

    def test_retracted_member_removed_from_proposal(self):
        v1 = self.put("a")
        v2 = self.put("b")
        first = self.record("ёлка", "высота", "42", "a", v1)
        self.record("ёлка", "высота", "42", "b", v2)
        self.facts.retract(first)
        self.assertEqual(self.consolidator.corroborations(), [])

    def test_stale_member_removed_from_proposal(self):
        v1 = self.put("a")
        self.record("ёлка", "высота", "42", "a", v1)
        self.record("ёлка", "высота", "42", "a", self.put("a", OTHER))
        # source "a" now has a newer version, so the v1 row is stale
        self.assertEqual(self.consolidator.corroborations(), [])

    def test_groups_sorted_by_pair(self):
        v = self.put("a")
        w = self.put("b")
        self.record("б", "ключ", "значение", "a", v)
        self.record("б", "ключ", "значение", "b", w)
        self.record("а", "ключ", "значение", "a", v)
        self.record("а", "ключ", "значение", "b", w)
        proposals = self.consolidator.corroborations()
        self.assertEqual([p.subject for p in proposals], ["а", "б"])

    def test_multiple_values_one_group_two_corroborations(self):
        v1 = self.put("a")
        v2 = self.put("b")
        self.record("ёлка", "высота", "42", "a", v1)
        self.record("ёлка", "высота", "42", "b", v2)
        self.record("ёлка", "ширина", "7", "a", v1)
        self.record("ёлка", "ширина", "7", "b", v2)
        proposals = self.consolidator.corroborations()
        self.assertEqual([p.key for p in proposals], ["высота", "ширина"])

    def test_proposal_to_dict_is_json_serialisable(self):
        v1 = self.put("a")
        v2 = self.put("b")
        self.record("ёлка", "высота", "42", "a", v1)
        self.record("ёлка", "высота", "42", "b", v2)
        proposal = self.consolidator.corroborations()[0]
        self.assertEqual(json.loads(json.dumps(proposal.to_dict())),
                         proposal.to_dict())


class TestDedupes(ConsolidatorTestBase):
    """Near-duplicate values: case and whitespace differences only."""

    def test_case_variant_detected(self):
        v = self.put("a")
        self.record("ёлка", "высота", "ЁЛКА", "a", v)
        self.record("ёлка", "высота", "ёлка", "b", self.put("b"))
        proposals = self.consolidator.duplicates()
        self.assertEqual(len(proposals), 1)
        proposal = proposals[0]
        self.assertEqual(proposal.kind, "dedupe")
        self.assertEqual(proposal.values, tuple(sorted(["ЁЛКА", "ёлка"])))
        self.assertEqual(len(proposal.fact_ids), 2)
        self.assertIsNotNone(proposal.keep_id)

    def test_whitespace_variant_detected(self):
        v = self.put("a")
        self.record("ёлка", "высота", "a  b", "a", v)
        self.record("ёлка", "высота", "a b", "b", self.put("b"))
        self.assertEqual(len(self.consolidator.duplicates()), 1)

    def test_tabs_and_newlines_are_whitespace(self):
        v = self.put("a")
        self.record("ёлка", "высота", "a\tb", "a", v)
        self.record("ёлка", "высота", "a b", "b", self.put("b"))
        self.assertEqual(len(self.consolidator.duplicates()), 1)

    def test_identical_values_produce_no_dedupe(self):
        v1 = self.put("a")
        v2 = self.put("b")
        self.record("ёлка", "высота", "42", "a", v1)
        self.record("ёлка", "высота", "42", "b", v2)
        self.assertEqual(self.consolidator.duplicates(), [])

    def test_truly_different_values_produce_no_dedupe(self):
        v1 = self.put("a")
        v2 = self.put("b")
        self.record("ёлка", "высота", "42", "a", v1)
        self.record("ёлка", "высота", "43", "b", v2)
        self.assertEqual(self.consolidator.duplicates(), [])

    def test_punctuation_difference_is_not_a_duplicate(self):
        v = self.put("a")
        self.record("ёлка", "высота", "ёлка", "a", v)
        self.record("ёлка", "высота", "ёлка.", "b", self.put("b"))
        self.assertEqual(self.consolidator.duplicates(), [])

    def test_keep_prefers_literal_with_most_sources(self):
        va = self.put("a")
        vb = self.put("b")
        vc = self.put("c")
        self.record("s", "k", "X", "a", va)
        self.record("s", "k", "X", "b", vb)
        self.record("s", "k", "x", "c", vc)
        proposal = self.consolidator.duplicates()[0]
        # the literal "X" is backed by sources a and b, "x" only by c
        keeper = self.mem.db.execute(
            "SELECT id,value,source FROM facts WHERE id=?",
            (proposal.keep_id,)).fetchone()
        self.assertEqual(keeper[1], "X")
        self.assertEqual(keeper[2], "a")

    def test_keep_tie_break_smallest_id(self):
        va = self.put("a")
        vb = self.put("b")
        first = self.record("s", "k", "X", "a", va)
        self.record("s", "k", "x", "b", vb)
        proposal = self.consolidator.duplicates()[0]
        self.assertEqual(proposal.keep_id, first)

    def test_three_literals_one_cluster(self):
        v = self.put("a")
        self.record("s", "k", "ЁЛКА", "a", v)
        self.record("s", "k", "ёлка", "b", self.put("b"))
        self.record("s", "k", "  ёлка  ", "c", self.put("c"))
        proposals = self.consolidator.duplicates()
        self.assertEqual(len(proposals), 1)
        self.assertEqual(proposals[0].values,
                         tuple(sorted(["ЁЛКА", "ёлка", "  ёлка  "])))
        self.assertEqual(len(proposals[0].fact_ids), 3)

    def test_retracted_member_removed_from_cluster(self):
        v = self.put("a")
        first = self.record("s", "k", "ЁЛКА", "a", v)
        self.record("s", "k", "ёлка", "b", self.put("b"))
        self.facts.retract(first)
        self.assertEqual(self.consolidator.duplicates(), [])

    def test_stale_member_removed_from_cluster(self):
        v1 = self.put("a")
        self.record("s", "k", "ЁЛКА", "a", v1)
        self.record("s", "k", "ёлка", "a", self.put("a", OTHER))
        self.assertEqual(self.consolidator.duplicates(), [])

    def test_dedupe_and_corroborate_can_coexist(self):
        va = self.put("a")
        vb = self.put("b")
        self.record("s", "k", "ЁЛКА", "a", va)
        self.record("s", "k", "ЁЛКА", "b", vb)
        self.record("s", "k", "ёлка", "c", self.put("c"))
        kinds = sorted({p.kind for p in self.consolidator.proposals()})
        self.assertEqual(kinds, sorted(["corroborate", "dedupe"]))

    def test_values_of_different_keys_never_merge(self):
        v = self.put("a")
        self.record("s", "k1", "ЁЛКА", "a", v)
        self.record("s", "k2", "ёлка", "b", self.put("b"))
        self.assertEqual(self.consolidator.duplicates(), [])


class TestProposalShape(unittest.TestCase):
    """The frozen dataclass itself."""

    def _proposal(self):
        return Proposal(kind="corroborate", subject="s", key="k",
                        values=("v",), fact_ids=(1,), sources=("a",),
                        keep_id=None, reason="r")

    def test_frozen(self):
        proposal = self._proposal()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            proposal.kind = "dedupe"

    def test_equality(self):
        self.assertEqual(self._proposal(), self._proposal())

    def test_to_dict_types_are_lists(self):
        dumped = self._proposal().to_dict()
        self.assertIsInstance(dumped["values"], list)
        self.assertIsInstance(dumped["fact_ids"], list)
        self.assertIsInstance(dumped["sources"], list)
        self.assertEqual(json.dumps(dumped), json.dumps(json.loads(
            json.dumps(dumped))))

    def test_to_dict_complete(self):
        dumped = self._proposal().to_dict()
        self.assertEqual(sorted(dumped), sorted([
            "kind", "subject", "key", "values", "fact_ids", "sources",
            "keep_id", "reason"]))


class TestProposalsOrdering(ConsolidatorTestBase):
    """The combined, deterministic view."""

    def test_sorted_by_subject_key_kind(self):
        v = self.put("a")
        w = self.put("b")
        # group "б" gets both kinds, group "а" only corroboration
        self.record("б", "k", "ЁЛКА", "a", v)
        self.record("б", "k", "ёлка", "b", w)
        self.record("б", "k2", "x", "a", v)
        self.record("б", "k2", "x", "b", w)
        self.record("а", "k", "x", "a", v)
        self.record("а", "k", "x", "b", w)
        proposals = self.consolidator.proposals()
        pairs = [(p.subject, p.key, p.kind) for p in proposals]
        self.assertEqual(pairs, sorted(pairs))
        # ("б","k") dedupe + ("б","k2") corroborate + ("а","k") corroborate
        self.assertEqual(len(proposals), 3)

    def test_repeated_calls_identical(self):
        v = self.put("a")
        w = self.put("b")
        self.record("s", "k", "ЁЛКА", "a", v)
        self.record("s", "k", "ёлка", "b", w)
        self.assertEqual(self.consolidator.proposals(),
                         self.consolidator.proposals())

    def test_report_filters_group(self):
        v = self.put("a")
        w = self.put("b")
        self.record("s", "k1", "ЁЛКА", "a", v)
        self.record("s", "k1", "ёлка", "b", w)
        self.record("s", "k2", "x", "a", v)
        self.record("s", "k2", "x", "b", w)
        self.assertEqual(len(self.consolidator.report("s", "k1")), 1)
        self.assertEqual(len(self.consolidator.report("s", "k2")), 1)
        self.assertEqual(self.consolidator.report("s", "нет"), [])

    def test_report_validates_arguments(self):
        with self.assertRaises(ValueError):
            self.consolidator.report("", "k")
        with self.assertRaises(ValueError):
            self.consolidator.report("s", "")
        with self.assertRaises(ValueError):
            self.consolidator.report(None, "k")


class TestSummary(ConsolidatorTestBase):
    """Aggregate counts."""

    def test_empty_book(self):
        summary = self.consolidator.summary()
        self.assertEqual(summary["groups"], 0)
        self.assertEqual(summary["facts"], 0)
        self.assertEqual(summary["proposals"], 0)
        self.assertEqual(summary["by_kind"],
                         {kind: 0 for kind in CONSOLIDATION_KINDS})

    def test_counts(self):
        v = self.put("a")
        w = self.put("b")
        # one corroborated value (2 sources) + one dedupe cluster (2 rows)
        self.record("s", "k1", "42", "a", v)
        self.record("s", "k1", "42", "b", w)
        self.record("s", "k2", "ЁЛКА", "a", v)
        self.record("s", "k2", "ёлка", "b", w)
        summary = self.consolidator.summary()
        self.assertEqual(summary["groups"], 2)
        self.assertEqual(summary["facts"], 4)
        self.assertEqual(summary["proposals"], 2)
        self.assertEqual(summary["by_kind"],
                         {"corroborate": 1, "dedupe": 1})

    def test_by_kind_always_has_every_kind_in_order(self):
        summary = self.consolidator.summary()
        self.assertEqual(list(summary["by_kind"]), list(CONSOLIDATION_KINDS))

    def test_summary_json_serialisable(self):
        json.dumps(self.consolidator.summary())

    def test_retraction_lowers_counts(self):
        v = self.put("a")
        w = self.put("b")
        first = self.record("s", "k", "ЁЛКА", "a", v)
        self.record("s", "k", "ёлка", "b", w)
        # one dedupe cluster (the two literals normalise identically)
        self.assertEqual(self.consolidator.summary()["proposals"], 1)
        self.facts.retract(first)
        self.assertEqual(self.consolidator.summary()["proposals"], 0)


class TestIsolationAndSafety(ConsolidatorTestBase):
    """Book isolation, determinism and strict read-only behaviour."""

    def test_book_isolation(self):
        v = self.put("a")
        w = self.put("b")
        self.record("s", "k", "42", "a", v)
        self.record("s", "k", "42", "b", w)
        other = Memory(self.path, "other")
        self.addCleanup(other.close)
        self.assertEqual(len(Consolidator(other).proposals()), 0)
        self.assertEqual(Consolidator(other).summary()["facts"], 0)

    def test_two_consolidators_agree(self):
        v = self.put("a")
        w = self.put("b")
        self.record("s", "k", "ЁЛКА", "a", v)
        self.record("s", "k", "ёлка", "b", w)
        self.assertEqual(Consolidator(self.mem).proposals(),
                         Consolidator(self.mem).proposals())

    def test_missing_facts_table_is_empty_not_error(self):
        bare = Memory(self.path, "bare")
        self.addCleanup(bare.close)
        consolidator = Consolidator(bare)
        self.assertEqual(consolidator.proposals(), [])
        self.assertEqual(consolidator.summary()["groups"], 0)

    def test_views_never_mutate_the_database(self):
        v = self.put("a")
        w = self.put("b")
        self.record("s", "k1", "42", "a", v)
        self.record("s", "k1", "42", "b", w)
        self.record("s", "k2", "ЁЛКА", "a", v)
        self.record("s", "k2", "ёлка", "b", w)
        before = self.facts_snapshot()
        self.consolidator.corroborations()
        self.consolidator.duplicates()
        self.consolidator.proposals()
        self.consolidator.report("s", "k1")
        self.consolidator.summary()
        self.assertEqual(self.facts_snapshot(), before)

    def test_decisions_do_not_change_consolidation(self):
        # consolidation looks at values, not at decisions: a resolved
        # conflict still yields the same proposals before and after.
        # ``Book.groups`` joins the ``verified`` table, so the facts must
        # be confirmed through the research layer to appear there.
        va = self.mem.put("a", "ёлка ЁЛКА\n")
        vb = self.mem.put("b", "ёлка ёлка\n")
        self.book.confirm("a", va, 1, "ёлка", "k", "ЁЛКА",
                          "2024-01-01", 1.0)
        self.book.confirm("b", vb, 1, "ёлка", "k", "ёлка",
                          "2024-01-01", 1.0)
        rows = self.book.groups()[("ёлка", "k")]
        self.assertEqual(len(rows), 2)
        self.assertEqual(self.book.resolve(rows)["status"], "supported")
        with self.assertRaises(ValueError):
            self.book.choose(rows[0]["id"], "Регистр не создаёт конфликт")
        # A distinct third value creates a real conflict alongside the duplicate.
        vc = self.mem.put("c", "ёлка сосна")
        self.book.confirm("c", vc, 1, "ёлка", "k", "сосна", "2024-01-01", 1.0)
        before = self.consolidator.proposals()
        self.assertEqual(len(before), 1)
        rows = self.book.groups()[("ёлка", "k")]
        self.assertEqual(len(rows), 3)
        self.assertEqual(self.book.resolve(rows)["status"], "conflict")
        # record a decision through the research layer and commit it
        self.book.resolve(rows, choose=rows[0]["id"], reason="тест")
        self.mem.db.commit()
        self.assertEqual(self.consolidator.proposals(), before)

    def test_retracting_a_cluster_member_can_remove_its_dedupe(self):
        v = self.put("a")
        w = self.put("b")
        first = self.record("s", "k", "ЁЛКА", "a", v)
        self.record("s", "k", "ёлка", "b", w)
        self.assertEqual(len(self.consolidator.duplicates()), 1)
        self.facts.retract(first)
        self.assertEqual(self.consolidator.duplicates(), [])

    def test_new_source_version_makes_old_rows_stale(self):
        v1 = self.put("a")
        self.record("s", "k", "ЁЛКА", "a", v1)
        self.record("s", "k", "ЁЛКА", "b", self.put("b"))
        # both rows cite current versions of their own sources here, so
        # the agreeing value is corroborated...
        self.assertEqual(len(self.consolidator.corroborations()), 1)
        # ...until source "a" gets a newer version and its row goes stale
        self.mem.put("a", OTHER)
        self.assertEqual(self.consolidator.corroborations(), [])
        self.assertEqual(self.consolidator.summary()["facts"], 1)


class TestIntegrationWithOtherLayers(ConsolidatorTestBase):
    """Consolidation next to lifecycle, conflicts and evidence quality."""

    def test_conflicting_group_has_no_consolidation_proposal(self):
        # "42" vs "43" is a conflict (stage 4), never a dedupe (stage 6)
        v1 = self.put("a")
        v2 = self.put("b")
        self.record("s", "k", "42", "a", v1)
        self.record("s", "k", "43", "b", v2)
        self.assertEqual(self.consolidator.proposals(), [])

    def test_retracted_value_disappears_from_all_views(self):
        v = self.put("a")
        first = self.record("s", "k", "ЁЛКА", "a", v)
        self.record("s", "k", "ёлка", "b", self.put("b"))
        self.facts.retract(first)
        self.assertEqual(self.consolidator.proposals(), [])
        self.assertEqual(self.consolidator.summary()["facts"], 1)

    def test_assess_agrees_on_corroborated_group(self):
        # the same two agreeing sources that corroborate here must also
        # raise the group score in evidence quality (stage 2)
        from knit.evidence_quality import Evidence, assess
        v1 = self.put("a")
        v2 = self.put("b")
        self.record("s", "k", "42", "a", v1)
        self.record("s", "k", "42", "b", v2)
        proposal = self.consolidator.corroborations()[0]
        evidences = [Evidence.from_row(row)
                     for row in self.facts.list_facts("s", "k")]
        quality = assess(evidences)[("s", "k")]
        self.assertEqual(quality.n_sources, len(proposal.sources))
        self.assertEqual(quality.score > 0.5, True)


if __name__ == "__main__":
    unittest.main()