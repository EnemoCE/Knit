# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 13: tests for ``knit.mi_export``.

Every database test uses a temporary SQLite file and closes all connections.
The snapshot is read-only: these tests never mutate existing modules.
"""
import hashlib
import json
import os
import tempfile
import unittest

from knit.memory import Memory
from knit.mi_export import SCHEMA_VERSION, SLOT_STATUSES, snapshot
from knit.research import Book

# bodies for ``Book.confirm``-based tests: the cited line must contain the
# subject and the value, so the sources carry them explicitly
BODY_A = "ёлка 42\nстарое значение\n"
BODY_B = "ёлка 43\n"
BODY_C = "вступление\nёлка старое значение\nзаключение\n"

#: the exact top-level shape every snapshot must have
TOP_LEVEL_FIELDS = {"schema", "book", "counts", "sources", "knowledge",
                    "provenance", "conflicts", "references"}


class ExportTestBase(unittest.TestCase):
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
    """An empty notebook exports an empty but valid snapshot."""

    def test_empty_book(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(os.path.join(tmp, "mem.sqlite"), "t")
            self.addCleanup(mem.close)
            state = snapshot(Book(mem))
        self.assertEqual(state["schema"], SCHEMA_VERSION)
        self.assertEqual(state["book"], "t")
        self.assertEqual(set(state), TOP_LEVEL_FIELDS)
        for field in ("sources", "knowledge", "provenance", "conflicts",
                      "references"):
            self.assertEqual(state[field], [])
        self.assertEqual(
            state["counts"],
            {"sources": 0, "versions": 0, "slots": 0, "facts": 0,
             "conflicts": 0, "references": 0},
        )
        # the snapshot is JSON-compatible even when empty
        self.assertEqual(json.loads(json.dumps(state)), state)

    def test_declared_vocabulary(self):
        self.assertEqual(SCHEMA_VERSION, 1)
        self.assertEqual(set(SLOT_STATUSES),
                         {"supported", "conflict", "resolved"})


class TestSupported(ExportTestBase):
    """One confirmed fact produces a supported slot with exact provenance."""

    def setUp(self):
        super().setUp()
        self.version = self.put("a")
        self.fid = self.confirm("a", self.version, 1,
                                "ёлка", "размер", "42")

    def test_snapshot_shape(self):
        state = snapshot(self.book)
        self.assertEqual(set(state), TOP_LEVEL_FIELDS)
        self.assertEqual(state["schema"], SCHEMA_VERSION)
        self.assertEqual(state["book"], "t")
        self.assertEqual(state["counts"]["slots"], 1)
        self.assertEqual(state["counts"]["facts"], 1)
        self.assertEqual(state["counts"]["conflicts"], 0)
        slot = state["knowledge"][0]
        self.assertEqual(slot["subject"], "ёлка")
        self.assertEqual(slot["key"], "размер")
        self.assertEqual(slot["status"], "supported")
        self.assertEqual(slot["value"], "42")
        self.assertEqual(slot["current"], self.fid)
        self.assertEqual(slot["reason"], "")
        self.assertEqual(slot["fact_ids"], [self.fid])

    def test_typed_provenance(self):
        state = snapshot(self.book)
        self.assertEqual(state["provenance"], [{
            "id": self.fid,
            "subject": "ёлка",
            "key": "размер",
            "value": "42",
            "source": "a",
            "version": self.version,
            "line": 1,
            "date": "2024-01-01",
            "confidence": 1.0,
        }])

    def test_source_content_hash(self):
        state = snapshot(self.book)
        expected = hashlib.sha256(BODY_A.encode("utf-8")).hexdigest()
        source = state["sources"][0]
        self.assertEqual(source["name"], "a")
        self.assertEqual(source["version_count"], 1)
        self.assertEqual(source["latest_version"], self.version)
        self.assertEqual(source["content_hash"], expected)
        self.assertEqual(source["versions"][0]["content_hash"], expected)
        self.assertEqual(source["versions"][0]["lines"], 2)
        self.assertEqual(state["counts"]["sources"], 1)
        self.assertEqual(state["counts"]["versions"], 1)

    def test_citation_reference(self):
        state = snapshot(self.book)
        self.assertEqual(state["counts"]["references"], 1)
        self.assertEqual(state["references"], [{
            "source": "a",
            "version": self.version,
            "line": 1,
            "fact_ids": [self.fid],
        }])

    def test_multiple_slots_sorted_by_subject_and_key(self):
        version = self.mem.put("a", "ёлка 42\nснежинка белый\nёлка красный\n")
        self.confirm("a", version, 1, "ёлка", "размер", "42")
        self.confirm("a", version, 2, "снежинка", "цвет", "белый")
        self.confirm("a", version, 3, "ёлка", "цвет", "красный")
        state = snapshot(self.book)
        self.assertEqual(state["counts"]["slots"], 3)
        # the order is the Unicode code-point order of the sorted tuples:
        # it is deterministic and locale-independent, so "с" (U+0441)
        # precedes "ё" (U+0451)
        self.assertEqual(
            [(slot["subject"], slot["key"]) for slot in state["knowledge"]],
            [("снежинка", "цвет"), ("ёлка", "размер"), ("ёлка", "цвет")],
        )


class TestContentHashes(ExportTestBase):
    """Per-version hashes track every stored body exactly."""

    def test_versions_are_hashed_individually(self):
        third_body = "ёлка 44\nновый текст\n"
        self.put("a", BODY_A)
        self.put("a", BODY_B)
        self.put("a", third_body)
        state = snapshot(self.book)
        source = state["sources"][0]
        self.assertEqual(source["version_count"], 3)
        self.assertEqual(source["latest_version"], 3)
        for entry, body in zip(source["versions"],
                               [BODY_A, BODY_B, third_body]):
            self.assertEqual(
                entry["content_hash"],
                hashlib.sha256(body.encode("utf-8")).hexdigest(),
            )
        # the per-source hash is the hash of the latest body
        self.assertEqual(
            source["content_hash"],
            hashlib.sha256(third_body.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(state["counts"]["versions"], 3)

    def test_deduplicated_put_does_not_add_versions(self):
        self.put("a", BODY_A)
        self.put("a", BODY_A)  # identical body: no new version
        self.assertEqual(snapshot(self.book)["counts"]["versions"], 1)


class TestConflicts(ExportTestBase):
    """An undecided conflict is listed; an explicit choice resolves it."""

    def setUp(self):
        super().setUp()
        self.v1 = self.mem.put("a", BODY_A)
        self.v2 = self.mem.put("b", BODY_B)
        self.fid_a = self.confirm("a", self.v1, 1,
                                  "ёлка", "размер", "42")
        self.fid_b = self.confirm("b", self.v2, 1,
                                  "ёлка", "размер", "43")

    def test_conflict_section(self):
        state = snapshot(self.book)
        slot = state["knowledge"][0]
        self.assertEqual(slot["status"], "conflict")
        self.assertIsNone(slot["value"])
        self.assertIsNone(slot["current"])
        self.assertEqual(slot["reason"], "")
        self.assertEqual(state["counts"]["conflicts"], 1)
        self.assertEqual(state["conflicts"], [{
            "subject": "ёлка",
            "key": "размер",
            "values": ["42", "43"],
            "fact_ids": sorted([self.fid_a, self.fid_b]),
        }])
        # both claims stay in the provenance: nothing is overwritten
        self.assertEqual(state["counts"]["facts"], 2)
        self.assertEqual(state["counts"]["conflicts"], 1)

    def test_explicit_choice_resolves(self):
        self.book.choose(self.fid_b, "версия 43 новее")
        state = snapshot(self.book)
        slot = state["knowledge"][0]
        self.assertEqual(slot["status"], "resolved")
        self.assertEqual(slot["reason"], "версия 43 новее")
        self.assertEqual(slot["value"], "43")
        self.assertEqual(slot["current"], self.fid_b)
        self.assertEqual(state["conflicts"], [])
        self.assertEqual(state["counts"]["conflicts"], 0)
        # the losing claim keeps its provenance row
        self.assertEqual(state["counts"]["facts"], 2)


class TestUpdates(ExportTestBase):
    """Superseded versions and retracted facts leave the snapshot."""

    def test_new_version_replaces_old_value(self):
        v1 = self.mem.put("a", BODY_A)
        self.confirm("a", v1, 1, "ёлка", "размер", "42")
        v2 = self.mem.put("a", "ёлка 43\nновый текст\n")
        new_fid = self.confirm("a", v2, 1, "ёлка", "размер", "43")
        state = snapshot(self.book)
        # only the current version of the source is live knowledge
        self.assertEqual(state["counts"]["facts"], 1)
        row = state["provenance"][0]
        self.assertEqual(row["id"], new_fid)
        self.assertEqual(row["value"], "43")
        self.assertEqual(row["version"], v2)
        # the reference index points at the current version only
        self.assertEqual(state["references"], [{
            "source": "a", "version": v2, "line": 1,
            "fact_ids": [new_fid],
        }])
        # both stored versions keep their own content hash
        source = state["sources"][0]
        self.assertEqual(source["version_count"], 2)
        self.assertEqual(source["latest_version"], v2)

    def test_retracted_fact_leaves_the_snapshot(self):
        v1 = self.mem.put("a", BODY_A)
        v2 = self.mem.put("b", BODY_B)
        fid_a = self.confirm("a", v1, 1, "ёлка", "размер", "42")
        fid_b = self.confirm("b", v2, 1, "ёлка", "размер", "43")
        self.assertTrue(self.book.facts.retract(fid_a))
        state = snapshot(self.book)
        # the conflict collapses to a single supported value
        slot = state["knowledge"][0]
        self.assertEqual(slot["status"], "supported")
        self.assertEqual(slot["value"], "43")
        self.assertEqual(state["conflicts"], [])
        self.assertEqual([row["id"] for row in state["provenance"]], [fid_b])
        self.assertEqual(state["counts"]["facts"], 1)


class TestIsolation(ExportTestBase):
    """Two notebooks sharing one file never see each other's snapshot."""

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

        state_a = snapshot(self.book)
        state_b = snapshot(other_book)
        self.assertEqual(state_a["book"], "t")
        self.assertEqual(state_b["book"], "other")
        # each snapshot holds only its own notebook's knowledge
        self.assertEqual(state_a["counts"]["facts"], 1)
        self.assertEqual(state_b["counts"]["facts"], 2)
        self.assertEqual(state_a["knowledge"][0]["status"], "supported")
        self.assertEqual(state_b["knowledge"][0]["status"], "conflict")
        # a decision in one book does not touch the other
        other_book.choose(other_fid, "версия новее")
        self.assertEqual(
            snapshot(self.book)["knowledge"][0]["status"], "supported")
        self.assertEqual(
            snapshot(other_book)["knowledge"][0]["status"], "resolved")

    def test_snapshot_is_read_only(self):
        version = self.put("a", BODY_A)
        self.confirm("a", version, 1, "ёлка", "размер", "42")
        queries = (
            "SELECT id,book,subject,key,value,source,version,line,"
            "recorded_utc,retracted_utc FROM facts ORDER BY id",
            "SELECT fid,day,confidence FROM verified ORDER BY fid",
            "SELECT book,members,winner,reason FROM decisions",
            "SELECT book,name,version,body FROM sources ORDER BY name",
        )
        before = [list(self.mem.db.execute(sql)) for sql in queries]
        files_before = sorted(os.listdir(self._tmp.name))
        snapshot(self.book)
        snapshot(self.book)
        after = [list(self.mem.db.execute(sql)) for sql in queries]
        self.assertEqual(before, after)
        # the snapshot performs no file writes at all
        self.assertEqual(sorted(os.listdir(self._tmp.name)), files_before)

    def test_no_paths_or_credentials_in_the_export(self):
        version = self.put("a", BODY_A)
        self.confirm("a", version, 1, "ёлка", "размер", "42")
        text = json.dumps(snapshot(self.book))
        # no local path, no database file name, no environment trace
        self.assertNotIn(self._tmp.name, text)
        self.assertNotIn(self.path, text)
        self.assertNotIn("mem.sqlite", text)
        home = os.environ.get("HOME")
        if home:
            self.assertNotIn(home, text)


class TestDeterminism(ExportTestBase):
    """Repeated exports of unchanged data are byte-identical."""

    def test_repeated_exports_are_byte_identical(self):
        v1 = self.mem.put("a", BODY_A)
        v2 = self.mem.put("b", BODY_B)
        self.confirm("a", v1, 1, "ёлка", "размер", "42")
        self.confirm("b", v2, 1, "ёлка", "размер", "43")
        first = json.dumps(snapshot(self.book))
        second = json.dumps(snapshot(self.book))
        self.assertEqual(first, second)
        # and the snapshot survives a JSON round trip unchanged
        self.assertEqual(json.loads(first), json.loads(second))


class TestValidation(unittest.TestCase):
    """``snapshot`` rejects anything that is not a ``research.Book``."""

    def test_snapshot_rejects_non_book(self):
        mem = Memory(":memory:", "t")
        try:
            for bad in (None, "t", 42, object(), mem):
                with self.assertRaises(TypeError):
                    snapshot(bad)
        finally:
            mem.close()


if __name__ == "__main__":
    unittest.main()