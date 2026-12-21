# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 5: tests for ``knit.knowledge_graph.KnowledgeGraph``.

The graph is pure in-memory: no database is opened anywhere in this file.
"""
import json
import os
import tempfile
import unittest

from knit.facts import Facts
from knit.knowledge_graph import KnowledgeGraph
from knit.memory import Memory


class TestAddRemoveNodes(unittest.TestCase):
    """Node construction, idempotence and validation."""

    def setUp(self):
        self.graph = KnowledgeGraph()

    def test_add_node_new_returns_true(self):
        self.assertTrue(self.graph.add_node("ёлка"))

    def test_add_node_duplicate_returns_false(self):
        self.graph.add_node("ёлка")
        self.assertFalse(self.graph.add_node("ёлка"))

    def test_nodes_are_sorted_and_unique(self):
        for label in ("кот", "ёлка", "барс", "ёлка"):
            self.graph.add_node(label)
        self.assertEqual(self.graph.nodes, ["барс", "кот", "ёлка"])

    def test_node_count(self):
        self.assertEqual(self.graph.node_count(), 0)
        self.graph.add_node("a")
        self.graph.add_node("b")
        self.assertEqual(self.graph.node_count(), 2)

    def test_has_node(self):
        self.graph.add_node("a")
        self.assertTrue(self.graph.has_node("a"))
        self.assertFalse(self.graph.has_node("b"))

    def test_contains_operator(self):
        self.graph.add_node("a")
        self.assertIn("a", self.graph)
        self.assertNotIn("b", self.graph)

    def test_contains_with_non_string_is_false(self):
        self.graph.add_node("a")
        self.assertNotIn(42, self.graph)

    def test_len_is_node_count(self):
        self.graph.add_node("a")
        self.graph.add_node("b")
        self.assertEqual(len(self.graph), 2)

    def test_add_node_rejects_empty_string(self):
        with self.assertRaises(ValueError):
            self.graph.add_node("")

    def test_add_node_rejects_whitespace(self):
        with self.assertRaises(ValueError):
            self.graph.add_node("   ")

    def test_add_node_rejects_non_string(self):
        for label in (None, 42, b"bytes", ["list"]):
            with self.assertRaises(ValueError):
                self.graph.add_node(label)

    def test_remove_node_existing_returns_true(self):
        self.graph.add_node("a")
        self.assertTrue(self.graph.remove_node("a"))

    def test_remove_node_missing_returns_false(self):
        self.assertFalse(self.graph.remove_node("ghost"))

    def test_remove_node_drops_incident_edges(self):
        self.graph.add_edge("a", "r", "b")
        self.graph.add_edge("b", "r", "a")
        self.graph.add_edge("a", "s", "c")
        self.assertTrue(self.graph.remove_node("a"))
        self.assertEqual(self.graph.nodes, ["b", "c"])
        self.assertEqual(self.graph.edges, [])

    def test_remove_node_keeps_unrelated_structure(self):
        self.graph.add_edge("a", "r", "b")
        self.graph.add_edge("c", "s", "d")
        self.graph.remove_node("a")
        self.assertEqual(self.graph.edges, [("c", "s", "d")])

    def test_remove_node_validates_label(self):
        with self.assertRaises(ValueError):
            self.graph.remove_node("")
        with self.assertRaises(ValueError):
            self.graph.remove_node(None)

    def test_readd_after_remove(self):
        self.graph.add_node("a")
        self.graph.remove_node("a")
        self.assertEqual(self.graph.node_count(), 0)
        self.assertTrue(self.graph.add_node("a"))


class TestAddRemoveEdges(unittest.TestCase):
    """Edge construction, idempotence and validation."""

    def setUp(self):
        self.graph = KnowledgeGraph()

    def test_add_edge_creates_endpoints(self):
        self.assertTrue(self.graph.add_edge("a", "r", "b"))
        self.assertEqual(self.graph.nodes, ["a", "b"])

    def test_add_edge_duplicate_returns_false(self):
        self.assertTrue(self.graph.add_edge("a", "r", "b"))
        self.assertFalse(self.graph.add_edge("a", "r", "b"))
        self.assertEqual(self.graph.edge_count(), 1)

    def test_edges_sorted_view(self):
        self.graph.add_edge("b", "r", "a")
        self.graph.add_edge("a", "s", "c")
        self.graph.add_edge("a", "r", "b")
        self.assertEqual(self.graph.edges,
                         [("a", "r", "b"), ("a", "s", "c"), ("b", "r", "a")])

    def test_edge_count(self):
        self.assertEqual(self.graph.edge_count(), 0)
        self.graph.add_edge("a", "r", "b")
        self.assertEqual(self.graph.edge_count(), 1)

    def test_has_edge(self):
        self.graph.add_edge("a", "r", "b")
        self.assertTrue(self.graph.has_edge("a", "r", "b"))
        self.assertFalse(self.graph.has_edge("a", "r", "c"))
        self.assertFalse(self.graph.has_edge("a", "s", "b"))

    def test_has_edge_validates(self):
        with self.assertRaises(ValueError):
            self.graph.has_edge("", "r", "b")
        with self.assertRaises(ValueError):
            self.graph.has_edge("a", "", "b")
        with self.assertRaises(ValueError):
            self.graph.has_edge("a", "r", "")

    def test_remove_edge_existing_returns_true(self):
        self.graph.add_edge("a", "r", "b")
        self.assertTrue(self.graph.remove_edge("a", "r", "b"))
        self.assertEqual(self.graph.edge_count(), 0)

    def test_remove_edge_missing_returns_false(self):
        self.assertFalse(self.graph.remove_edge("a", "r", "b"))

    def test_remove_edge_keeps_nodes(self):
        self.graph.add_edge("a", "r", "b")
        self.graph.remove_edge("a", "r", "b")
        self.assertEqual(self.graph.nodes, ["a", "b"])

    def test_remove_edge_validates(self):
        with self.assertRaises(ValueError):
            self.graph.remove_edge(None, "r", "b")

    def test_add_edge_rejects_each_blank_field(self):
        for src, rel, dst in (("", "r", "b"), ("a", "", "b"), ("a", "r", "")):
            with self.assertRaises(ValueError):
                self.graph.add_edge(src, rel, dst)

    def test_add_edge_rejects_non_string_fields(self):
        with self.assertRaises(ValueError):
            self.graph.add_edge(42, "r", "b")
        with self.assertRaises(ValueError):
            self.graph.add_edge("a", None, "b")
        with self.assertRaises(ValueError):
            self.graph.add_edge("a", "r", ["v"])

    def test_self_loop_allowed(self):
        self.assertTrue(self.graph.add_edge("a", "r", "a"))
        self.assertTrue(self.graph.has_edge("a", "r", "a"))
        self.assertEqual(self.graph.nodes, ["a"])

    def test_add_triple_matches_add_edge(self):
        self.assertTrue(self.graph.add_triple("a", "r", "b"))
        self.assertFalse(self.graph.add_triple("a", "r", "b"))
        self.assertEqual(self.graph.edges, [("a", "r", "b")])

    def test_parallel_relations_between_same_nodes(self):
        self.graph.add_edge("a", "высота", "b")
        self.graph.add_edge("a", "возраст", "b")
        self.assertEqual(self.graph.edge_count(), 2)


class TestQueries(unittest.TestCase):
    """degree, neighbors, predecessors."""

    def setUp(self):
        self.graph = KnowledgeGraph()
        self.graph.add_edge("ёлка", "высота", "42")
        self.graph.add_edge("ёлка", "возраст", "5")
        self.graph.add_edge("барс", "высота", "42")
        self.graph.add_edge("кот", "порода", "мяу")

    def test_degree_counts_in_and_out(self):
        self.assertEqual(self.graph.degree("ёлка"), 2)
        # "42" is a value reached by two edges: from ёлка and from барс
        self.assertEqual(self.graph.degree("42"), 2)
        self.assertEqual(self.graph.degree("кот"), 1)

    def test_degree_missing_node_is_zero(self):
        self.assertEqual(self.graph.degree("ghost"), 0)

    def test_degree_self_loop_counts_twice(self):
        graph = KnowledgeGraph()
        graph.add_edge("a", "r", "a")
        self.assertEqual(graph.degree("a"), 2)

    def test_degree_validates(self):
        with self.assertRaises(ValueError):
            self.graph.degree("")

    def test_neighbors_sorted_unique(self):
        graph = KnowledgeGraph()
        graph.add_edge("a", "r", "z")
        graph.add_edge("a", "r", "b")
        graph.add_edge("a", "s", "z")
        self.assertEqual(graph.neighbors("a"), ["b", "z"])

    def test_neighbors_with_rel_filter(self):
        self.assertEqual(self.graph.neighbors("ёлка", "высота"), ["42"])
        self.assertEqual(self.graph.neighbors("ёлка", "возраст"), ["5"])

    def test_neighbors_rel_filter_no_match_is_empty(self):
        self.assertEqual(self.graph.neighbors("ёлка", "ghost"), [])

    def test_neighbors_missing_node_is_empty(self):
        self.assertEqual(self.graph.neighbors("ghost"), [])

    def test_neighbors_validates_label(self):
        with self.assertRaises(ValueError):
            self.graph.neighbors("")
        with self.assertRaises(ValueError):
            self.graph.neighbors(None)

    def test_neighbors_validates_rel(self):
        with self.assertRaises(ValueError):
            self.graph.neighbors("ёлка", "")

    def test_predecessors_mirror_neighbors(self):
        # both ёлка and барс carry the value "42"
        self.assertEqual(self.graph.predecessors("42"), ["барс", "ёлка"])
        self.assertEqual(self.graph.predecessors("42", "высота"),
                         ["барс", "ёлка"])
        self.assertEqual(self.graph.predecessors("ghost"), [])

    def test_predecessors_with_rel_filter(self):
        graph = KnowledgeGraph()
        graph.add_edge("a", "r", "c")
        graph.add_edge("b", "s", "c")
        self.assertEqual(graph.predecessors("c", "r"), ["a"])
        self.assertEqual(graph.predecessors("c", "s"), ["b"])
        self.assertEqual(graph.predecessors("c"), ["a", "b"])


class TestPath(unittest.TestCase):
    """Directed shortest paths."""

    def setUp(self):
        self.graph = KnowledgeGraph()
        # a chain a -> b -> c -> d plus a shortcut a -> d
        self.graph.add_edge("a", "r1", "b")
        self.graph.add_edge("b", "r2", "c")
        self.graph.add_edge("c", "r3", "d")
        self.graph.add_edge("a", "r4", "d")

    def test_direct_edge_path(self):
        self.assertEqual(self.graph.path("a", "d"), ["a", "d"])

    def test_longer_chain_path(self):
        self.assertEqual(self.graph.path("a", "c"), ["a", "b", "c"])

    def test_shortest_path_wins(self):
        # both a->d and a->b->c->d exist; BFS must return the short one
        path = self.graph.path("a", "d")
        self.assertEqual(path, ["a", "d"])
        self.assertEqual(len(path), 2)

    def test_path_is_directed(self):
        self.assertIsNone(self.graph.path("d", "a"))

    def test_unreachable_target_is_none(self):
        self.graph.add_node("isolated")
        self.assertIsNone(self.graph.path("a", "isolated"))

    def test_missing_source_is_none(self):
        self.assertIsNone(self.graph.path("ghost", "a"))

    def test_missing_target_is_none(self):
        self.assertIsNone(self.graph.path("a", "ghost"))

    def test_same_node_path(self):
        self.assertEqual(self.graph.path("a", "a"), ["a"])

    def test_same_node_missing_is_none(self):
        self.assertIsNone(self.graph.path("ghost", "ghost"))

    def test_path_validates(self):
        with self.assertRaises(ValueError):
            self.graph.path("", "a")
        with self.assertRaises(ValueError):
            self.graph.path("a", "")

    def test_path_deterministic(self):
        first = self.graph.path("a", "d")
        for _ in range(5):
            self.assertEqual(self.graph.path("a", "d"), first)

    def test_path_covers_every_edge_on_it(self):
        path = self.graph.path("a", "c")
        for src, dst in zip(path, path[1:]):
            outgoing = self.graph.neighbors(src)
            self.assertIn(dst, outgoing)


class TestComponents(unittest.TestCase):
    """Weakly connected components."""

    def test_empty_graph_has_no_components(self):
        self.assertEqual(KnowledgeGraph().connected_components(), [])

    def test_single_component(self):
        graph = KnowledgeGraph()
        graph.add_edge("a", "r", "b")
        graph.add_edge("b", "r", "c")
        self.assertEqual(graph.connected_components(), [["a", "b", "c"]])

    def test_components_sorted_and_complete(self):
        graph = KnowledgeGraph()
        graph.add_edge("a", "r", "b")
        graph.add_node("z")
        graph.add_edge("x", "r", "y")
        self.assertEqual(graph.connected_components(),
                         [["a", "b"], ["x", "y"], ["z"]])

    def test_isolated_node_own_component(self):
        graph = KnowledgeGraph()
        graph.add_node("lonely")
        self.assertEqual(graph.connected_components(), [["lonely"]])

    def test_components_ignore_edge_direction(self):
        graph = KnowledgeGraph()
        graph.add_edge("a", "r", "b")
        graph.add_edge("c", "r", "b")
        self.assertEqual(graph.connected_components(), [["a", "b", "c"]])

    def test_self_loop_does_not_merge_components(self):
        graph = KnowledgeGraph()
        graph.add_edge("a", "r", "a")
        graph.add_node("b")
        self.assertEqual(graph.connected_components(), [["a"], ["b"]])

    def test_components_deterministic(self):
        graph = KnowledgeGraph()
        for i in range(6):
            graph.add_edge("n{}".format(i), "r", "m{}".format(i))
        first = graph.connected_components()
        for _ in range(5):
            self.assertEqual(graph.connected_components(), first)


class TestStatsAndSerialization(unittest.TestCase):
    """Aggregate counts and JSON output."""

    def test_stats_counts(self):
        graph = KnowledgeGraph()
        graph.add_edge("a", "r", "b")
        graph.add_edge("b", "r", "a")
        graph.add_edge("a", "r", "a")
        graph.add_node("lonely")
        stats = graph.stats()
        self.assertEqual(stats["nodes"], 3)
        self.assertEqual(stats["edges"], 3)
        self.assertEqual(stats["components"], 2)
        self.assertEqual(stats["isolated"], 1)
        self.assertEqual(stats["self_loops"], 1)

    def test_stats_empty_graph(self):
        self.assertEqual(KnowledgeGraph().stats(),
                         {"nodes": 0, "edges": 0, "components": 0,
                          "isolated": 0, "self_loops": 0})

    def test_to_dict_is_json_serialisable(self):
        graph = KnowledgeGraph()
        graph.add_edge("ёлка", "высота", "42")
        dumped = json.dumps(graph.to_dict(), ensure_ascii=False,
                            sort_keys=True)
        self.assertIn("ёлка", dumped)
        self.assertEqual(json.loads(dumped)["nodes"], ["42", "ёлка"])

    def test_to_dict_edges_are_lists(self):
        graph = KnowledgeGraph()
        graph.add_edge("a", "r", "b")
        payload = graph.to_dict()
        self.assertEqual(payload["edges"], [["a", "r", "b"]])
        self.assertIsInstance(payload["edges"][0], list)

    def test_repr_mentions_sizes(self):
        graph = KnowledgeGraph()
        graph.add_edge("a", "r", "b")
        self.assertEqual(repr(graph), "<KnowledgeGraph nodes=2 edges=1>")


class TestFromFacts(unittest.TestCase):
    """Building a graph from fact rows."""

    def test_from_facts_builds_edges(self):
        rows = [
            {"subject": "ёлка", "key": "высота", "value": "42"},
            {"subject": "ёлка", "key": "возраст", "value": "5"},
            {"subject": "кот", "key": "порода", "value": "мяу"},
        ]
        graph = KnowledgeGraph.from_facts(rows)
        # keys are edge labels, not nodes: only subjects and values are
        self.assertEqual(set(graph.nodes),
                         {"ёлка", "42", "5", "кот", "мяу"})
        self.assertEqual(graph.nodes, sorted(graph.nodes))
        self.assertEqual(graph.edge_count(), 3)
        self.assertTrue(graph.has_edge("ёлка", "высота", "42"))

    def test_from_facts_deduplicates(self):
        rows = [{"subject": "a", "key": "r", "value": "b"}] * 3
        graph = KnowledgeGraph.from_facts(rows)
        self.assertEqual(graph.edge_count(), 1)
        self.assertEqual(graph.node_count(), 2)

    def test_from_facts_ignores_extra_fields(self):
        rows = [{"subject": "a", "key": "r", "value": "b",
                 "id": 7, "source": "src", "version": 1}]
        graph = KnowledgeGraph.from_facts(rows)
        self.assertEqual(graph.edges, [("a", "r", "b")])

    def test_from_facts_empty(self):
        graph = KnowledgeGraph.from_facts([])
        self.assertEqual(graph.nodes, [])
        self.assertEqual(graph.stats()["nodes"], 0)

    def test_from_facts_rejects_missing_field(self):
        with self.assertRaises(ValueError):
            KnowledgeGraph.from_facts([{"subject": "a", "key": "r"}])

    def test_from_facts_rejects_blank_value(self):
        with self.assertRaises(ValueError):
            KnowledgeGraph.from_facts([{"subject": "a", "key": "r",
                                       "value": " "}])

    def test_from_facts_rejects_non_mapping_row(self):
        with self.assertRaises(ValueError):
            KnowledgeGraph.from_facts([("a", "r", "b")])

    def test_from_facts_rejects_non_iterable(self):
        with self.assertRaises(ValueError):
            KnowledgeGraph.from_facts(42)

    def test_from_facts_real_facts_rows(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        mem = Memory(os.path.join(tmp.name, "mem.sqlite"), "t")
        self.addCleanup(mem.close)
        version = mem.put("src", "first line\nsecond line")
        facts = Facts(mem)
        fid1 = facts.record("ёлка", "высота", "42", "src", version, 1)
        facts.record("ёлка", "высота", "43", "src", version, 1)
        rows = facts.list_facts("ёлка", "высота")
        self.assertEqual(len(rows), 2)
        graph = KnowledgeGraph.from_facts(rows)
        self.assertEqual(graph.edges, [("ёлка", "высота", "42"),
                                       ("ёлка", "высота", "43")])
        facts.retract(fid1)
        rows = facts.list_facts("ёлка", "высота")
        graph = KnowledgeGraph.from_facts(rows)
        self.assertEqual(graph.edges, [("ёлка", "высота", "43")])


class TestDeterminismAndIsolation(unittest.TestCase):
    """Repeated builds are identical; graphs never interfere."""

    def _rows(self):
        return [{"subject": s, "key": k, "value": v} for s, k, v in
                (("ёлка", "высота", "42"), ("ёлка", "высота", "43"),
                 ("кот", "вес", "4"), ("кот", "вес", "5"))]

    def test_repeated_builds_identical(self):
        rows = self._rows()
        first = KnowledgeGraph.from_facts(rows).to_dict()
        for _ in range(5):
            self.assertEqual(KnowledgeGraph.from_facts(rows).to_dict(), first)

    def test_graphs_are_independent(self):
        a = KnowledgeGraph()
        b = KnowledgeGraph()
        a.add_edge("a", "r", "b")
        self.assertEqual(b.nodes, [])
        self.assertEqual(b.stats()["nodes"], 0)

    def test_removing_a_node_from_one_graph_leaves_the_other(self):
        a = KnowledgeGraph.from_facts(self._rows())
        b = KnowledgeGraph.from_facts(self._rows())
        a.remove_node("ёлка")
        self.assertIn("ёлка", b.nodes)