# SPDX-License-Identifier: AGPL-3.0-only
import unittest

from knit.ranking import rank


class TestRank(unittest.TestCase):
    def test_only_matching_lines_ranked(self):
        lines = ["ёлка", "Ёлка в лесу", "ель", "нет тут"]
        # casefold makes ЁЛКА match both ёлка lines; shorter line scores higher
        self.assertEqual(rank("ЁЛКА", lines), [0, 1])

    def test_length_normalisation_prefers_short_line(self):
        # b=0.75 penalises long documents: same tf=1, short line wins
        lines = ["кот", "кот и мышь и собака и паук"]
        self.assertEqual(rank("кот", lines), [0, 1])

    def test_repeated_query_terms_boost_repeated_line(self):
        # repeated question terms count with multiplicity
        lines = ["кот", "кот кот"]
        self.assertEqual(rank("кот кот", lines), [1, 0])

    def test_identical_lines_keep_input_order(self):
        # stable ties: equal scores stay in original line order
        lines = ["кот", "нет", "кот", "кот"]
        self.assertEqual(rank("кот", lines), [0, 2, 3])


class TestRankEdgeCases(unittest.TestCase):
    def test_empty_inputs(self):
        self.assertEqual(rank("", ["кот"]), [])
        self.assertEqual(rank("   ", ["кот"]), [])
        self.assertEqual(rank("кот", []), [])
        self.assertEqual(rank("кот", ["", "нет"]), [])

    def test_no_overlap_returns_empty(self):
        self.assertEqual(rank("кит", ["кот", "котик"]), [])

    def test_type_errors(self):
        with self.assertRaises(TypeError):
            rank(42, ["кот"])
        with self.assertRaises(TypeError):
            rank("кот", "кот")
        with self.assertRaises(TypeError):
            rank("кот", None)


if __name__ == "__main__":
    unittest.main()