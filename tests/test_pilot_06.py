# SPDX-License-Identifier: AGPL-3.0-only
import unittest

from knit.metrics import score
from knit.scenarios import play


class ScorePlayback(unittest.TestCase):
    def test_perfect_playback_matches_gold_statuses_and_citations(self):
        results = play([
            dict(op="add", name="tetrad", body="кот видит мышь"),
            dict(op="ask", question="кот видит"),
            dict(op="fail"),
        ], mode="baseline")
        gold = [
            dict(status="added"),
            dict(status="answer", source="tetrad", version=1, line=1,
                 quote="кот видит мышь"),
            dict(status="tool_error"),
        ]
        report = score(results, gold)
        self.assertEqual(report["passed"], 3)
        self.assertEqual(report["total"], 3)
        self.assertEqual(report["accuracy"], 1.0)

    def test_status_mismatch_and_ungrounded_citation_are_errors(self):
        results = play([
            dict(op="add", name="doc", body="первая"),
            dict(op="ask", question="нет такого"),
        ], mode="baseline")
        # the ask row finds no evidence and carries no citations, so a gold
        # entry demanding a citation can never pass
        gold = [
            dict(status="added"),
            dict(status="answer", source="doc", version=1, line=1,
                 quote="первая"),
        ]
        report = score(results, gold)
        self.assertEqual(report["passed"], 1)
        self.assertEqual(report["total"], 2)
        self.assertEqual(report["accuracy"], 0.5)

    def test_citation_fields_must_match_inside_one_single_citation(self):
        rows = [dict(status="answer", citations=[
            dict(source="a", version=1, line=1, quote="кот"),
            dict(source="b", version=2, line=3, quote="мышь"),
        ])]
        # all four fields of one citation: passes
        self.assertEqual(score(rows, [dict(status="answer", source="b",
                                           version=2, line=3,
                                           quote="мышь")])["passed"], 1)
        # fields split across two citations: never one reference -> fails
        self.assertEqual(score(rows, [dict(status="answer", source="a",
                                           quote="мышь")])["passed"], 0)
        # a field that exists in no citation -> fails
        self.assertEqual(score(rows, [dict(status="answer",
                                           source="c")])["passed"], 0)


class ScoreBoundaries(unittest.TestCase):
    def test_empty_inputs_give_zero_total_and_none_accuracy(self):
        self.assertEqual(score([], []),
                         dict(passed=0, total=0, accuracy=None))

    def test_missing_and_surplus_steps_widen_total_and_lower_accuracy(self):
        gold = [dict(status="added"), dict(status="answer")]
        # gap: playback stopped early, the missing step is an error
        self.assertEqual(score([dict(status="added")], gold),
                         dict(passed=1, total=2, accuracy=0.5))
        # surplus: an unexpected extra step is an error too
        self.assertEqual(
            score([dict(status="added"), dict(status="answer"),
                   dict(status="tool_error")], gold),
            dict(passed=2, total=3, accuracy=2 / 3))


if __name__ == "__main__":
    unittest.main()