# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 2: deterministic evidence quality scoring.

This module answers one question without touching any database: *how strong is
the evidence behind a claim?* Every function is pure and deterministic, so the
same input always yields the same score.

Scoring model
-------------
Each piece of evidence is one :class:`Evidence` row carrying the provenance of
a claim (source, version, line), the observation ``day`` and the subjective
``confidence`` recorded at confirmation time. The weight of a single evidence
item is::

    w = confidence * source_reliability(source) * freshness(day)

where ``freshness`` decays exponentially with a configurable half life and
``source_reliability`` defaults to 1.0 for every source. A group of evidence
items sharing (subject, key) is scored as::

    Q = corroboration_boost(k) * mean(max_weight_per_source)

with ``k`` the number of *distinct sources* in the group. Because
``corroboration_boost(1) == 0.5``, a single source can never reach the
``"strong"`` label: strength requires independent corroboration. All scores are
clamped to ``[0, 1]``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Mapping, Optional

__all__ = [
    "DEFAULT_HALF_LIFE_DAYS",
    "WEAK_THRESHOLD",
    "MODERATE_THRESHOLD",
    "Evidence",
    "GroupQuality",
    "validate_evidence",
    "corroboration_boost",
    "freshness",
    "evidence_weight",
    "quality_label",
    "assess",
]

#: Default exponential half life (in days) used by :func:`freshness`.
DEFAULT_HALF_LIFE_DAYS = 90.0
#: Scores strictly below this threshold are labelled ``"weak"``.
WEAK_THRESHOLD = 1.0 / 3.0
#: Scores at or above this threshold are labelled ``"strong"``.
MODERATE_THRESHOLD = 2.0 / 3.0


