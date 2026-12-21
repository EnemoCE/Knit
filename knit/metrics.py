# SPDX-License-Identifier: AGPL-3.0-only
"""Scoring of playback rows against the evaluator-only gold reference."""

CITATION_FIELDS = ("source", "version", "line", "quote")


def score(rows, expected):
    """Score ``knit.scenarios.play`` results against the gold reference.

    ``rows`` are the dicts produced by ``play``; ``expected`` is the gold
    reference: one dict per step carrying the required ``status`` plus any of
    ``source``, ``version``, ``line``, ``quote``. Gold data is evaluator-only
    and must never be exposed to the agent.

    Steps are compared positionally: a missing row and a surplus row are both
    errors and both widen ``total``. A step passes when its ``status`` equals
    the gold ``status``; every optional field present in the gold entry must
    match inside one single citation of that step (fields never mix across
    citations, so a split reference always fails).

    Returns dict(passed=..., total=..., accuracy=...), where ``accuracy`` is
    ``passed / total`` or ``None`` when there is nothing to score.
    """
    rows = list(rows)
    gold = list(expected)
    total = max(len(rows), len(gold))
    passed = sum(1 for index in range(total)
                 if index < len(rows) and index < len(gold)
                 and _step_matches(rows[index], gold[index]))
    return dict(passed=passed, total=total,
                accuracy=None if total == 0 else passed / total)


def _step_matches(row, ref):
    """True when the row satisfies the gold entry, citation fields included."""
    if not isinstance(row, dict) or not isinstance(ref, dict):
        return False
    status = ref.get("status")
    if not isinstance(status, str) or not status.strip() or row.get("status") != status:
        return False
    if "added_version" in ref:
        version = row.get("version")
        if type(version) is not int or version != ref["added_version"]:
            return False
    for field in ("answer_status", "answer", "citations"):
        if field in ref and row.get(field) != ref[field]:
            return False
    if ref.get("answer_status") == "insufficient_evidence" and row.get("citations") != []:
        return False
    fields = {key: ref[key] for key in CITATION_FIELDS if key in ref}
    if not fields:
        return True
    citations = row.get("citations")
    if not isinstance(citations, list):
        return False
    if ref.get("answer_status") == "found":
        citations = [hit for hit in citations if isinstance(hit, dict)
                     and hit.get("quote") == row.get("answer")]
    return any(all(hit.get(key) == value for key, value in fields.items())
               for hit in citations if isinstance(hit, dict))
