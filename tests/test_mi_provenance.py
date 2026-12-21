# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 8: tests for ``knit.mi_provenance``.

Every database test uses a temporary SQLite file and closes all connections.
The builder is read-only: these tests never mutate existing modules.
"""
import json
import os
import tempfile
import unittest

from knit.memory import Memory
from knit.mi_provenance import (EDGE_TYPES, HISTORY_REASONS, NODE_KINDS,
                                build)
from knit.research import Book

# bodies for ``Book.confirm``-based tests: the cited line must contain the
# subject and the value, so the sources carry them explicitly
BODY_A = "ёлка 42\nстарое значение\n"
BODY_B = "ёлка 43\n"


class ProvenanceTestBase(unittest.TestCase):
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
    """An empty notebook yields an empty but valid graph."""

    def test_empty_book(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(os.path.join(tmp, "mem.sqlite"), "t")
            self.addCleanup(mem.close)
            graph = build(Book(mem))
        self.assertEqual(graph["book"], "t")
        for section in ("entities", "claims", "sources", "versions",
                        "evidence", "edges", "conflicts", "history"):
            self.assertEqual(graph[section], [], section)
        # the graph is JSON-compatible even when empty
        self.assertEqual(json.loads(json.dumps(graph)), graph)


class TestSingleFact(ProvenanceTestBase):
    """One confirmed fact produces the full node/edge chain."""

    def setUp(self):
        super().setUp()
        self.version = self.put("a")
        self.fid = self.confirm("a", self.version, 1,
                                "ёлка", "размер", "42")

    def test_node_sections(self):
        graph = build(self.book)
        self.assertEqual(graph["book"], "t")
        self.assertEqual(len(graph["entities"]), 1)
        self.assertEqual(len(graph["claims"]), 1)
        self.assertEqual(len(graph["sources"]), 1)
        self.assertEqual(len(graph["versions"]), 1)
        self.assertEqual(len(graph["evidence"]), 1)
        self.assertEqual(graph["conflicts"], [])
        self.assertEqual(graph["history"], [])

        entity = graph["entities"][0]
        self.assertEqual(entity["subject"], "ёлка")
        self.assertEqual(entity["key"], "размер")
        self.assertEqual(entity["status"], "supported")
        self.assertEqual(entity["reason"], "")
        self.assertEqual(len(entity["claims"]), 1)
        # the winner of a supported entity is its only claim
        self.assertEqual(entity["current"], entity["claims"][0])

        claim = graph["claims"][0]
        self.assertTrue(claim["id"].startswith("claim:"))
        self.assertEqual(claim["value"], "42")

        source = graph["sources"][0]
        self.assertTrue(source["id"].startswith("source:"))
        self.assertEqual(source["name"], "a")

        version = graph["versions"][0]
        self.assertTrue(version["id"].startswith("version:"))
        self.assertEqual((version["name"], version["version"]), ("a", 1))

        evidence = graph["evidence"][0]
        self.assertTrue(evidence["id"].startswith("evidence:"))
        self.assertEqual((evidence["source"], evidence["version"],
                          evidence["line"]), ("a", 1, 1))

    def test_exact_evidence_quote(self):
        graph = build(self.book)
        self.assertEqual(graph["evidence"][0]["quote"], "ёлка 42")

    def test_edges_form_the_full_chain(self):
        graph = build(self.book)
        edges = graph["edges"]
        self.assertEqual(len(edges), 4)
        by_type = {edge["type"] for edge in edges}
        self.assertEqual(by_type, set(EDGE_TYPES))
        # every edge endpoint resolves to a node that is in the graph
        node_ids = {node["id"] for section in ("entities", "claims",
                                               "sources", "versions",
                                               "evidence")
                    for node in graph[section]}
        for edge in edges:
            self.assertIn(edge["from"], node_ids)
            self.assertIn(edge["to"], node_ids)
        # the chain claim -> evidence -> version -> source is intact
        self.assertEqual(
            sorted((edge["type"], edge["from"], edge["to"]) for edge in edges),
            sorted([
                ("claim_of", graph["claims"][0]["id"],
                 graph["entities"][0]["id"]),
                ("supported_by", graph["claims"][0]["id"],
                 graph["evidence"][0]["id"]),
                ("located_in", graph["evidence"][0]["id"],
                 graph["versions"][0]["id"]),
                ("revision_of", graph["versions"][0]["id"],
                 graph["sources"][0]["id"]),
            ]))


class TestStableIds(ProvenanceTestBase):
    """IDs are content-derived, deterministic and JSON-stable."""

    def test_rebuild_is_byte_identical(self):
        version = self.mem.put("a", BODY_A)
        self.book.confirm("a", version, 1, "ёлка", "размер", "42",
                          "2024-01-01", 1.0)
        first = json.dumps(build(self.book), ensure_ascii=False, sort_keys=True)
        second = json.dumps(build(self.book), ensure_ascii=False, sort_keys=True)
        self.assertEqual(first, second)

    def test_same_content_in_another_database_gets_same_ids(self):
        version = self.mem.put("a", BODY_A)
        self.book.confirm("a", version, 1, "ёлка", "размер", "42",
                          "2024-01-01", 1.0)
        with tempfile.TemporaryDirectory() as other:
            mem2 = Memory(os.path.join(other, "mem2.sqlite"), "t")
            self.addCleanup(mem2.close)
            book2 = Book(mem2)
            version2 = mem2.put("a", BODY_A)
            book2.confirm("a", version2, 1, "ёлка", "размер", "42",
                         "2024-01-01", 1.0)
            ids1 = {node["id"] for node in build(self.book)["entities"]}
            ids2 = {node["id"] for node in build(book2)["entities"]}
            self.assertTrue(ids1)
            self.assertEqual(ids1, ids2)
            # and the IDs carry the node kind as their prefix
            for node_id in ids1:
                self.assertIn(node_id.split(":", 1)[0], NODE_KINDS)


class TestConflicts(ProvenanceTestBase):
    """Conflicts are reported verbatim and only an explicit choice resolves."""

    def setUp(self):
        super().setUp()
        self.v1 = self.mem.put("a", BODY_A)
        self.v2 = self.mem.put("b", BODY_B)
        self.fid_a = self.confirm("a", self.v1, 1,
                                  "ёлка", "размер", "42")
        self.fid_b = self.confirm("b", self.v2, 1,
                                  "ёлка", "размер", "43")

    def test_conflict_state(self):
        graph = build(self.book)
        self.assertEqual(len(graph["entities"]), 1)
        entity = graph["entities"][0]
        self.assertEqual(entity["status"], "conflict")
        self.assertIsNone(entity["current"])
        self.assertEqual(entity["reason"], "")
        self.assertEqual(sorted(entity["claims"]),
                         sorted([claim["id"] for claim in graph["claims"]]))
        self.assertEqual(len(graph["conflicts"]), 1)
        conflict = graph["conflicts"][0]
        self.assertEqual(conflict["entity"], entity["id"])
        self.assertEqual(conflict["values"], ["42", "43"])
        # both claims keep their own evidence: nothing is overwritten
        self.assertEqual(len(graph["claims"]), 2)
        self.assertEqual(len(graph["evidence"]), 2)

    def test_explicit_choice_resolves_the_conflict(self):
        self.book.choose(self.fid_b, "версия 43 новее")
        graph = build(self.book)
        entity = graph["entities"][0]
        self.assertEqual(entity["status"], "resolved")
        self.assertEqual(entity["reason"], "версия 43 новее")
        winner = next(claim["id"] for claim in graph["claims"]
                      if claim["value"] == "43")
        self.assertEqual(entity["current"], winner)
        self.assertEqual(graph["conflicts"], [])
        # the losing claim keeps its evidence row and edge
        self.assertEqual(len(graph["claims"]), 2)
        self.assertEqual(len(graph["evidence"]), 2)


class TestHistory(ProvenanceTestBase):
    """Rows that left the current evidence appear only in ``history``."""

    def test_superseded_version_moves_to_history(self):
        v1 = self.mem.put("a", BODY_A)
        old_fid = self.confirm("a", v1, 1,
                               "ёлка", "размер", "42")
        v2 = self.mem.put("a", "ёлка 43\nновый текст\n")
        new_fid = self.confirm("a", v2, 1,
                               "ёлка", "размер", "43")
        graph = build(self.book)
        # only the current version builds the nodes
        self.assertEqual(len(graph["entities"]), 1)
        self.assertEqual(len(graph["evidence"]), 1)
        self.assertEqual(graph["evidence"][0]["version"], v2)
        # the superseded row is listed for the timeline only
        self.assertEqual(len(graph["history"]), 1)
        row = graph["history"][0]
        self.assertEqual(row["id"], old_fid)
        self.assertEqual(row["value"], "42")
        self.assertEqual(row["reasons"], ["superseded"])
        self.assertNotIn(new_fid, [row["id"] for row in graph["history"]])

    def test_retracted_fact_moves_to_history(self):
        version = self.mem.put("a", BODY_A)
        fid = self.confirm("a", version, 1,
                           "ёлка", "размер", "42")
        self.assertTrue(self.book.facts.retract(fid))
        graph = build(self.book)
        self.assertEqual(graph["entities"], [])
        self.assertEqual(graph["claims"], [])
        self.assertEqual(graph["evidence"], [])
        self.assertEqual(len(graph["history"]), 1)
        row = graph["history"][0]
        self.assertEqual(row["id"], fid)
        self.assertEqual(row["reasons"], ["retracted"])
        self.assertIsNotNone(row["retracted_utc"])

    def test_unverified_fact_never_enters_the_nodes(self):
        version = self.mem.put("a", BODY_A)
        fid = self.book.facts.record("ёлка", "размер", "42",
                                     "a", version, 1)
        graph = build(self.book)
        self.assertEqual(graph["entities"], [])
        self.assertEqual(len(graph["history"]), 1)
        self.assertEqual(graph["history"][0]["id"], fid)
        self.assertEqual(graph["history"][0]["reasons"], ["unverified"])

    def test_history_reasons_are_declared(self):
        self.assertEqual(
            set(HISTORY_REASONS), {"retracted", "superseded", "unverified"})


class TestIsolation(ProvenanceTestBase):
    """Two notebooks sharing one file never see each other's graph."""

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

        graph_a = build(self.book)
        graph_b = build(other_book)
        self.assertEqual(graph_a["book"], "t")
        self.assertEqual(graph_b["book"], "other")
        # each graph holds only its own notebook's values
        self.assertEqual([c["value"] for c in graph_a["claims"]], ["42"])
        self.assertEqual(sorted(c["value"] for c in graph_b["claims"]),
                         ["43", "44"])
        # book ``t`` is supported; book ``other`` carries the conflict
        self.assertEqual(graph_a["entities"][0]["status"], "supported")
        self.assertEqual(graph_a["conflicts"], [])
        self.assertEqual(graph_b["entities"][0]["status"], "conflict")
        self.assertEqual(len(graph_b["conflicts"]), 1)
        # resolving the conflict in one book does not touch the other
        other_book.choose(other_fid, "версия новее")
        self.assertEqual(build(self.book)["conflicts"], [])
        resolved = build(other_book)
        self.assertEqual(resolved["entities"][0]["status"], "resolved")
        self.assertEqual(resolved["conflicts"], [])

    def test_build_is_read_only(self):
        version = self.mem.put("a", BODY_A)
        self.confirm("a", version, 1, "ёлка", "размер", "42")
        snapshot = [
            list(self.mem.db.execute(sql))
            for sql in (
                "SELECT id,book,subject,key,value,source,version,line,"
                "recorded_utc,retracted_utc FROM facts ORDER BY id",
                "SELECT fid,day,confidence FROM verified ORDER BY fid",
                "SELECT book,members,winner,reason FROM decisions",
                "SELECT book,name,version,body FROM sources ORDER BY name",
            )
        ]
        build(self.book)
        build(self.book)
        after = [
            list(self.mem.db.execute(sql))
            for sql in (
                "SELECT id,book,subject,key,value,source,version,line,"
                "recorded_utc,retracted_utc FROM facts ORDER BY id",
                "SELECT fid,day,confidence FROM verified ORDER BY fid",
                "SELECT book,members,winner,reason FROM decisions",
                "SELECT book,name,version,body FROM sources ORDER BY name",
            )
        ]
        self.assertEqual(snapshot, after)


class TestValidation(unittest.TestCase):
    """``build`` rejects anything that is not a ``Book``."""

    def test_non_book_raises_type_error(self):
        for bad in (None, "t", 42, object()):
            with self.assertRaises(TypeError):
                build(bad)


if __name__ == "__main__":
    unittest.main()