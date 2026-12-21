# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 2: tests for knit.evidence_quality (pure scoring functions)."""
import math
import unittest

from knit.evidence_quality import (
    DEFAULT_HALF_LIFE_DAYS,
    Evidence,
    GroupQuality,
    assess,
    corroboration_boost,
    evidence_weight,
    freshness,
    quality_label,
    validate_evidence,
)


def make_evidence(**overrides):
    """Return a valid Evidence with sensible defaults, then apply overrides."""
    fields = dict(
        subject="елочка", key="высота", value="42", source="src-a",
        version=1, line=1, day="2024-01-15", confidence=0.9)
    fields.update(overrides)
    return Evidence(**fields)


class TestValidateEvidence(unittest.TestCase):
    def test_validate_accepts_valid_evidence(self):
        validate_evidence(make_evidence())
        validate_evidence(make_evidence(day="", confidence=0))
        validate_evidence(make_evidence(confidence=1))

    def test_validate_rejects_empty_text_fields(self):
        for field in ("subject", "key", "value", "source"):
            with self.assertRaises(ValueError):
                validate_evidence(make_evidence(**{field: ""}))
            with self.assertRaises(ValueError):
                validate_evidence(make_evidence(**{field: "   "}))

    def test_validate_rejects_bad_version_or_line(self):
        for bad in (0, -1, "1", True, None):
            with self.assertRaises(ValueError):
                validate_evidence(make_evidence(version=bad))
            with self.assertRaises(ValueError):
                validate_evidence(make_evidence(line=bad))

    def test_validate_rejects_bad_confidence(self):
        for bad in (-0.1, 1.1, "0.5", None, True, math.nan):
            with self.assertRaises(ValueError):
                validate_evidence(make_evidence(confidence=bad))

    def test_validate_rejects_bad_day(self):
        for bad in ("не дата", "2024-13-01", "2024-02-30", 20240115):
            with self.assertRaises(ValueError):
                validate_evidence(make_evidence(day=bad))

    def test_validate_rejects_non_evidence(self):
        with self.assertRaises(ValueError):
            validate_evidence({"subject": "x"})
        with self.assertRaises(ValueError):
            validate_evidence(None)


class TestCorroborationBoost(unittest.TestCase):
    def test_boost_values_are_exact_powers(self):
        self.assertEqual(corroboration_boost(0), 0.0)
        self.assertEqual(corroboration_boost(1), 0.5)
        self.assertEqual(corroboration_boost(2), 0.75)
        self.assertEqual(corroboration_boost(3), 0.875)
        self.assertEqual(corroboration_boost(10), 1.0 - 2.0 ** -10)

    def test_boost_is_monotonic_and_bounded(self):
        previous = -1.0
        for k in range(0, 20):
            value = corroboration_boost(k)
            self.assertGreaterEqual(value, previous)
            self.assertLessEqual(value, 1.0)
            previous = value

    def test_boost_rejects_bad_k(self):
        for bad in (-1, 1.5, True, "1", None):
            with self.assertRaises(ValueError):
                corroboration_boost(bad)


class TestFreshness(unittest.TestCase):
    def test_same_day_is_fresh(self):
        self.assertEqual(freshness("2024-01-15", "2024-01-15"), 1.0)

    def test_half_life_gives_half(self):
        value = freshness("2024-01-01", "2024-01-31", half_life_days=30)
        self.assertAlmostEqual(value, 0.5)

    def test_two_half_lives_give_a_quarter(self):
        value = freshness("2024-01-01", "2024-01-31", half_life_days=30)
        older = freshness("2023-12-02", "2024-01-31", half_life_days=30)
        self.assertAlmostEqual(older, value * 0.5)

    def test_future_day_is_neutral(self):
        self.assertEqual(freshness("2024-02-01", "2024-01-15"), 1.0)

    def test_empty_day_is_neutral(self):
        self.assertEqual(freshness("", "2024-01-15"), 1.0)

    def test_decay_is_monotonic_with_age(self):
        values = [freshness("2024-01-%02d" % day, "2024-03-31")
                  for day in range(1, 29)]
        self.assertEqual(values, sorted(values))

    def test_rejects_invalid_dates(self):
        with self.assertRaises(ValueError):
            freshness("не дата", "2024-01-15")
        with self.assertRaises(ValueError):
            freshness("2024-01-15", "завтра")
        with self.assertRaises(ValueError):
            freshness("2024-02-30", "2024-01-15")

    def test_rejects_bad_half_life(self):
        for bad in (0, -5, "x", None):
            with self.assertRaises(ValueError):
                freshness("2024-01-01", "2024-01-15", half_life_days=bad)


