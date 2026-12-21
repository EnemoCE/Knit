# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 7: tests for ``knit.memory_context``.

Every database test uses a temporary SQLite file and closes all connections.
The context builder is read-only: these tests verify that no view ever
mutates the sources or facts tables.
"""
import dataclasses
import json
import os
import tempfile
import unittest

from knit.facts import Facts
from knit.memory import Memory
from knit.memory_context import (DEFAULT_CHAR_BUDGET, DEFAULT_TOP_K,
                                 ContextItem, MemoryContext)
from knit.research import Book

DOC = "Первое значение\nВторое значение\nТретье значение"
OTHER = "Иное значение\nЕщё строка"


class MemoryContextTestBase(unittest.TestCase):
    """Temporary database, book ``t``, automatic connection cleanup."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "mem.sqlite")
        self.mem = Memory(self.path, "t")
        self.addCleanup(self.mem.close)
        self.book = Book(self.mem)
        self.facts = Facts(self.mem)
        self.context = MemoryContext(self.mem)

    def put(self, name, body=DOC):
        """Store a source and return its version number."""
        return self.mem.put(name, body)

    def record(self, subject, key, value, source, version, line=1):
        """Record a fact and return its id."""
        return self.facts.record(subject, key, value, source, version, line)

    def sources_snapshot(self):
        """The full sources table as a sorted list of tuples."""
        return self.mem.db.execute(
            "SELECT book,name,version,body FROM sources "
            "ORDER BY book,name,version").fetchall()

    def facts_snapshot(self):
        """The full facts table as a sorted list of tuples."""
        return self.mem.db.execute(
            "SELECT id,book,subject,key,value,source,version,line,"
            "retracted_utc FROM facts ORDER BY id").fetchall()


class TestConstruction(MemoryContextTestBase):
    """Settings validation and defaults."""

    def test_defaults_exposed(self):
        self.assertEqual(DEFAULT_TOP_K, 5)
        self.assertEqual(DEFAULT_CHAR_BUDGET, 4000)

    def test_default_settings_applied(self):
        self.assertEqual(self.context.top_k, DEFAULT_TOP_K)
        self.assertEqual(self.context.char_budget, DEFAULT_CHAR_BUDGET)

    def test_custom_settings(self):
        context = MemoryContext(self.mem, top_k=2, char_budget=100)
        self.assertEqual(context.top_k, 2)
        self.assertEqual(context.char_budget, 100)

    def test_invalid_top_k_raises(self):
        for bad in (0, -1, True, False, 1.5, "3", None):
            with self.assertRaises(ValueError):
                MemoryContext(self.mem, top_k=bad)

    def test_invalid_char_budget_raises(self):
        for bad in (0, -5, True, 2.0, "x", None):
            with self.assertRaises(ValueError):
                MemoryContext(self.mem, char_budget=bad)

    def test_memory_and_book_bound(self):
        self.assertIs(self.context.memory, self.mem)
        self.assertEqual(self.context.book, "t")


class TestQuestionValidation(MemoryContextTestBase):
    """The question is validated, the database is never touched."""

    def test_empty_question_raises(self):
        for bad in ("", "   ", "\n", "\t \n"):
            with self.assertRaises(ValueError):
                self.context.build(bad)

    def test_non_string_question_raises(self):
        for bad in (None, 42, ["x"], b"x", {"a": 1}):
            with self.assertRaises(ValueError):
                self.context.build(bad)

    def test_build_does_not_mutate_sources(self):
        self.put("a")
        before = self.sources_snapshot()
        self.context.build("первое значение")
        self.assertEqual(self.sources_snapshot(), before)

    def test_build_does_not_mutate_facts(self):
        version = self.put("a")
        self.record("ёлка", "высота", "42", "a", version)
        before = self.facts_snapshot()
        self.context.build("первое значение")
        self.assertEqual(self.facts_snapshot(), before)


