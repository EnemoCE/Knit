# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 8: end-to-end integration scenarios for the memory layer.

Each scenario drives one complete workflow through several modules at once —
raw facts, verified research, conflict analysis, consolidation, lifecycle,
the knowledge graph, the RAG context builder and the search layer — over
temporary SQLite databases. Every connection is closed by ``addCleanup``.
"""
import json
import os
import tempfile
import unittest

from knit import search
from knit.conflict_analysis import ConflictAnalyzer
from knit.consolidation import Consolidator, normalize
from knit.evidence_quality import Evidence, assess
from knit.facts import Facts
from knit.knowledge_graph import KnowledgeGraph
from knit.knowledge_lifecycle import Lifecycle
from knit.memory import Memory
from knit.memory_context import (DEFAULT_CHAR_BUDGET, DEFAULT_TOP_K,
                                 MemoryContext)
from knit.research import Book

#: Three lines; ``Book.confirm`` requires the cited line to contain the
#: subject and the value, so sources carry them explicitly.
BODY = "alpha one\nalpha two\ngamma three"
#: Two consecutive versions of one source, with no shared query terms.
OLD_BODY = "alpha uno\nalpha dos"
NEW_BODY = "beta uno\nbeta dos"


class IntegrationTestBase(unittest.TestCase):
    """Temporary database, book ``t``, automatic connection cleanup."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "mem.sqlite")
        self.mem = Memory(self.path, "t")
        self.addCleanup(self.mem.close)
        self.book = Book(self.mem)
        self.facts = Facts(self.mem)
        self.analyzer = ConflictAnalyzer(self.mem)
        self.consolidator = Consolidator(self.mem)
        self.lifecycle = Lifecycle(self.mem)
        self.context = MemoryContext(self.mem)

    def put(self, name, body=BODY):
        """Store a source and return its version number."""
        return self.mem.put(name, body)

    def record(self, subject, key, value, source, version, line=1):
        """Record a raw fact and return its id."""
        return self.facts.record(subject, key, value, source, version, line)


class TestScenario01FullLifecycle(IntegrationTestBase):
    """Scenario 1: a contested fact travels through every layer."""

    def _setup(self):
        version = self.put("notes")
        f1 = self.record("alpha", "state", "one", "notes", version, 1)
        f2 = self.record("alpha", "state", "two", "notes", version, 2)
        return version, f1, f2

    def _confirm_both(self, version, f1, f2):
        """Verify one fact per value; ``confirm`` reuses the raw rows.

        ``facts`` has a UNIQUE(book, subject, key, value, source, version,
        line) constraint, so confirming a tuple that already exists returns
        the existing id instead of inserting a new row.
        """
        g1 = self.book.confirm("notes", version, 1, "alpha", "state",
                               "one", "2024-01-01", 0.9)
        g2 = self.book.confirm("notes", version, 2, "alpha", "state",
                               "two", "2024-01-02", 0.8)
        self.assertEqual((g1, g2), (f1, f2))
        return g1, g2

    def test_raw_conflict_detected_then_resolved_by_choose(self):
        version, f1, f2 = self._setup()
        conflict = self.analyzer.report("alpha", "state")
        self.assertIsNotNone(conflict)
        self.assertFalse(conflict.resolved)
        self.assertEqual(conflict.kind, "textual")
        self.assertEqual(conflict.severity, "low")
        self.assertEqual(conflict.row_ids, (f1, f2))
        self.assertEqual(self.analyzer.summary()["open"], 1)

        # Verifying both values creates a clash inside the verified view.
        self._confirm_both(version, f1, f2)
        self.assertFalse(self.analyzer.report("alpha", "state").resolved)

        result = self.book.choose(f2, "приоритет подтверждённой версии")
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["current"], f2)
        conflict = self.analyzer.report("alpha", "state")
        self.assertTrue(conflict.resolved)
        self.assertEqual(conflict.winner, f2)
        self.assertEqual(conflict.reason, "приоритет подтверждённой версии")
        self.assertEqual(conflict.row_ids, (f1, f2))
        self.assertEqual(self.analyzer.summary()["open"], 0)
        self.assertEqual(self.analyzer.summary()["resolved"], 1)

    def test_resolution_keeps_every_view_consistent(self):
        version, f1, f2 = self._setup()
        self._confirm_both(version, f1, f2)
        self.book.choose(f2, "решение")

        # The lifecycle layer reflects the decision: the loser is superseded,
        # the winner stays active.
        self.assertEqual(self.lifecycle.state(f1), "superseded")
        self.assertEqual(self.lifecycle.state(f2), "active")
        summary = self.lifecycle.summary()
        self.assertEqual(summary["superseded"], 1)
        self.assertEqual(summary["active"], 1)

        # The graph mirrors the live facts: the duplicate "two" collapses.
        graph = KnowledgeGraph.from_facts(self.facts.list_facts("alpha",
                                                                "state"))
        self.assertEqual(graph.nodes, ["alpha", "one", "two"])
        self.assertEqual(graph.edges, [("alpha", "state", "one"),
                                       ("alpha", "state", "two")])

        # Retrieval still works, and lines cite the smallest live fact.
        built = self.context.build("alpha one")
        self.assertEqual(built["status"], "found")
        self.assertEqual({item["fact_id"] for item in built["items"]},
                         {f2})
        self.assertNotIn("alpha one", built["text"])
        self.assertEqual(search.answer(self.mem, "alpha one")["status"],
                         "found")

        # Only verified facts appear in the research view; both confirmed
        # rows are there, ordered by id.
        groups = self.book.groups()
        self.assertEqual([row["id"] for rows in groups.values()
                          for row in rows], [f1, f2])