def _require_text(field: str, text: object) -> str:
    """Return ``text`` when it is a non-empty string, else raise ValueError."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty " + field)
    return text


def _require_positive_int(field: str, number: object) -> int:
    """Return ``number`` when it is a positive int (bool rejected)."""
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise ValueError(field + " must be a positive integer")
    return number


def _require_unit_interval(field: str, number: object) -> float:
    """Return ``number`` as a float in [0, 1]; NaN and out-of-range raise."""
    if isinstance(number, bool) or not isinstance(number, (int, float)):
        raise ValueError(field + " must be a number in [0, 1]")
    value = float(number)
    if math.isnan(value) or not (0.0 <= value <= 1.0):
        raise ValueError(field + " must be in [0, 1]")
    return value


@dataclass(frozen=True)
class Evidence:
    """One immutable piece of evidence for a (subject, key) claim.

    ``day`` is an ISO-8601 date or the empty string meaning "unknown"; an
    unknown date is treated as neutral by :func:`freshness`. ``confidence`` is
    the subjective confidence recorded when the fact was confirmed, in [0, 1].
    """

    subject: str
    key: str
    value: str
    source: str
    version: int
    line: int
    day: str = ""
    confidence: float = 1.0

    @classmethod
    def from_row(cls, row: Mapping) -> "Evidence":
        """Build an :class:`Evidence` from a fact row mapping.

        Accepts the row shapes produced by ``knit.research.Book.groups()``
        (which carries ``date`` and ``confidence``) and by
        ``knit.facts.Facts.list_facts()`` (which carries neither). Missing
        ``confidence`` is treated as 1.0 because the facts layer does not
        record one; missing date becomes the empty string. Raises ``ValueError``
        when a required field is missing or malformed.
        """
        if not isinstance(row, Mapping):
            raise ValueError("row must be a mapping")
        day = row.get("day")
        if day is None:
            day = row.get("date", "")
        if day is None:
            day = ""
        confidence = row.get("confidence", 1.0)
        evidence = cls(
            subject=str(row.get("subject", "")),
            key=str(row.get("key", "")),
            value=str(row.get("value", "")),
            source=str(row.get("source", "")),
            version=row.get("version", 0),
            line=row.get("line", 0),
            day="" if day is None else str(day),
            confidence=confidence,
        )
        validate_evidence(evidence)
        return evidence


def validate_evidence(evidence: Evidence) -> None:
    """Raise ``ValueError`` unless every field of ``evidence`` is valid.

    Checks: subject/key/value/source are non-empty strings, version and line
    are positive integers, confidence is a number in [0, 1] (NaN rejected) and
    ``day`` is either the empty string or a valid ISO-8601 date.
    """
    if not isinstance(evidence, Evidence):
        raise ValueError("evidence must be an Evidence instance")
    _require_text("subject", evidence.subject)
    _require_text("key", evidence.key)
    _require_text("value", evidence.value)
    _require_text("source", evidence.source)
    _require_positive_int("version", evidence.version)
    _require_positive_int("line", evidence.line)
    _require_unit_interval("confidence", evidence.confidence)
    day = evidence.day
    if day != "":
        if not isinstance(day, str):
            raise ValueError("day must be a string or the empty string")
        try:
            date.fromisoformat(day)
        except ValueError as exc:
            raise ValueError("invalid day: " + day) from exc


def corroboration_boost(k: int) -> float:
    """Return the geometric corroboration multiplier for ``k`` sources.

    ``boost(k) = 1 - 2**-k``: 0 sources give 0.0, one source gives 0.5, two
    give 0.75, three give 0.875, approaching 1.0 but never reaching it. Each
    additional *independent* source therefore adds a diminishing amount of
    confidence. Raises ``ValueError`` when ``k`` is not a non-negative int.
    """
    if not isinstance(k, int) or isinstance(k, bool) or k < 0:
        raise ValueError("k must be a non-negative integer")
    return 1.0 - 2.0 ** (-k)


def freshness(day: str, reference_day: str,
              half_life_days: float = DEFAULT_HALF_LIFE_DAYS) -> float:
    """Return the exponential freshness factor in ``(0, 1]`` for ``day``.

    ``factor = 2 ** (-(delta_days / half_life_days))`` where ``delta_days`` is
    the whole-day distance from ``day`` to ``reference_day``. An empty ``day``
    (unknown date), an empty ``reference_day`` or a future date yields the
    neutral factor 1.0. Raises ``ValueError`` on a malformed non-empty
    ``day``/``reference_day`` or a non-positive ``half_life_days``.
    """
    if not isinstance(half_life_days, (int, float)) or isinstance(
            half_life_days, bool) or half_life_days <= 0:
        raise ValueError("half_life_days must be a positive number")
    if day == "" or reference_day == "":
        # An unknown observation date or an absent reference is neutral: the
        # evidence is treated as fresh rather than penalised.
        return 1.0
    if not isinstance(day, str) or not isinstance(reference_day, str):
        raise ValueError("day and reference_day must be strings")
    try:
        observed = date.fromisoformat(day)
        reference = date.fromisoformat(reference_day)
    except ValueError as exc:
        raise ValueError("invalid ISO date") from exc
    delta_days = (reference - observed).days
    if delta_days <= 0:
        return 1.0
    return math.pow(2.0, -float(delta_days) / float(half_life_days))


def evidence_weight(evidence: Evidence, *,
                    source_reliability: Optional[Mapping] = None,
                    reference_day: Optional[str] = None,
                    half_life_days: float = DEFAULT_HALF_LIFE_DAYS) -> float:
    """Return the weight ``confidence * reliability * freshness`` in [0, 1].

    ``source_reliability`` maps source names to factors in [0, 1]; sources
    absent from the mapping default to 1.0. ``reference_day`` anchors the
    freshness decay; when it is ``None`` or empty, freshness is neutral (1.0).
    Raises ``ValueError`` when the evidence or a reliability factor is invalid.
    """
    validate_evidence(evidence)
    confidence = _require_unit_interval("confidence", evidence.confidence)
    reliability = 1.0
    if source_reliability is not None:
        if not isinstance(source_reliability, Mapping):
            raise ValueError("source_reliability must be a mapping or None")
        raw = source_reliability.get(evidence.source, 1.0)
        reliability = _require_unit_interval(
            "source reliability of " + evidence.source, raw)
    ref = reference_day if reference_day else ""
    decay = freshness(evidence.day, ref, half_life_days)
    weight = confidence * reliability * decay
    return max(0.0, min(1.0, weight))


def quality_label(score: float) -> str:
    """Return ``"weak"``, ``"moderate"`` or ``"strong"`` for ``score``.

    Thresholds: ``score < 1/3`` is weak, ``1/3 <= score < 2/3`` is moderate,
    ``score >= 2/3`` is strong. Raises ``ValueError`` when ``score`` is not a
    number in [0, 1].
    """
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        raise ValueError("score must be a number in [0, 1]")
    value = float(score)
    if math.isnan(value) or not (0.0 <= value <= 1.0):
        raise ValueError("score must be in [0, 1]")
    if value < WEAK_THRESHOLD:
        return "weak"
    if value < MODERATE_THRESHOLD:
        return "moderate"
    return "strong"


@dataclass(frozen=True)
class GroupQuality:
    """Aggregate quality of all evidence for one (subject, key) claim."""

    subject: str
    key: str
    values: tuple
    sources: tuple
    n_sources: int
    score: float
    label: str


def assess(evidences: Iterable, *,
           source_reliability: Optional[Mapping] = None,
           reference_day: Optional[str] = None,
           half_life_days: float = DEFAULT_HALF_LIFE_DAYS) -> dict:
    """Score every (subject, key) group of evidence deterministically.

    Returns a dict keyed by ``(subject, key)`` — inserted in sorted key order —
    mapping to a :class:`GroupQuality`. The group score is
    ``corroboration_boost(k) * mean(max_weight_per_source)`` where ``k`` counts distinct
    sources. Every evidence item is validated first; a single invalid item
    raises ``ValueError`` before any scoring happens.
    """
    if source_reliability is not None and not isinstance(
            source_reliability, Mapping):
        raise ValueError("source_reliability must be a mapping or None")
    if reference_day is not None and not isinstance(reference_day, str):
        raise ValueError("reference_day must be a string or None")
    items = []
    for evidence in evidences:
        validate_evidence(evidence)
        items.append(evidence)
    groups: dict = {}
    for evidence in items:
        groups.setdefault((evidence.subject, evidence.key), []).append(evidence)
    result: dict = {}
    for group_key in sorted(groups):
        rows = groups[group_key]
        weights = [
            evidence_weight(row, source_reliability=source_reliability,
                           reference_day=reference_day,
                           half_life_days=half_life_days)
            for row in rows
        ]
        sources = {row.source for row in rows}
        best = {}
        for row, weight in zip(rows, weights):
            best[row.source] = max(weight, best.get(row.source, 0.0))
        mean_weight = sum(best[k] for k in sorted(best)) / len(best)
        score = corroboration_boost(len(sources)) * mean_weight
        score = max(0.0, min(1.0, score))
        result[group_key] = GroupQuality(
            subject=group_key[0],
            key=group_key[1],
            values=tuple(sorted({row.value for row in rows})),
            sources=tuple(sorted(sources)),
            n_sources=len(sources),
            score=score,
            label=quality_label(score),
        )
    return result