class TestEmptyMemory(MemoryContextTestBase):
    """Nothing stored yet, or nothing relevant to the question."""

    def test_no_sources_is_insufficient(self):
        result = self.context.build("первое значение")
        self.assertEqual(result["status"], "insufficient_evidence")
        self.assertEqual(result["items"], [])
        self.assertEqual(result["text"], "")
        self.assertEqual(result["chars"], 0)

    def test_echoes_settings_and_question(self):
        result = self.context.build("первое значение")
        self.assertEqual(result["question"], "первое значение")
        self.assertEqual(result["top_k"], DEFAULT_TOP_K)
        self.assertEqual(result["char_budget"], DEFAULT_CHAR_BUDGET)

    def test_unrelated_question_is_insufficient(self):
        self.put("a")
        result = self.context.build("квантовый синтез")
        self.assertEqual(result["status"], "insufficient_evidence")
        self.assertEqual(result["items"], [])

    def test_result_shape(self):
        self.put("a")
        result = self.context.build("первое значение")
        self.assertEqual(
            set(result),
            {"question", "status", "items", "text", "chars", "top_k",
             "char_budget"})

    def test_item_shape(self):
        self.put("a")
        result = self.context.build("первое значение")
        self.assertEqual(
            set(result["items"][0]),
            {"source", "version", "line", "quote", "matches", "position",
             "subject", "key", "fact_id"})


class TestRetrieval(MemoryContextTestBase):
    """Which lines become candidates, and in which order."""

    def test_finds_matching_line(self):
        self.put("a")
        result = self.context.build("первое значение")
        self.assertEqual(result["status"], "found")
        item = result["items"][0]
        self.assertEqual((item["source"], item["version"], item["line"]),
                         ("a", 1, 1))
        self.assertEqual(item["quote"], "Первое значение")

    def test_line_numbers_are_one_based(self):
        self.put("a")
        result = self.context.build("третье")
        self.assertEqual(result["items"][0]["line"], 3)

    def test_only_matching_lines_selected(self):
        self.put("a")
        result = self.context.build("первое")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["quote"], "Первое значение")

    def test_case_insensitive(self):
        self.put("a")
        result = self.context.build("ПЕРВОЕ ЗНАЧЕНИЕ")
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["items"][0]["quote"], "Первое значение")

    def test_multiple_sources_ordered_by_name_on_ties(self):
        self.put("b", "общее слово")
        self.put("a", "общее слово")
        result = self.context.build("общее слово")
        self.assertEqual([item["source"] for item in result["items"]],
                         ["a", "b"])

    def test_higher_bm25_score_first(self):
        self.put("a", "alpha alpha alpha alpha")
        self.put("b", "alpha beta")
        result = self.context.build("alpha")
        self.assertEqual(result["items"][0]["source"], "a")
        self.assertEqual(result["items"][1]["source"], "b")

    def test_superseded_version_not_retrieved(self):
        self.put("a", "старый контент")
        self.put("a", "новый свиток")
        result = self.context.build("старый контент")
        self.assertEqual(result["status"], "insufficient_evidence")
        result = self.context.build("новый свиток")
        self.assertEqual(result["items"][0]["version"], 2)

    def test_idempotent_put_keeps_version(self):
        first = self.put("a")
        second = self.put("a")
        self.assertEqual(first, second)
        result = self.context.build("первое значение")
        self.assertEqual(len(result["items"]), 3)

    def test_books_are_isolated(self):
        self.put("a", "только для книги t")
        mem_u = Memory(self.path, "u")
        self.addCleanup(mem_u.close)
        mem_u.put("b", "иной предмет")
        result = MemoryContext(mem_u).build("иной предмет")
        self.assertEqual(result["status"], "found")
        result = self.context.build("иной предмет")
        self.assertEqual(result["status"], "insufficient_evidence")

    def test_question_with_stopwords_only_is_insufficient(self):
        self.put("a")
        result = self.context.build("что это")
        # rank still matches any shared token, but no DOC line contains
        # "что" or "это", so nothing is selected.
        self.assertEqual(result["status"], "insufficient_evidence")

    def test_matches_counts_shared_terms(self):
        self.put("a")
        result = self.context.build("первое значение")
        item = result["items"][0]
        self.assertEqual(item["matches"], 2)

    def test_matches_zero_for_short_shared_token(self):
        # "ab" is shorter than the three-character term threshold, so the
        # overlap counted by ``matches`` stays zero even though BM25 matched.
        self.put("a", "ab cd\nпервое значение")
        result = MemoryContext(self.mem, top_k=10).build("ab")
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["items"][0]["matches"], 0)