class TestScenario02ConflictDecision(IntegrationTestBase):
    """Scenario 2: a confirmed conflict is closed by an explicit decision."""

    def _two_values(self):
        body = "город столица Москва\nгород столица Париж"
        version = self.put("notes", body)
        f1 = self.book.confirm("notes", version, 1, "город", "столица",
                               "Москва", "2024-01-01", 0.9)
        f2 = self.book.confirm("notes", version, 2, "город", "столица",
                               "Париж", "2024-01-02", 0.8)
        return f1, f2

    def test_conflict_report_shape(self):
        f1, f2 = self._two_values()
        conflict = self.analyzer.report("город", "столица")
        self.assertEqual(conflict.subject, "город")
        self.assertEqual(conflict.key, "столица")
        self.assertEqual(conflict.n_values, 2)
        self.assertEqual(conflict.n_sources, 1)
        self.assertEqual(conflict.kind, "textual")
        self.assertEqual(conflict.severity, "low")
        self.assertFalse(conflict.resolved)
        self.assertIsNone(conflict.winner)
        self.assertEqual(conflict.row_ids, (f1, f2))

        summary = self.analyzer.summary()
        self.assertEqual(summary["groups"], 1)
        self.assertEqual(summary["open"], 1)
        self.assertEqual(summary["resolved"], 0)
        self.assertEqual(summary["by_kind"]["textual"], 1)
        self.assertEqual(summary["by_severity"]["low"], 1)
        self.assertEqual(summary["by_kind"]["numeric"], 0)
        self.assertEqual(summary["by_severity"]["high"], 0)

    def test_changed_evidence(self):
        a,b = self._two_values()
        self.book.choose(b, "review")
        ctx = MemoryContext(self.book, top_k=1)
        self.assertIn("Париж", ctx.build("город")["text"])
        self.put("new", "город столица Рим")
        c = self.book.confirm("new",1,1,"город","столица","Рим","2026-01-01",1)
        self.assertFalse(self.analyzer.report("город","столица").resolved)
        self.assertEqual(self.lifecycle.state(c), "disputed")
        self.book.choose(b, "review")
        self.facts.retract(b)
        self.assertFalse(self.analyzer.report("город","столица").resolved)
        self.assertEqual(self.lifecycle.state(a), "disputed")
        self.assertEqual(ctx.build("город")["text"], "")

    def test_repeated_source(self):
        from knit.evidence_quality import Evidence, assess
        a = Evidence("x","y","z","a",1,1)
        b = Evidence("x","y","z","b",1,1,confidence=0.2)
        self.assertEqual(assess([a,b]), assess([a]*9+[b]))

    def test_choose_closes_the_conflict(self):
        f1, f2 = self._two_values()
        result = self.book.choose(f2, "приоритет второго значения")
        self.assertEqual(result["status"], "resolved")
        self.assertEqual(result["current"], f2)

        conflict = self.analyzer.report("город", "столица")
        self.assertTrue(conflict.resolved)
        self.assertEqual(conflict.winner, f2)
        self.assertEqual(conflict.reason, "приоритет второго значения")
        self.assertEqual(self.analyzer.summary()["open"], 0)
        self.assertEqual(self.analyzer.open_conflicts(), [])
        self.assertEqual(self.lifecycle.state(f1), "superseded")
        self.assertEqual(self.lifecycle.state(f2), "active")

    def test_choose_requires_reason_and_active_fact(self):
        f1, _f2 = self._two_values()
        with self.assertRaises(ValueError):
            self.book.choose(f1, "")
        with self.assertRaises(ValueError):
            self.book.choose(999, "нет такого факта")


