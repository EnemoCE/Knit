"""Evaluation metrics for the Knit research agent.

All functions are pure — they accept data and return results without side effects.

Empty-set handling:
  - When the ground-truth set is empty and the predicted set is empty, the metric
    returns 1.0 (perfect agreement).
  - When the ground-truth set is empty but the predicted set is not, the metric
    returns 0.0 (false positives exist).
  - When the ground-truth set is non-empty but the predicted set is empty, the
    metric returns 0.0 (nothing was retrieved).
"""

from __future__ import annotations

from typing import Any, Sequence


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _as_set(items: Sequence[Any] | None) -> set[Any]:
    """Convert a sequence to a set, treating None as empty."""
    if not items:
        return set()
    return set(items)


def _safe_div(numerator: float, denominator: float) -> float:
    """Division that returns 0.0 when denominator is zero."""
    if denominator == 0:
        return 0.0
    return numerator / denominator


# ---------------------------------------------------------------------------
# Retrieval metrics
# ---------------------------------------------------------------------------

def recall_at_k(
    relevant: Sequence[Any],
    retrieved: Sequence[Any],
    k: int,
) -> float:
    """Recall@K: fraction of relevant items found in top-K retrieved.

    Returns 1.0 when both sets are empty (perfect agreement).
    Returns 0.0 when relevant is non-empty but retrieved is empty.
    """
    rel = _as_set(relevant)
    if not rel:
        return 1.0 if not retrieved else 0.0
    top_k = _as_set(retrieved[:k])
    return _safe_div(len(rel & top_k), len(rel))


def precision_at_k(
    relevant: Sequence[Any],
    retrieved: Sequence[Any],
    k: int,
) -> float:
    """Precision@K: fraction of top-K retrieved items that are relevant.

    Returns 0.0 when retrieved is empty or top-K is empty.
    Returns 1.0 when both sets are empty.
    """
    rel = _as_set(relevant)
    top_k = _as_set(retrieved[:k])
    if not top_k:
        return 1.0 if not rel else 0.0
    return _safe_div(len(rel & top_k), len(top_k))


def mrr(
    relevant: Sequence[Any],
    retrieved: Sequence[Any],
) -> float:
    """Mean Reciprocal Rank: 1/rank of the first relevant item.

    Returns 0.0 when no relevant item appears in retrieved.
    Returns 0.0 when relevant is empty (no ground truth to evaluate).
    """
    rel = _as_set(relevant)
    if not rel:
        return 0.0
    for i, item in enumerate(retrieved, start=1):
        if item in rel:
            return 1.0 / i
    return 0.0


def hit_rate_at_k(
    relevant: Sequence[Any],
    retrieved: Sequence[Any],
    k: int,
) -> float:
    """Hit Rate@K: 1.0 if at least one relevant item is in top-K, else 0.0.

    Returns 0.0 when relevant is empty.
    """
    rel = _as_set(relevant)
    if not rel:
        return 0.0
    top_k = _as_set(retrieved[:k])
    return 1.0 if rel & top_k else 0.0


# ---------------------------------------------------------------------------
# Citation metrics
# ---------------------------------------------------------------------------

def citation_precision(
    cited: Sequence[Any],
    valid: Sequence[Any],
) -> float:
    """Citation precision: fraction of cited items that are valid.

    Returns 0.0 when cited is empty (no citations produced).
    Returns 1.0 when both cited and valid are empty.
    """
    c = _as_set(cited)
    v = _as_set(valid)
    if not c:
        return 1.0 if not v else 0.0
    return _safe_div(len(c & v), len(c))


def citation_recall(
    cited: Sequence[Any],
    valid: Sequence[Any],
) -> float:
    """Citation recall: fraction of valid items that were cited.

    Returns 1.0 when both cited and valid are empty.
    Returns 0.0 when valid is non-empty but cited is empty.
    """
    c = _as_set(cited)
    v = _as_set(valid)
    if not v:
        return 1.0 if not c else 0.0
    return _safe_div(len(c & v), len(v))


# ---------------------------------------------------------------------------
# Answer quality metrics
# ---------------------------------------------------------------------------

def answer_accuracy(
    predicted: Sequence[str],
    expected: Sequence[str],
) -> float:
    """Answer accuracy: fraction of expected answers that appear in predicted.

    Uses exact string matching (case-insensitive, stripped).
    Returns 1.0 when both are empty.
    Returns 0.0 when expected is non-empty but predicted is empty.
    """
    if not expected:
        return 1.0 if not predicted else 0.0
    pred_norm = {s.strip().lower() for s in predicted if s}
    exp_norm = {s.strip().lower() for s in expected if s}
    if not exp_norm:
        return 1.0 if not pred_norm else 0.0
    return _safe_div(len(pred_norm & exp_norm), len(exp_norm))


def refusal_accuracy(
    refused: Sequence[bool],
    should_refuse: Sequence[bool],
) -> float:
    """Refusal accuracy: fraction of cases where refusal decision matches ground truth.

    Both sequences must be the same length.
    Returns 0.0 when both sequences are empty (no data to evaluate).
    """
    if len(refused) != len(should_refuse):
        msg = "refused and should_refuse must have the same length"
        raise ValueError(msg)
    if not refused:
        return 0.0
    correct = sum(
        1 for r, s in zip(refused, should_refuse) if bool(r) == bool(s)
    )
    return _safe_div(correct, len(refused))


# ---------------------------------------------------------------------------
# Conflict detection metrics
# ---------------------------------------------------------------------------

