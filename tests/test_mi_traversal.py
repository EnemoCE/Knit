# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 9: tests for ``knit.mi_traversal``.

Every database test uses a temporary SQLite file and closes all connections.
The walk is read-only: these tests never mutate existing modules.
"""
import json
import os
import tempfile
import unittest

from knit.memory import Memory
from knit.mi_traversal import walk
from knit.mi_provenance import build
from knit.research import Book

# bodies for ``Book.confirm``-based tests: the cited line must contain the
# subject and the value, so the sources carry them explicitly
BODY_A = "ёлка 42\nстарое значение\n"
BODY_B = "стол 7\n"

#: The node sections of a provenance graph.
_SECTIONS = ("entities", "claims", "sources", "versions", "evidence")


class TraversalTestBase(unittest.TestCase):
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

    @staticmethod
    def ids_of(graph, section):
        """The IDs of every node of one section."""
        return {node["id"] for node in graph[section]}

    @staticmethod
    def node_by_id(graph, node_id):
        """The walk entry of ``node_id`` from a walk result."""
        found = [node for node in graph["nodes"] if node["id"] == node_id]
        assert len(found) == 1, node_id
        return found[0]


class TestValidation(unittest.TestCase):
    """``walk`` rejects malformed arguments instead of guessing."""

    def test_non_dict_graph_raises_type_error(self):
        for bad in (None, "t", 42, object(), []):
            with self.assertRaises(TypeError):
                walk(bad, "claim:x")

    def test_empty_start_raises_value_error(self):
        with self.assertRaises(ValueError):
            walk({}, "")
        with self.assertRaises(ValueError):
            walk({}, None)

    def test_negative_depth_raises_value_error(self):
        with self.assertRaises(ValueError):
            walk({}, "claim:x", depth=-1)
        with self.assertRaises(ValueError):
            walk({}, "claim:x", depth=True)

    def test_bad_limit_raises_value_error(self):
        with self.assertRaises(ValueError):
            walk({}, "claim:x", limit=0)
        with self.assertRaises(ValueError):
            walk({}, "claim:x", limit=-5)

    def test_unknown_edge_types_raise_value_error(self):
        with self.assertRaises(ValueError):
            walk({}, "claim:x", types=("no_such_type",))
        with self.assertRaises(ValueError):
            walk({}, "claim:x", types=())
        # a bare string is not an iterable of types
        with self.assertRaises(ValueError):
            walk({}, "claim:x", types="supported_by")


class TestEmptyAndMissing(TraversalTestBase):
    """An empty graph or a missing start is reported, not raised."""

    def setUp(self):
        super().setUp()
        self.version = self.put("a")
        self.fid = self.confirm("a", self.version, 1,
                                "ёлка", "размер", "42")
        self.graph = build(self.book)
        self.claim_id = self.ids_of(self.graph, "claims").pop()

    def test_empty_graph_has_no_start(self):
        result = walk({"entities": [], "claims": [], "sources": [],
                       "versions": [], "evidence": [], "edges": []},
                      "claim:0000000000000000")
        self.assertFalse(result["found"])
        self.assertEqual(result["nodes"], [])
        self.assertEqual(result["edges"], [])
        self.assertEqual(result["counts"]["nodes"], 0)

    def test_graph_without_sections_does_not_crash(self):
        result = walk({}, "claim:0000000000000000")
        self.assertFalse(result["found"])
        self.assertEqual(result["nodes"], [])

    def test_missing_start_is_reported(self):
        result = walk(self.graph, "claim:deadbeefdeadbeef")
        self.assertFalse(result["found"])
        self.assertEqual(result["start"], "claim:deadbeefdeadbeef")
        self.assertEqual(result["nodes"], [])
        self.assertEqual(result["edges"], [])
        self.assertFalse(result["truncated"])

    def test_depth_zero_reports_only_the_start(self):
        result = walk(self.graph, self.claim_id, depth=0)
        self.assertTrue(result["found"])
        self.assertEqual(result["counts"]["nodes"], 1)
        node = result["nodes"][0]
        self.assertEqual(node["id"], self.claim_id)
        self.assertEqual(node["depth"], 0)
        self.assertIsNone(node["via"])
        self.assertEqual(node["path"], [])
        self.assertEqual(result["edges"], [])

    def test_dangling_edges_are_ignored(self):
        graph = {
            "claims": [{"id": "claim:a"}],
            "edges": [
                {"type": "supported_by", "from": "claim:a",
                 "to": "evidence:missing"},
                {"type": "supported_by", "from": "claim:a", "to": None},
                "not-an-edge",
            ],
        }
        result = walk(graph, "claim:a", depth=5)
        self.assertEqual(result["counts"]["nodes"], 1)
        self.assertEqual(result["edges"], [])


class TestBFSOverProvenance(TraversalTestBase):
    """The walk covers the full provenance chain at the right depths."""

    def setUp(self):
        super().setUp()
        self.version = self.put("a")
        self.fid = self.confirm("a", self.version, 1,
                                "ёлка", "размер", "42")
        self.graph = build(self.book)
        self.entity_id = self.ids_of(self.graph, "entities").pop()
        self.claim_id = self.ids_of(self.graph, "claims").pop()
        self.source_id = self.ids_of(self.graph, "sources").pop()
        self.version_id = self.ids_of(self.graph, "versions").pop()
        self.evidence_id = self.ids_of(self.graph, "evidence").pop()

    def test_every_node_of_the_graph_is_reachable_from_a_claim(self):
        result = walk(self.graph, self.claim_id, depth=10, limit=50)
        self.assertTrue(result["found"])
        self.assertEqual(result["counts"]["nodes"], 5)
        self.assertFalse(result["truncated"])
        # the four provenance edges all appear as parent edges
        self.assertEqual(result["counts"]["edges"], 4)
        by_depth = result["counts"]["by_depth"]
        self.assertEqual(by_depth, {0: 1, 1: 2, 2: 1, 3: 1})

    def test_depth_bounds_the_chain(self):
        # from a claim: evidence and entity sit at depth 1, the version at
        # depth 2 and the source only at depth 3
        shallow = walk(self.graph, self.claim_id, depth=2)
        self.assertEqual(self.node_by_id(shallow, self.claim_id)["depth"], 0)
        self.assertEqual(self.node_by_id(shallow, self.evidence_id)["depth"], 1)
        self.assertEqual(self.node_by_id(shallow, self.entity_id)["depth"], 1)
        self.assertEqual(self.node_by_id(shallow, self.version_id)["depth"], 2)
        self.assertNotIn(self.source_id,
                         [n["id"] for n in shallow["nodes"]])
        deep = walk(self.graph, self.claim_id, depth=3)
        self.assertEqual(self.node_by_id(deep, self.source_id)["depth"], 3)

    def test_edges_are_followed_in_both_directions(self):
        # from a source the walk climbs the chain: version, evidence, claim,
        # and the entity only at depth 4
        result = walk(self.graph, self.source_id, depth=3)
        self.assertEqual(self.node_by_id(result, self.version_id)["depth"], 1)
        self.assertEqual(self.node_by_id(result, self.evidence_id)["depth"], 2)
        self.assertEqual(self.node_by_id(result, self.claim_id)["depth"], 3)
        self.assertNotIn(self.entity_id, [n["id"] for n in result["nodes"]])
        full = walk(self.graph, self.source_id, depth=4)
        self.assertEqual(self.node_by_id(full, self.entity_id)["depth"], 4)

    def test_shortest_path_wins(self):
        # a hand-built diamond: c is reachable directly (depth 1) and through
        # b (depth 2); BFS must report the short one
        graph = {
            "claims": [{"id": "claim:a"}, {"id": "claim:b"},
                       {"id": "claim:c"}],
            "edges": [
                {"type": "claim_of", "from": "claim:a", "to": "claim:b"},
                {"type": "claim_of", "from": "claim:b", "to": "claim:c"},
                {"type": "claim_of", "from": "claim:a", "to": "claim:c"},
            ],
        }
        result = walk(graph, "claim:a", depth=10)
        self.assertEqual(self.node_by_id(result, "claim:c")["depth"], 1)
        via = self.node_by_id(result, "claim:c")["via"]
        self.assertEqual(via, {"type": "claim_of", "from": "claim:a",
                               "to": "claim:c"})

    def test_explanations_chain_from_the_start(self):
        result = walk(self.graph, self.claim_id, depth=3)
        # the start carries no explanation of its own
        start_node = self.node_by_id(result, self.claim_id)
        self.assertIsNone(start_node["via"])
        self.assertEqual(start_node["path"], [])
        # every walked node explains itself by depth, via and full path
        for node in result["nodes"]:
            self.assertGreaterEqual(node["depth"], 0)
            path = node["path"]
            self.assertEqual(len(path), node["depth"])
            if not path:
                continue  # the start has no explanation of its own
            # consecutive path edges share an endpoint, starting at ``start``
            self.assertIn(self.claim_id,
                          (path[0]["from"], path[0]["to"]))
            for previous, following in zip(path, path[1:]):
                shared = ({previous["from"], previous["to"]}
                          & {following["from"], following["to"]})
                self.assertTrue(shared)
        # the path to the source is the provenance chain itself
        source_node = self.node_by_id(result, self.source_id)
        self.assertEqual([edge["type"] for edge in source_node["path"]],
                         ["supported_by", "located_in", "revision_of"])

    def test_node_entries_keep_their_original_fields(self):
        result = walk(self.graph, self.claim_id, depth=3)
        claim_node = self.node_by_id(result, self.claim_id)
        # the copied node still carries the graph's own fields
        self.assertEqual(claim_node["subject"], "ёлка")
        self.assertEqual(claim_node["key"], "размер")
        self.assertEqual(claim_node["value"], "42")


class TestLimits(TraversalTestBase):
    """Both budgets are enforced: the edge distance and the node count."""

    def setUp(self):
        super().setUp()
        self.version = self.put("a")
        self.confirm("a", self.version, 1, "ёлка", "размер", "42")
        self.graph = build(self.book)
        self.claim_id = next(iter(self.ids_of(self.graph, "claims")))

    def test_limit_caps_the_node_count_and_truncates(self):
        result = walk(self.graph, self.claim_id, depth=10, limit=2)
        self.assertEqual(result["counts"]["nodes"], 2)
        self.assertTrue(result["truncated"])
        ids = {node["id"] for node in result["nodes"]}
        self.assertIn(self.claim_id, ids)

    def test_limit_one_keeps_only_the_start(self):
        result = walk(self.graph, self.claim_id, depth=10, limit=1)
        self.assertEqual(result["counts"]["nodes"], 1)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["nodes"][0]["id"], self.claim_id)

    def test_generous_limit_does_not_truncate(self):
        result = walk(self.graph, self.claim_id, depth=10, limit=50)
        self.assertFalse(result["truncated"])
        self.assertEqual(result["counts"]["nodes"], 5)

    def test_limit_is_independent_of_depth(self):
        # a small depth keeps the walk short even with a large limit
        result = walk(self.graph, self.claim_id, depth=1, limit=50)
        self.assertEqual(result["counts"]["nodes"], 3)
        self.assertFalse(result["truncated"])


class TestTypedFiltering(TraversalTestBase):
    """``types`` restricts the walk to a subset of the edge types."""

    def setUp(self):
        super().setUp()
        self.version = self.put("a")
        self.confirm("a", self.version, 1, "ёлка", "размер", "42")
        self.graph = build(self.book)
        self.entity_id = next(iter(self.ids_of(self.graph, "entities")))
        self.claim_id = next(iter(self.ids_of(self.graph, "claims")))
        self.source_id = next(iter(self.ids_of(self.graph, "sources")))
        self.version_id = next(iter(self.ids_of(self.graph, "versions")))
        self.evidence_id = next(iter(self.ids_of(self.graph, "evidence")))

    def test_single_type_filter(self):
        result = walk(self.graph, self.claim_id, depth=10,
                      types=("supported_by",))
        ids = {node["id"] for node in result["nodes"]}
        self.assertEqual(ids, {self.claim_id, self.evidence_id})
        self.assertEqual(result["counts"]["by_type"], {"supported_by": 1})

    def test_two_type_filter(self):
        result = walk(self.graph, self.claim_id, depth=10,
                      types=("claim_of", "supported_by"))
        ids = {node["id"] for node in result["nodes"]}
        self.assertEqual(ids, {self.claim_id, self.entity_id,
                               self.evidence_id})

    def test_filter_can_cut_the_graph_in_two(self):
        # without ``located_in``/``revision_of`` the sources are unreachable
        result = walk(self.graph, self.evidence_id, depth=10,
                      types=("supported_by",))
        ids = {node["id"] for node in result["nodes"]}
        self.assertEqual(ids, {self.evidence_id, self.claim_id})
        self.assertNotIn(self.source_id, ids)
        self.assertNotIn(self.version_id, ids)

    def test_all_types_equals_no_filter(self):
        unfiltered = walk(self.graph, self.claim_id, depth=10)
        filtered = walk(self.graph, self.claim_id, depth=10,
                        types=("claim_of", "supported_by", "located_in",
                               "revision_of"))
        self.assertEqual(json.dumps(unfiltered, sort_keys=True),
                         json.dumps(filtered, sort_keys=True))


class TestCycles(unittest.TestCase):
    """A cyclic or self-referential hand-built graph still terminates."""

    @staticmethod
    def hand_graph(node_ids, edges):
        return {
            "claims": [{"id": node_id} for node_id in node_ids],
            "edges": [{"type": edge_type, "from": src, "to": dst}
                      for edge_type, src, dst in edges],
        }

    def test_cycle_reports_each_node_once(self):
        graph = self.hand_graph(
            ("claim:a", "claim:b", "claim:c"),
            [("claim_of", "claim:a", "claim:b"),
             ("claim_of", "claim:b", "claim:c"),
             ("claim_of", "claim:c", "claim:a"),
             ("claim_of", "claim:a", "claim:a")],
        )
        result = walk(graph, "claim:a", depth=100, limit=50)
        self.assertEqual(result["counts"]["nodes"], 3)
        ids = [node["id"] for node in result["nodes"]]
        self.assertEqual(sorted(ids), sorted(set(ids)))

    def test_self_loop_on_the_start(self):
        graph = self.hand_graph(
            ("claim:a",), [("claim_of", "claim:a", "claim:a")])
        result = walk(graph, "claim:a", depth=100)
        self.assertEqual(result["counts"]["nodes"], 1)
        self.assertIsNone(result["nodes"][0]["via"])


class TestDisconnected(TraversalTestBase):
    """Components that share no edge stay separate."""

    def setUp(self):
        super().setUp()
        v1 = self.put("a", BODY_A)
        v2 = self.mem.put("b", BODY_B)
        self.confirm("a", v1, 1, "ёлка", "размер", "42")
        self.confirm("b", v2, 1, "стол", "цвет", "7")
        self.graph = build(self.book)

    def test_walk_never_crosses_to_another_component(self):
        entity_a = next(node["id"] for node in self.graph["entities"]
                        if node["subject"] == "ёлка")
        entity_b = next(node["id"] for node in self.graph["entities"]
                        if node["subject"] == "стол")
        result_a = walk(self.graph, entity_a, depth=10)
        result_b = walk(self.graph, entity_b, depth=10)
        # each component is a closed world of five nodes ...
        self.assertEqual(result_a["counts"]["nodes"], 5)
        self.assertEqual(result_b["counts"]["nodes"], 5)
        # ... and the two components share no node at all
        ids_a = {node["id"] for node in result_a["nodes"]}
        ids_b = {node["id"] for node in result_b["nodes"]}
        self.assertIn(entity_a, ids_a)
        self.assertNotIn(entity_b, ids_a)
        self.assertEqual(ids_a & ids_b, set())

    def test_every_component_is_walkable(self):
        visited = set()
        for entity in self.graph["entities"]:
            result = walk(self.graph, entity["id"], depth=10)
            walked = {node["id"] for node in result["nodes"]}
            self.assertFalse(visited & walked)
            visited |= walked
        self.assertEqual(visited, {node["id"] for section in _SECTIONS
                                   for node in self.graph[section]})


class TestDeterminism(TraversalTestBase):
    """Identical graphs always yield byte-identical walk results."""

    def setUp(self):
        super().setUp()
        self.version = self.put("a")
        self.confirm("a", self.version, 1, "ёлка", "размер", "42")
        self.version2 = self.mem.put("b", BODY_B)
        self.confirm("b", self.version2, 1, "стол", "цвет", "7")
        self.graph = build(self.book)

    def test_repeated_walks_are_identical(self):
        start = self.graph["entities"][0]["id"]
        first = json.dumps(walk(self.graph, start, depth=3),
                          ensure_ascii=False, sort_keys=True)
        second = json.dumps(walk(self.graph, start, depth=3),
                           ensure_ascii=False, sort_keys=True)
        self.assertEqual(first, second)

    def test_nodes_and_edges_are_sorted(self):
        result = walk(self.graph, self.graph["entities"][0]["id"], depth=3)
        node_keys = [(node["depth"], node["id"]) for node in result["nodes"]]
        self.assertEqual(node_keys, sorted(node_keys))
        edge_keys = [(edge["type"], edge["from"], edge["to"])
                     for edge in result["edges"]]
        self.assertEqual(edge_keys, sorted(edge_keys))

    def test_same_content_in_another_database_walks_identically(self):
        with tempfile.TemporaryDirectory() as other:
            mem2 = Memory(os.path.join(other, "mem2.sqlite"), "t")
            self.addCleanup(mem2.close)
            book2 = Book(mem2)
            v = mem2.put("a", BODY_A)
            book2.confirm("a", v, 1, "ёлка", "размер", "42",
                         "2024-01-01", 1.0)
            v2 = mem2.put("b", BODY_B)
            book2.confirm("b", v2, 1, "стол", "цвет", "7",
                         "2024-01-01", 1.0)
            graph2 = build(book2)
            start2 = graph2["entities"][0]["id"]
            self.assertEqual(start2, self.graph["entities"][0]["id"])
            self.assertEqual(
                json.dumps(walk(graph2, start2, depth=3), sort_keys=True),
                json.dumps(walk(self.graph,
                                self.graph["entities"][0]["id"], depth=3),
                           sort_keys=True))


class TestUpdates(TraversalTestBase):
    """A walk is a snapshot: it reflects the database as it evolves."""

    def test_walk_reflects_resolved_conflict(self):
        v1 = self.mem.put("a", BODY_A)
        v2 = self.mem.put("b", "ёлка 43\n")
        self.confirm("a", v1, 1, "ёлка", "размер", "42")
        self.confirm("b", v2, 1, "ёлка", "размер", "43")

        start = build(self.book)["entities"][0]["id"]
        conflict = walk(build(self.book), start, depth=10)
        entity = self.node_by_id(conflict, start)
        self.assertEqual(entity["status"], "conflict")
        self.assertIsNone(entity["current"])
        self.assertEqual({n["value"] for n in conflict["nodes"]
                          if "value" in n}, {"42", "43"})
        frozen = json.dumps(conflict, ensure_ascii=False, sort_keys=True)

        rows = self.book.groups()[("ёлка", "размер")]
        winner = next(r for r in rows if r["value"] == "43")
        self.book.resolve(rows, choose=winner["id"], reason="сверено с b")

        graph = build(self.book)
        resolved = walk(graph, start, depth=10)
        entity = self.node_by_id(resolved, start)
        self.assertEqual(entity["status"], "resolved")
        self.assertEqual(entity["reason"], "сверено с b")
        winner_claim = next(n["id"] for n in graph["claims"]
                            if n["value"] == "43")
        self.assertEqual(entity["current"], winner_claim)
        # the decision does not hide the losing claim: both stay reachable
        self.assertEqual({n["value"] for n in resolved["nodes"]
                          if "value" in n}, {"42", "43"})
        # an earlier snapshot is never rewritten by later database updates
        self.assertEqual(frozen,
                         json.dumps(conflict, ensure_ascii=False,
                                    sort_keys=True))

    def test_walk_reflects_new_facts(self):
        v1 = self.mem.put("a", BODY_A)
        self.confirm("a", v1, 1, "ёлка", "размер", "42")
        start = build(self.book)["entities"][0]["id"]
        first = walk(build(self.book), start, depth=10)
        self.assertEqual(first["counts"]["nodes"], 5)
        self.assertEqual(first["counts"]["edges"], 4)

        v2 = self.mem.put("b", "ёлка 43\n")
        self.confirm("b", v2, 1, "ёлка", "размер", "43")
        second = walk(build(self.book), start, depth=10)
        # the same start node now reaches one more claim chain
        self.assertEqual(second["counts"]["nodes"], 9)
        self.assertEqual(second["counts"]["edges"], 8)
        self.assertEqual({n["value"] for n in second["nodes"]
                          if "value" in n}, {"42", "43"})


class TestIsolation(TraversalTestBase):
    """Two notebooks sharing one file never see each other's walk."""

    def test_notebooks_do_not_leak(self):
        other = Memory(self.path, "other")
        self.addCleanup(other.close)
        other_book = Book(other)

        v1 = self.mem.put("shared", BODY_A)
        v2 = other.put("shared", "ёлка 43\n")
        v3 = other.put("shared2", "стол 7\n")
        self.confirm("shared", v1, 1, "ёлка", "размер", "42")
        other_book.confirm("shared", v2, 1, "ёлка", "размер", "43",
                           "2024-01-01", 1.0)
        other_book.confirm("shared2", v3, 1, "стол", "цвет", "7",
                           "2024-01-01", 1.0)

        graph_a = build(self.book)
        graph_b = build(other_book)
        start_a = next(node["id"] for node in graph_a["entities"])

        result_a = walk(graph_a, start_a, depth=10)
        # book ``t`` has one fact, book ``other`` carries the conflict
        self.assertEqual(result_a["counts"]["nodes"], 5)
        self.assertEqual({c["value"] for c in graph_b["claims"]},
                         {"43", "7"})
        # each walk only ever sees its own notebook's values
        values_a = {node["value"] for node in result_a["nodes"]
                    if "value" in node}
        self.assertEqual(values_a, {"42"})
        # book ``other`` holds two disconnected components, so every entity
        # is walked separately and the union of the walks is taken
        values_b = set()
        for entity in graph_b["entities"]:
            result_b = walk(graph_b, entity["id"], depth=10)
            values_b |= {node["value"] for node in result_b["nodes"]
                        if "value" in node}
            self.assertTrue({node["id"] for node in result_b["nodes"]}
                            <= {node["id"] for section in _SECTIONS
                                for node in graph_b[section]})
        self.assertEqual(values_b, {"43", "7"})

    def test_walk_does_not_mutate_the_graph(self):
        version = self.mem.put("a", BODY_A)
        self.confirm("a", version, 1, "ёлка", "размер", "42")
        graph = build(self.book)
        before = json.dumps(graph, ensure_ascii=False, sort_keys=True)
        start = graph["entities"][0]["id"]
        walk(graph, start, depth=10)
        walk(graph, start, depth=0, limit=1)
        after = json.dumps(graph, ensure_ascii=False, sort_keys=True)
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()