class TestScenario03VersionUpgrade(IntegrationTestBase):
    """Scenario 3: upgrading a source retires the facts citing it."""

    def test_upgrade_removes_fact_from_live_views(self):
        v1 = self.mem.put("notes", OLD_BODY)
        f1 = self.book.confirm("notes", v1, 1, "alpha", "state", "uno",
                               "2024-01-01", 0.9)
        self.assertIn(("alpha", "state"), self.book.groups())

        v2 = self.mem.put("notes", NEW_BODY)
        self.assertNotEqual(v1, v2)

        self.assertEqual(self.book.groups(), {})
        self.assertEqual(self.facts.list_facts("alpha", "state"), [])
        history = self.facts.list_facts("alpha", "state",
                                        include_history=True)
        self.assertEqual([row["id"] for row in history], [f1])
        self.assertIsNone(history[0]["retracted_utc"])
        self.assertEqual(history[0]["version"], v1)
        self.assertEqual(self.lifecycle.state(f1), "stale")

    def test_upgrade_switches_retrieval_to_the_new_version(self):
        v1 = self.mem.put("notes", OLD_BODY)
        self.book.confirm("notes", v1, 1, "alpha", "state", "uno",
                          "2024-01-01", 0.9)
        self.mem.put("notes", NEW_BODY)

        # Baseline search requires every term; the old line is gone.
        self.assertEqual(search.answer(self.mem, "alpha uno")["status"],
                         "insufficient_evidence")
        self.assertEqual(search.answer(self.mem, "beta uno")["status"],
                         "found")
        # The RAG corpus only holds current text.
        self.assertEqual(self.context.build("zeta")["status"],
                         "insufficient_evidence")
        self.assertEqual(self.context.build("beta uno")["status"], "found")

    def test_old_version_body_stays_in_history(self):
        v1 = self.mem.put("notes", OLD_BODY)
        v2 = self.mem.put("notes", NEW_BODY)
        history = self.mem.history("notes")
        self.assertEqual([row[0] for row in history], [v1, v2])
        self.assertEqual([row[1] for row in history], [OLD_BODY, NEW_BODY])
        current = self.mem.current()
        self.assertEqual([(name, version, body)
                          for name, version, body in current],
                         [("notes", v2, NEW_BODY)])


