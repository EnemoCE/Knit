# SPDX-License-Identifier: AGPL-3.0-only
"""Validate free-response exams against source texts, retaining verbatim evidence."""
from knit.report.markup import fragment
from .questions import ABSENT

KINDS = {"detail", "link", "update", "time", "dispute", "absent"}


def validate(q, sources):
    """Return a clean copy. Never replace the prompt's originals in-place."""
    if q["kind"] not in KINDS or "options" in q:
        raise ValueError("kind/options")
    for field in ("id", "question", "answer", "wrong_if"):
        if not isinstance(q[field], str) or field != "wrong_if" and not q[field].strip():
            raise ValueError(field)
    points, evidence = q["key_points"], q["sources"]
    if q["kind"] == "absent":
        if q["answer"] != ABSENT or points != [] or evidence != []:
            raise ValueError("absent")
    elif not isinstance(points, list) or not 1 <= len(points) <= 3 or not all(
            isinstance(p, str) and p.strip() for p in points):
        raise ValueError("key_points")
    elif not isinstance(evidence, list) or not evidence or q["answer"] == ABSENT:
        raise ValueError("evidence")
    exact = []
    for item in evidence:
        ref, quote = item["ref"], item["quote"]
        if ref not in sources or not isinstance(quote, str) or not 5 <= len(quote.split()) <= 40:
            raise ValueError("quote")
        try:
            canonical = fragment(ref, sources[ref], quote)
        except ValueError:
            raise ValueError("quote") from None
        exact.append(dict(ref=ref, quote=canonical.text))
    if q["kind"] == "link" and len({item["ref"] for item in exact}) < 2:
        raise ValueError("link")
    return dict(id=q["id"], kind=q["kind"], question=q["question"], answer=q["answer"],
                key_points=points, wrong_if=q["wrong_if"], sources=exact)