class TestTopK(MemoryContextTestBase):
    """The item limit always holds."""

    def test_top_k_caps_items(self):
        self.put("a")
        result = MemoryContext(self.mem, top_k=2).build("значение")
        self.assertEqual(len(result["items"]), 2)

    def test_top_k_larger_than_candidates(self):
        self.put("a")
        result = MemoryContext(self.mem, top_k=50).build("значение")
        self.assertEqual(len(result["items"]), 3)

    def test_top_k_one_takes_best(self):
        self.put("a")
        result = MemoryContext(self.mem, top_k=1).build("первое")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["quote"], "Первое значение")

    def test_positions_are_sequential(self):
        self.put("a")
        result = MemoryContext(self.mem, top_k=2).build("значение")
        self.assertEqual([item["position"] for item in result["items"]],
                         [0, 1])

    def test_items_follow_bm25_order(self):
        from knit.ranking import rank
        self.put("a")
        result = MemoryContext(self.mem, top_k=3).build("значение")
        # Rebuild the corpus in the documented order and compare.
        corpus = ["Первое значение", "Второе значение", "Третье значение"]
        expected = rank("значение", corpus)
        got = [item["quote"] for item in result["items"]]
        self.assertEqual(got, [corpus[index] for index in expected])


class TestCharBudget(MemoryContextTestBase):
    """The rendered text never exceeds the character budget."""

    def test_chars_equals_len_text(self):
        self.put("a")
        result = self.context.build("значение")
        self.assertEqual(result["chars"], len(result["text"]))

    def test_budget_exactly_one_item(self):
        self.put("a")
        # Each rendered line is "[a v1 Ln] " (10 chars) + 15-char quote,
        # subsequent items add one newline character.
        result = MemoryContext(self.mem, char_budget=25).build("значение")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["chars"], 25)

    def test_budget_exactly_two_items(self):
        self.put("a")
        result = MemoryContext(self.mem, char_budget=51).build("значение")
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["chars"], 51)

    def test_budget_one_char_short_drops_last(self):
        self.put("a")
        result = MemoryContext(self.mem, char_budget=76).build("значение")
        self.assertEqual(len(result["items"]), 2)

    def test_budget_exactly_all_items(self):
        self.put("a")
        result = MemoryContext(self.mem, char_budget=77).build("значение")
        self.assertEqual(len(result["items"]), 3)
        self.assertEqual(result["chars"], 77)

    def test_budget_below_one_item_is_insufficient(self):
        self.put("a")
        result = MemoryContext(self.mem, char_budget=24).build("значение")
        self.assertEqual(result["status"], "insufficient_evidence")
        self.assertEqual(result["items"], [])
        self.assertEqual(result["chars"], 0)

    def test_text_joins_with_newlines(self):
        self.put("a")
        result = self.context.build("значение")
        lines = result["text"].split("\n")
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertTrue(line.startswith("[a v1 L"))

    def test_nothing_is_truncated(self):
        self.put("a")
        result = self.context.build("значение")
        for item in result["items"]:
            self.assertIn(item["quote"], result["text"])

    def test_walk_continues_past_an_unaffordable_item(self):
        # The long first line does not fit, the short later lines do.
        self.put("a", "alpha alpha alpha alpha alpha alpha\nbeta\ngamma")
        result = MemoryContext(self.mem, char_budget=40).build("alpha")
        self.assertLessEqual(result["chars"], 40)
        self.assertLess(len(result["items"]), 3)