class TestScenario04Corroboration(IntegrationTestBase):
    """Scenario 4: two independent sources corroborate one value."""

    def _two_sources_same_value(self):
        self.put("s1")
        self.put("s2")
        i1 = self.record("город", "столица", "Москва", "s1", 1, 1)
        i2 = self.record("город", "столица", "Москва", "s2", 1, 1)
        return i1, i2

    def test_assess_rewards_corroboration(self):
        self._two_sources_same_value()
        rows = self.facts.list_facts("город", "столица")
        quality = assess([Evidence.from_row(row) for row in rows])[
            ("город", "столица")]
        self.assertEqual(quality.score, 0.75)  # boost(2) * 1.0
        self.assertEqual(quality.label, "strong")
        self.assertEqual(quality.n_sources, 2)
        self.assertEqual(quality.values, ("Москва",))
        self.assertEqual(quality.sources, ("s1", "s2"))

    def test_single_source_is_weaker(self):
        self.put("s1")
        self.record("город", "столица", "Москва", "s1", 1, 1)
        rows = self.facts.list_facts("город", "столица")
        quality = assess([Evidence.from_row(row) for row in rows])[
            ("город", "столица")]
        self.assertEqual(quality.score, 0.5)  # boost(1) * 1.0
        self.assertEqual(quality.label, "moderate")
        self.assertEqual(quality.n_sources, 1)

    def test_consolidator_proposes_nothing_to_delete(self):
        i1, i2 = self._two_sources_same_value()
        proposals = self.consolidator.proposals()
        self.assertEqual(len(proposals), 1)
        proposal = proposals[0]
        self.assertEqual(proposal.kind, "corroborate")
        self.assertIsNone(proposal.keep_id)
        self.assertEqual(proposal.values, ("Москва",))
        self.assertEqual(proposal.fact_ids, (i1, i2))
        self.assertEqual(proposal.sources, ("s1", "s2"))
        summary = self.consolidator.summary()
        self.assertEqual(summary["by_kind"]["corroborate"], 1)
        self.assertEqual(summary["by_kind"]["dedupe"], 0)

    def test_corroborated_value_is_not_a_conflict(self):
        self._two_sources_same_value()
        self.assertIsNone(self.analyzer.report("город", "столица"))
        self.assertEqual(self.analyzer.summary()["open"], 0)


class TestScenario05Dedupe(IntegrationTestBase):
    """Scenario 5: case variants merge, yet the analyzer still sees both.

    The two layers answer different questions on purpose: consolidation
    proposes merging values that differ only in case or whitespace, while
    the conflict analyzer reports the disagreement between the literal
    values as an open (high severity) conflict.
    """

    def _case_variants(self):
        self.put("s1")
        self.put("s2")
        self.put("s3")
        i1 = self.record("город", "столица", "Москва", "s1", 1, 1)
        i2 = self.record("город", "столица", "москва", "s2", 1, 1)
        i3 = self.record("город", "столица", "москва", "s3", 1, 1)
        return i1, i2, i3

    def test_dedupe_proposal_picks_the_best_kept_value(self):
        i1, i2, i3 = self._case_variants()
        proposals = self.consolidator.proposals()
        self.assertEqual([p.kind for p in proposals], ["corroborate",
                                                      "dedupe"])
        dedupe = proposals[1]
        self.assertEqual(dedupe.values, ("Москва", "москва"))
        self.assertEqual(dedupe.fact_ids, (i1, i2, i3))
        self.assertEqual(dedupe.sources, ("s1", "s2", "s3"))
        # "москва" is backed by two sources; ties go to the smallest id.
        self.assertEqual(dedupe.keep_id, i2)

    def test_analyzer_still_reports_a_textual_conflict(self):
        self._case_variants()
        conflict = self.analyzer.report("город", "столица")
        self.assertIsNotNone(conflict)
        self.assertEqual(conflict.kind, "textual")
        self.assertEqual(conflict.severity, "high")
        self.assertEqual(conflict.n_values, 2)
        self.assertEqual(conflict.n_sources, 3)
        self.assertFalse(conflict.resolved)
        self.assertEqual(self.analyzer.summary()["open"], 1)

    def test_normalize_collapses_case_and_whitespace(self):
        self.assertEqual(normalize("  Москва  "), "москва")
        self.assertEqual(normalize("москва"), normalize("  МОСКВА "))
        with self.assertRaises(ValueError):
            normalize(42)