class TestEvidenceWeight(unittest.TestCase):
    def test_weight_is_product_of_factors(self):
        ev = make_evidence(confidence=0.8, day="2024-01-01")
        weight = evidence_weight(
            ev, source_reliability={"src-a": 0.5},
            reference_day="2024-01-31", half_life_days=30)
        self.assertAlmostEqual(weight, 0.8 * 0.5 * 0.5)

    def test_weight_bounds(self):
        self.assertEqual(
            evidence_weight(make_evidence(confidence=0)), 0.0)
        self.assertEqual(
            evidence_weight(make_evidence(confidence=1, day="")), 1.0)

    def test_unknown_source_defaults_to_reliable(self):
        ev = make_evidence(confidence=1.0, day="")
        self.assertEqual(evidence_weight(ev), 1.0)
        self.assertEqual(evidence_weight(ev, source_reliability={}), 1.0)

    def test_rejects_invalid_reliability(self):
        ev = make_evidence()
        with self.assertRaises(ValueError):
            evidence_weight(ev, source_reliability={"src-a": 1.5})
        with self.assertRaises(ValueError):
            evidence_weight(ev, source_reliability={"src-a": -0.1})
        with self.assertRaises(ValueError):
            evidence_weight(ev, source_reliability="not-a-mapping")

    def test_rejects_invalid_evidence(self):
        with self.assertRaises(ValueError):
            evidence_weight(make_evidence(confidence=2))

    def test_weight_never_exceeds_one(self):
        ev = make_evidence(confidence=1.0, day="2024-01-15")
        self.assertLessEqual(
            evidence_weight(ev, reference_day="2024-01-15"), 1.0)


class TestQualityLabel(unittest.TestCase):
    def test_thresholds(self):
        self.assertEqual(quality_label(0.0), "weak")
        self.assertEqual(quality_label(0.2), "weak")
        self.assertEqual(quality_label(1.0 / 3.0), "moderate")
        self.assertEqual(quality_label(0.5), "moderate")
        self.assertEqual(quality_label(2.0 / 3.0), "strong")
        self.assertEqual(quality_label(1.0), "strong")

    def test_rejects_out_of_range(self):
        for bad in (-0.1, 1.1, math.nan, "x", None, True):
            with self.assertRaises(ValueError):
                quality_label(bad)