class TestFactMetadata(MemoryContextTestBase):
    """Live verified facts enrich the line they cite."""

    def test_fact_metadata_attached(self):
        version = self.put("a")
        fact_id = self.record("ёлка", "высота", "42", "a", version, line=1)
        result = self.context.build("первое")
        item = result["items"][0]
        self.assertEqual(item["subject"], "ёлка")
        self.assertEqual(item["key"], "высота")
        self.assertEqual(item["fact_id"], fact_id)

    def test_unverified_lines_have_no_metadata(self):
        self.put("a")
        result = self.context.build("значение")
        for item in result["items"]:
            self.assertIsNone(item["subject"])
            self.assertIsNone(item["key"])
            self.assertIsNone(item["fact_id"])

    def test_retracted_fact_has_no_metadata(self):
        version = self.put("a")
        fact_id = self.record("ёлка", "высота", "42", "a", version, line=1)
        self.facts.retract(fact_id)
        result = self.context.build("первое")
        self.assertIsNone(result["items"][0]["subject"])
        self.assertIsNone(result["items"][0]["fact_id"])

    def test_smallest_fact_id_wins(self):
        version = self.put("a")
        first = self.record("первый", "ключ", "значение", "a", version, 1)
        second = self.record("второй", "ключ", "значение", "a", version, 1)
        self.assertLess(first, second)
        result = self.context.build("первое")
        self.assertEqual(result["items"][0]["fact_id"], first)
        self.assertEqual(result["items"][0]["subject"], "первый")

    def test_fact_citing_aged_version_not_attached(self):
        old_version = self.put("a", "старый текст")
        self.record("ёлка", "высота", "42", "a", old_version, 1)
        self.put("a", "новый текст")
        result = self.context.build("новый текст")
        self.assertEqual(result["status"], "found")
        self.assertIsNone(result["items"][0]["subject"])

    def test_metadata_appears_and_disappears_on_recompute(self):
        version = self.put("a")
        self.assertIsNone(
            self.context.build("первое")["items"][0]["fact_id"])
        fact_id = self.record("ёлка", "высота", "42", "a", version, 1)
        self.assertEqual(
            self.context.build("первое")["items"][0]["fact_id"], fact_id)
        self.facts.retract(fact_id)
        self.assertIsNone(
            self.context.build("первое")["items"][0]["fact_id"])

    def test_missing_facts_table_is_tolerated(self):
        bare = Memory(self.path, "t2")
        self.addCleanup(bare.close)
        bare.put("a", "первое значение")
        context = MemoryContext(bare)
        result = context.build("первое")
        self.assertEqual(result["status"], "found")
        self.assertIsNone(result["items"][0]["subject"])
        # Once the facts layer exists, metadata is attached immediately.
        facts = Facts(bare)
        version = bare.current()[0][1]
        fact_id = facts.record("ёлка", "высота", "42", "a", version, 1)
        result = context.build("первое")
        self.assertEqual(result["items"][0]["subject"], "ёлка")
        self.assertEqual(result["items"][0]["fact_id"], fact_id)


class TestRendering(unittest.TestCase):
    """ContextItem rendering and JSON serialisation."""

    def make_item(self):
        return ContextItem(source="a", version=1, line=2, quote="quote",
                           matches=3, position=0, subject="s", key="k",
                           fact_id=7)

    def test_render_format(self):
        self.assertEqual(self.make_item().render(), "[a v1 L2] quote")

    def test_to_dict_is_plain(self):
        self.assertEqual(
            self.make_item().to_dict(),
            {"source": "a", "version": 1, "line": 2, "quote": "quote",
             "matches": 3, "position": 0, "subject": "s", "key": "k",
             "fact_id": 7})

    def test_to_dict_json_serialisable(self):
        json.dumps(self.make_item().to_dict())

    def test_item_is_frozen(self):
        item = self.make_item()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            item.source = "b"

    def test_build_result_json_serialisable(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        mem = Memory(os.path.join(tmp.name, "m.sqlite"), "t")
        self.addCleanup(mem.close)
        version = mem.put("a", DOC)
        Facts(mem)
        context = MemoryContext(mem)
        blob = json.dumps(context.build("первое значение"),
                          ensure_ascii=False)
        self.assertIn("Первое значение", blob)


class TestDeterminism(MemoryContextTestBase):
    """Same inputs, same outputs, forever."""

    def test_repeated_build_identical(self):
        self.put("a")
        first = self.context.build("значение")
        second = self.context.build("значение")
        self.assertEqual(first, second)

    def test_two_instances_identical(self):
        self.put("a")
        other = MemoryContext(self.mem)
        self.assertEqual(self.context.build("значение"),
                         other.build("значение"))

    def test_order_stable_across_connections(self):
        # A second connection to the same file sees the same order.
        self.put("a")
        self.put("b", OTHER)
        first = [item["quote"] for item in
                 self.context.build("значение")["items"]]
        twin = Memory(self.path, "t")
        self.addCleanup(twin.close)
        second = [item["quote"] for item in
                  MemoryContext(twin).build("значение")["items"]]
        self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main()