class TestScenario06Retraction(IntegrationTestBase):
    """Scenario 6: retraction is audited, views adapt, sources stay."""

    def test_retraction_is_idempotent(self):
        version = self.put("notes")
        f1 = self.record("alpha", "state", "one", "notes", version, 1)
        self.assertTrue(self.facts.retract(f1))
        self.assertFalse(self.facts.retract(f1))
        self.assertEqual(self.facts.list_facts("alpha", "state"), [])
        history = self.facts.list_facts("alpha", "state",
                                        include_history=True)
        self.assertEqual(len(history), 1)
        self.assertIsNotNone(history[0]["retracted_utc"])
        self.assertEqual(self.lifecycle.state(f1), "retracted")
        self.assertEqual(self.lifecycle.summary()["retracted"], 1)

    def test_retracted_confirmed_fact_leaves_verified_views(self):
        version = self.put("notes")
        g1 = self.book.confirm("notes", version, 1, "alpha", "state",
                               "one", "2024-01-01", 0.9)
        self.assertTrue(self.facts.retract(g1))
        self.assertEqual(self.book.groups(), {})
        with self.assertRaises(ValueError):
            self.book.choose(g1, "нет такого факта")
        self.assertEqual(self.analyzer.summary()["open"], 0)
        self.assertEqual(self.facts.resolve("alpha", "state")["status"],
                         "unknown")

    def test_retraction_preserves_the_source_text(self):
        version = self.put("notes")
        f1 = self.record("alpha", "state", "one", "notes", version, 1)
        self.facts.retract(f1)
        # The sources table is untouched: the quote is still retrievable.
        self.assertEqual(search.answer(self.mem, "alpha one")["status"],
                         "found")
        self.assertEqual(search.answer(self.mem, "alpha one")["answer"],
                         "alpha one")
        built = self.context.build("alpha one")
        self.assertEqual(built["status"], "found")
        # The lines stay in the corpus, but no live fact cites them.
        self.assertEqual({item["fact_id"] for item in built["items"]},
                         {None})


class TestScenario07RagQuestion(IntegrationTestBase):
    """Scenario 7: a RAG question yields a JSON-serialisable context."""

    def test_build_result_is_json_round_trippable(self):
        self.put("notes")
        built = self.context.build("alpha one")
        restored = json.loads(json.dumps(built, ensure_ascii=False))
        self.assertEqual(restored, built)
        self.assertEqual(sorted(built),
                         ["char_budget", "chars", "items", "question",
                          "status", "text", "top_k"])
        self.assertEqual(built["question"], "alpha one")
        self.assertEqual(built["top_k"], DEFAULT_TOP_K)
        self.assertEqual(built["char_budget"], DEFAULT_CHAR_BUDGET)
        self.assertEqual(built["chars"], len(built["text"]))
        self.assertEqual(built["status"], "found")

    def test_status_vocabulary_matches_search(self):
        self.put("notes")
        for question in ("alpha one", "zeta"):
            self.assertEqual(self.context.build(question)["status"],
                             search.answer(self.mem, question)["status"])

    def test_items_cite_the_smallest_live_fact(self):
        version = self.put("notes")
        f1 = self.record("alpha", "state", "one", "notes", version, 1)
        f2 = self.record("alpha", "state", "two", "notes", version, 2)
        built = self.context.build("alpha one")
        self.assertEqual({item["fact_id"] for item in built["items"]},
                         {f1, f2})
        self.facts.retract(f2)
        built = self.context.build("alpha one")
        # Line 1 still cites f1; line 2 loses its annotation.
        self.assertEqual({item["fact_id"] for item in built["items"]},
                         {f1, None})