class TestAssess(unittest.TestCase):
    def test_empty_input_gives_empty_result(self):
        self.assertEqual(assess([]), {})

    def test_single_source_cannot_be_strong(self):
        result = assess([make_evidence(confidence=1.0, day="")])
        group = result[("елочка", "высота")]
        self.assertEqual(group.n_sources, 1)
        self.assertEqual(group.label, "moderate")
        self.assertAlmostEqual(group.score, 0.5)

    def test_two_independent_sources_reach_strong(self):
        result = assess([
            make_evidence(confidence=1.0, day="", source="src-a"),
            make_evidence(confidence=1.0, day="", source="src-b"),
        ])
        group = result[("елочка", "высота")]
        self.assertEqual(group.n_sources, 2)
        self.assertEqual(group.label, "strong")
        self.assertAlmostEqual(group.score, 0.75)

    def test_same_source_repeated_does_not_boost(self):
        rows = [make_evidence(confidence=1.0, day="", line=line)
                for line in (1, 2, 3)]
        result = assess(rows)
        group = result[("елочка", "высота")]
        self.assertEqual(group.n_sources, 1)
        self.assertAlmostEqual(group.score, 0.5)

    def test_groups_are_separated_and_sorted(self):
        result = assess([
            make_evidence(subject="кот", key="место", source="a"),
            make_evidence(subject="елочка", key="высота", source="a"),
            make_evidence(subject="абан", key="ключ", source="b"),
        ])
        self.assertEqual(list(result), [("абан", "ключ"),
                                        ("елочка", "высота"),
                                        ("кот", "место")])

    def test_values_and_sources_are_sorted_tuples(self):
        result = assess([
            make_evidence(value="43", source="src-b"),
            make_evidence(value="42", source="src-a"),
        ])
        group = result[("елочка", "высота")]
        self.assertEqual(group.values, ("42", "43"))
        self.assertEqual(group.sources, ("src-a", "src-b"))
        self.assertIsInstance(group, GroupQuality)

    def test_reliability_lowering_pulls_score_down(self):
        rows = [make_evidence(confidence=1.0, day="", source="src-a"),
                make_evidence(confidence=1.0, day="", source="src-b")]
        plain = assess(rows)[("елочка", "высота")].score
        weighted = assess(
            rows, source_reliability={"src-a": 0.5, "src-b": 0.5}
        )[("елочка", "высота")].score
        self.assertLess(weighted, plain)

    def test_reference_day_decay_applied(self):
        rows = [make_evidence(confidence=1.0, day="2024-01-01"),
                make_evidence(confidence=1.0, day="2024-01-01",
                              source="src-b")]
        score = assess(rows, reference_day="2024-01-31",
                       half_life_days=30)[("елочка", "высота")].score
        self.assertAlmostEqual(score, 0.75 * 0.5)

    def test_invalid_evidence_rejected_before_scoring(self):
        with self.assertRaises(ValueError):
            assess([make_evidence(), make_evidence(confidence=5)])

    def test_result_is_deterministic(self):
        rows = [make_evidence(confidence=0.7, day="2024-01-10"),
                make_evidence(confidence=0.4, day="2024-01-01",
                              source="src-b")]
        first = assess(rows, reference_day="2024-01-15")
        second = assess(rows, reference_day="2024-01-15")
        self.assertEqual(first, second)
        self.assertEqual(list(first), list(second))

    def test_default_half_life_constant_used(self):
        self.assertEqual(DEFAULT_HALF_LIFE_DAYS, 90.0)


class TestFromRow(unittest.TestCase):
    def test_from_row_accepts_book_groups_shape(self):
        row = {"id": 1, "subject": "елочка", "key": "высота", "value": "42",
               "source": "src", "version": 1, "line": 1,
               "date": "2024-01-15", "confidence": 0.9}
        ev = Evidence.from_row(row)
        self.assertEqual(ev.day, "2024-01-15")
        self.assertEqual(ev.confidence, 0.9)

    def test_from_row_defaults_confidence_for_facts_shape(self):
        row = {"id": 1, "subject": "елочка", "key": "высота", "value": "42",
               "source": "src", "version": 1, "line": 1,
               "recorded_utc": "2024-01-15T00:00:00+00:00",
               "retracted_utc": None}
        ev = Evidence.from_row(row)
        self.assertEqual(ev.confidence, 1.0)
        self.assertEqual(ev.day, "")

    def test_from_row_rejects_incomplete_rows(self):
        with self.assertRaises(ValueError):
            Evidence.from_row({"subject": "x"})
        with self.assertRaises(ValueError):
            Evidence.from_row("not-a-mapping")


if __name__ == "__main__":
    unittest.main()