def conflict_detection_f1(
    detected: Sequence[bool],
    actual: Sequence[bool],
) -> float:
    """F1 score for binary conflict detection.

    Treats each position as a binary classification: True = conflict detected.
    Returns 0.0 when both sequences are empty.
    """
    if len(detected) != len(actual):
        msg = "detected and actual must have the same length"
        raise ValueError(msg)
    if not detected:
        return 0.0
    tp = sum(1 for d, a in zip(detected, actual) if d and a)
    fp = sum(1 for d, a in zip(detected, actual) if d and not a)
    fn = sum(1 for d, a in zip(detected, actual) if not d and a)
    precision = _safe_div(tp, tp + fp)
    recall = _safe_div(tp, tp + fn)
    if precision + recall == 0:
        return 0.0
    return 2.0 * precision * recall / (precision + recall)


# ---------------------------------------------------------------------------
# Stale fact metrics
# ---------------------------------------------------------------------------

def stale_fact_rate(
    facts: Sequence[dict[str, Any]],
    *,
    current_keys: set[str] | None = None,
    max_age_seconds: float | None = None,
    reference_time: float | None = None,
) -> float:
    """Fraction of facts that are stale.

    A fact is considered stale if:
      - Its (subject, key) pair is no longer in current_keys (when provided), OR
      - Its age exceeds max_age_seconds (when provided).

    Each fact dict should contain at least:
      - "subject": str
      - "key": str
      - "timestamp": float (epoch seconds)

    Returns 0.0 when facts is empty.
    """
    if not facts:
        return 0.0
    ck = _as_set(current_keys) if current_keys is not None else None
    stale_count = 0
    for fact in facts:
        is_stale = False
        if ck is not None:
            composite = f"{fact.get('subject', '')}:{fact.get('key', '')}"
            if composite not in ck:
                is_stale = True
        if not is_stale and max_age_seconds is not None and reference_time is not None:
            ts = fact.get("timestamp")
            if ts is not None:
                age = reference_time - float(ts)
                if age > max_age_seconds:
                    is_stale = True
        if is_stale:
            stale_count += 1
    return _safe_div(stale_count, len(facts))


# ---------------------------------------------------------------------------
# Aggregate evaluation report
# ---------------------------------------------------------------------------

def evaluate(
    *,
    relevant_sets: list[Sequence[Any]] | None = None,
    retrieved_sets: list[Sequence[Any]] | None = None,
    k: int = 10,
    cited_sets: list[Sequence[Any]] | None = None,
    valid_sets: list[Sequence[Any]] | None = None,
    predicted_answers: list[Sequence[str]] | None = None,
    expected_answers: list[Sequence[str]] | None = None,
    refused: list[bool] | None = None,
    should_refuse: list[bool] | None = None,
    conflict_detected: list[bool] | None = None,
    conflict_actual: list[bool] | None = None,
    facts: list[dict[str, Any]] | None = None,
    current_keys: set[str] | None = None,
    max_age_seconds: float | None = None,
    reference_time: float | None = None,
) -> dict[str, float]:
    """Compute a comprehensive evaluation report.

    Each parameter is optional. Only metrics whose inputs are provided are computed.
    Returns a dict mapping metric names to their values.
    """
    report: dict[str, float] = {}

    if relevant_sets is not None and retrieved_sets is not None:
        if len(relevant_sets) != len(retrieved_sets):
            msg = "relevant_sets and retrieved_sets must have the same length"
            raise ValueError(msg)
        r_at_k: list[float] = []
        p_at_k: list[float] = []
        mrr_scores: list[float] = []
        hr_at_k: list[float] = []
        for rel, ret in zip(relevant_sets, retrieved_sets):
            r_at_k.append(recall_at_k(rel, ret, k))
            p_at_k.append(precision_at_k(rel, ret, k))
            mrr_scores.append(mrr(rel, ret))
            hr_at_k.append(hit_rate_at_k(rel, ret, k))
        if r_at_k:
            report["recall_at_k"] = sum(r_at_k) / len(r_at_k)
            report["precision_at_k"] = sum(p_at_k) / len(p_at_k)
            report["mrr"] = sum(mrr_scores) / len(mrr_scores)
            report["hit_rate_at_k"] = sum(hr_at_k) / len(hr_at_k)

    if cited_sets is not None and valid_sets is not None:
        if len(cited_sets) != len(valid_sets):
            msg = "cited_sets and valid_sets must have the same length"
            raise ValueError(msg)
        cp: list[float] = []
        cr: list[float] = []
        for c, v in zip(cited_sets, valid_sets):
            cp.append(citation_precision(c, v))
            cr.append(citation_recall(c, v))
        if cp:
            report["citation_precision"] = sum(cp) / len(cp)
            report["citation_recall"] = sum(cr) / len(cr)

    if predicted_answers is not None and expected_answers is not None:
        if len(predicted_answers) != len(expected_answers):
            msg = "predicted_answers and expected_answers must have the same length"
            raise ValueError(msg)
        acc: list[float] = []
        for pred, exp in zip(predicted_answers, expected_answers):
            acc.append(answer_accuracy(pred, exp))
        if acc:
            report["answer_accuracy"] = sum(acc) / len(acc)

    if refused is not None and should_refuse is not None:
        report["refusal_accuracy"] = refusal_accuracy(refused, should_refuse)

    if conflict_detected is not None and conflict_actual is not None:
        report["conflict_detection_f1"] = conflict_detection_f1(
            conflict_detected, conflict_actual
        )

    if facts is not None:
        report["stale_fact_rate"] = stale_fact_rate(
            facts,
            current_keys=current_keys,
            max_age_seconds=max_age_seconds,
            reference_time=reference_time,
        )

    return report