class TestScenario08BookIsolation(unittest.TestCase):
    """Scenario 8: two books on one database file never see each other."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        path = os.path.join(self._tmp.name, "mem.sqlite")
        self.mem_a = Memory(path, "alpha")
        self.mem_b = Memory(path, "beta")
        self.addCleanup(self.mem_a.close)
        self.addCleanup(self.mem_b.close)
        self.facts_a = Facts(self.mem_a)
        self.facts_b = Facts(self.mem_b)
        self.va = self.mem_a.put("notes", "alpha one\nalpha two")
        self.vb = self.mem_b.put("notes", "beta uno\nbeta dos")

    def test_facts_and_retraction_are_scoped(self):
        ida = self.facts_a.record("alpha", "state", "one", "notes",
                                  self.va, 1)
        idb = self.facts_b.record("alpha", "state", "one", "notes",
                                  self.vb, 1)
        # A fact of one book can never be retracted through the other.
        self.assertFalse(self.facts_a.retract(idb))
        self.assertFalse(self.facts_b.retract(ida))
        self.assertTrue(self.facts_a.retract(ida))
        self.assertEqual(len(self.facts_a.list_facts("alpha", "state")), 0)
        self.assertEqual(len(self.facts_b.list_facts("alpha", "state")), 1)
        self.assertEqual(self.facts_b.resolve("alpha", "state")["status"],
                         "supported")
        lifecycle = Lifecycle(self.mem_a)
        self.assertEqual(lifecycle.state(idb), "unknown")
        self.assertEqual(lifecycle.state(ida), "retracted")

    def test_views_are_book_scoped(self):
        self.facts_a.record("alpha", "state", "one", "notes", self.va, 1)
        self.facts_a.record("alpha", "state", "two", "notes", self.va, 2)
        self.facts_b.record("alpha", "state", "one", "notes", self.vb, 1)
        analyzer_a = ConflictAnalyzer(self.mem_a)
        analyzer_b = ConflictAnalyzer(self.mem_b)
        self.assertEqual(analyzer_a.summary()["open"], 1)
        self.assertEqual(analyzer_b.summary()["open"], 0)

        context_a = MemoryContext(self.mem_a)
        self.assertEqual(context_a.build("beta uno")["status"],
                         "insufficient_evidence")
        self.assertEqual(context_a.build("alpha one")["status"], "found")
        self.assertEqual(search.answer(self.mem_a, "beta uno")["status"],
                         "insufficient_evidence")
        self.assertEqual(search.answer(self.mem_a, "alpha one")["status"],
                         "found")

        book_a = Book(self.mem_a)
        book_b = Book(self.mem_b)
        book_a.confirm("notes", self.va, 1, "alpha", "state", "one",
                       "2024-01-01", 0.9)
        book_b.confirm("notes", self.vb, 1, "beta", "state", "uno",
                       "2024-01-01", 0.9)
        self.assertEqual({key: len(rows) for key, rows
                          in book_a.groups().items()},
                         {("alpha", "state"): 1})
        self.assertEqual({key: len(rows) for key, rows
                          in book_b.groups().items()},
                         {("beta", "state"): 1})


class TestScenario09GraphPipeline(IntegrationTestBase):
    """Scenario 9: the graph mirrors the live-facts pipeline."""

    def _graph_from_groups(self):
        """Graph over the verified view; ``groups()`` rows lack subject/key."""
        rows = [dict(row, subject=subject, key=key)
                for (subject, key), group in self.book.groups().items()
                for row in group]
        return KnowledgeGraph.from_facts(rows)

    def test_graph_from_recorded_facts(self):
        version = self.put("notes")
        self.record("alpha", "state", "one", "notes", version, 1)
        self.record("alpha", "state", "two", "notes", version, 2)
        self.record("alpha", "state", "one", "notes", version, 1)
        graph = KnowledgeGraph.from_facts(self.facts.list_facts("alpha",
                                                                "state"))
        self.assertEqual(graph.nodes, ["alpha", "one", "two"])
        self.assertEqual(graph.edges, [("alpha", "state", "one"),
                                       ("alpha", "state", "two")])
        self.assertEqual(graph.stats(), {"nodes": 3, "edges": 2,
                                         "components": 1, "isolated": 0,
                                         "self_loops": 0})
        self.assertEqual(graph.to_dict(),
                         {"nodes": ["alpha", "one", "two"],
                          "edges": [["alpha", "state", "one"],
                                    ["alpha", "state", "two"]]})
        self.assertEqual(graph.path("alpha", "one"), ["alpha", "one"])
        # ``path`` follows edge direction: "one" has no outgoing edge.
        self.assertIsNone(graph.path("one", "two"))
        self.assertEqual(graph.connected_components(),
                         [["alpha", "one", "two"]])
        self.assertIn("alpha", graph)
        self.assertEqual(len(graph), 3)

    def test_graph_from_verified_groups(self):
        version = self.put("notes")
        g1 = self.book.confirm("notes", version, 1, "alpha", "state",
                               "one", "2024-01-01", 0.9)
        g2 = self.book.confirm("notes", version, 2, "alpha", "state",
                               "two", "2024-01-02", 0.8)
        self.assertNotEqual(g1, g2)
        rows = self.book.groups()[("alpha", "state")]
        self.assertEqual([row["id"] for row in rows], sorted((g1, g2)))
        graph = self._graph_from_groups()
        self.assertEqual(graph.nodes, ["alpha", "one", "two"])
        self.assertEqual(graph.stats()["nodes"], 3)
        # Retraction drops the node when the graph is rebuilt.
        self.facts.retract(g1)
        graph = self._graph_from_groups()
        self.assertEqual(graph.nodes, ["alpha", "two"])

    def test_empty_graph_views(self):
        graph = KnowledgeGraph.from_facts([])
        self.assertEqual(graph.nodes, [])
        self.assertEqual(graph.edges, [])
        self.assertEqual(graph.stats(), {"nodes": 0, "edges": 0,
                                         "components": 0, "isolated": 0,
                                         "self_loops": 0})
        self.assertEqual(graph.to_dict(), {"nodes": [], "edges": []})
        self.assertEqual(len(graph), 0)


def _determinism_blobs():
    """Build every deterministic view in a fresh database, JSON-encoded."""
    tmp = tempfile.TemporaryDirectory()
    mem = Memory(os.path.join(tmp.name, "mem.sqlite"), "t")
    try:
        book = Book(mem)
        facts = Facts(mem)
        version = mem.put("notes", BODY)
        mem.put("other", BODY)
        facts.record("alpha", "state", "one", "notes", version, 1)
        facts.record("alpha", "state", "two", "notes", version, 2)
        facts.record("alpha", "state", "one", "other", version, 1)
        g1 = book.confirm("notes", version, 1, "alpha", "state", "one",
                          "2024-01-01", 0.9)
        g2 = book.confirm("notes", version, 2, "alpha", "state", "two",
                          "2024-01-02", 0.8)
        analyzer = ConflictAnalyzer(mem)
        consolidator = Consolidator(mem)
        lifecycle = Lifecycle(mem)
        context = MemoryContext(mem)
        graph = KnowledgeGraph.from_facts(facts.list_facts("alpha", "state"))
        views = {
            "analyzer_summary": analyzer.summary(),
            "open_conflicts": [c.to_dict() for c in analyzer.open_conflicts()],
            "consolidator_summary": consolidator.summary(),
            "proposals": [p.to_dict() for p in consolidator.proposals()],
            "lifecycle_summary": lifecycle.summary(),
            "lifecycle_states": sorted(lifecycle.state(fid) for fid in (g1, g2)),
            "context_found": context.build("alpha one"),
            "context_missing": context.build("zeta"),
            "graph": graph.to_dict(),
            "graph_stats": graph.stats(),
            "search_found": search.answer(mem, "alpha one"),
            "search_missing": search.answer(mem, "zeta"),
            "groups": {json.dumps(list(key)): rows
                       for key, rows in book.groups().items()},
        }
        return {name: json.dumps(view, sort_keys=True, ensure_ascii=False)
                for name, view in views.items()}
    finally:
        mem.close()
        tmp.cleanup()


class TestScenario10Determinism(unittest.TestCase):
    """Scenario 10: two fresh databases produce byte-identical views."""

    def test_views_are_identical_across_databases(self):
        first = _determinism_blobs()
        second = _determinism_blobs()
        self.assertEqual(len(first), 13)
        self.assertEqual(sorted(first), sorted(second))
        for name in first:
            self.assertEqual(first[name], second[name], name)


if __name__ == "__main__":
    unittest.main()