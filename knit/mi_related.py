# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 12: BM25 + provenance-graph retrieval of related claims.

``related(book, question, limit)`` answers *which active claims are linked
to this question*: it retrieves the claim slots whose current evidence
matches the question (BM25 over one label per slot), expands them by exactly
one hop along the provenance links (shared subject, shared key, shared
evidence line), and reports every claim with its explanation — how it was
reached, its conflict status and the exact source citations behind it.

Design rules
------------
* Only current evidence is ever retrieved: ``Book.groups()`` supplies the
  live rows (verified, not retracted, newest version per source) and
  ``knit.research.policy`` decides which of them are excluded — retracted
  facts and the losing rows of a conflict whose winner was chosen. Blocked
  rows are never reported, so a slot whose rows are all blocked (an
  unresolved conflict) contributes nothing at all.
* Seeds come from ``knit.ranking.rank``: one label per live slot
  (subject + key + sorted distinct values) is ranked against the question.
  An empty, whitespace-only or no-overlap question yields an empty result.
* Expansion is exactly one hop: a claim is reported as an expansion (depth
  1) when it shares its subject, its key or one evidence line
  ``(source, version, line)`` with a seed and is not itself a BM25 seed.
  The first link found wins in a deterministic order: seeds in BM25 order,
  slots sorted by ``(subject, key)``, link types tried in the order
  ``shared-subject``, ``shared-key``, ``shared-evidence``.
* Results are ordered seeds first (BM25 order), then expansions (discovery
  order), and truncated to ``limit``. Claim identity is ``(subject, key,
  value)``, so duplicate claims are filtered even when the underlying
  slots differ.
* The view is read-only: it never writes to the database, never mutates
  the book and never raises statuses; source content stays untrusted data —
  quotes are copied verbatim and never interpreted.
* Invalid arguments are rejected explicitly: a non-``Book`` or a non-``str``
  question raises ``TypeError``; a ``limit`` that is not a positive integer
  (booleans rejected) raises ``ValueError``.
"""
from typing import Any, Dict, List, Optional, Set, Tuple

from .ranking import rank
from .research import Book, policy

__all__ = ["related"]

#: A claim slot identity ``(subject, key)``, as produced by ``groups()``.
_Slot = Tuple[str, str]

#: An evidence line identity ``(source, version, line)``.
_Line = Tuple[str, int, int]


def _label(subject: str, key: str, values: List[str]) -> str:
    """The single BM25 label of one claim slot.

    The label is the subject, the key and the sorted distinct current
    values, joined by spaces; ``ranking.tokenize`` splits it into
    casefolded tokens, so any overlap with the question tokens retrieves
    the slot.
    """
    return " ".join([subject, key] + sorted(set(values)))


def _line_of(row: dict) -> _Line:
    """The ``(source, version, line)`` identity of a fact row."""
    return (row["source"], row["version"], row["line"])


def _link_type(slot: _Slot, seed: _Slot, seed_lines: Set[_Line],
               live: Dict[_Slot, List[dict]]) -> Optional[str]:
    """The first expansion link between ``slot`` and ``seed``, or ``None``.

    Link types are tried in a fixed priority order so the answer is
    deterministic: ``shared-subject``, then ``shared-key``, then
    ``shared-evidence`` (the two slots cite the very same source line).
    Only surviving (non-blocked) evidence lines count.
    """
    if slot[0] == seed[0]:
        return "shared-subject"
    if slot[1] == seed[1]:
        return "shared-key"
    for row in live[slot]:
        if _line_of(row) in seed_lines:
            return "shared-evidence"
    return None


def related(book: Book, question: str, limit: int = 5) -> List[dict]:
    """Retrieve the active claims linked to a question.

    Args:
        book: the :class:`~knit.research.Book` whose current evidence is
            searched. Only verified, non-retracted, newest-version rows of
            this book are visible; other books sharing the same database
            file never leak in.
        question: the free-form question. It is tokenised with
            :func:`~knit.ranking.tokenize` and matched BM25-style against
            one label per claim slot (subject + key + values). An empty,
            whitespace-only or no-overlap question simply yields ``[]``.
        limit: maximum number of reported claims. Must be a positive
            integer; booleans are rejected.

    Returns:
        A deterministic list of claim dicts ordered seeds first (BM25
        order), then one-hop expansions (discovery order), truncated to
        ``limit``. Every dict has the keys ``subject``, ``key``, ``value``,
        ``status`` (``"supported"`` or ``"resolved"``), ``reason`` (the
        decision reason for resolved conflicts, ``""`` otherwise), ``depth``
        (``0`` for a seed, ``1`` for an expansion), ``via`` (``None`` for a
        seed, otherwise ``{"type", "seed"}`` describing the link that
        reached the claim) and ``evidence`` (one entry per surviving fact
        row: ``{"source", "version", "line", "quote", "date",
        "confidence"}``, quotes verbatim from the cited source line).

    Raises:
        TypeError: when ``book`` is not a :class:`~knit.research.Book` or
            ``question`` is not a string.
        ValueError: when ``limit`` is not a positive integer.
    """
    if not isinstance(book, Book):
        raise TypeError("related requires a Book")
    if not isinstance(question, str):
        raise TypeError("question must be a str")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("invalid limit")

    decisions, blocked = policy(book.mem)
    groups = book.groups()

    # Current evidence per slot, minus every blocked source line: an
    # unresolved conflict has all of its rows blocked and drops out
    # entirely, a resolved conflict keeps only the winning row.
    live: Dict[_Slot, List[dict]] = {}
    for slot in sorted(groups):
        rows = [row for row in groups[slot] if _line_of(row) not in blocked]
        if rows:
            live[slot] = rows

    # BM25 seeds: one label per live slot, ranked against the question.
    slots = sorted(live)
    labels = [_label(" ".join(book.variants(slot[0])), slot[1],
                     [row["value"] for row in live[slot]])
              for slot in slots]
    seeds = [slots[index] for index in rank(question, labels)]
    seed_set = set(seeds)

    # One hop of expansion: for every seed in BM25 order, every slot in
    # (subject, key) order; the first link found per candidate wins.
    via: Dict[_Slot, Dict[str, Any]] = {}
    for seed in seeds:
        seed_lines = {_line_of(row) for row in live[seed]}
        for slot in slots:
            if slot in seed_set or slot in via:
                continue
            link = _link_type(slot, seed, seed_lines, live)
            if link is not None:
                via[slot] = {"type": link,
                            "seed": [seed[0], seed[1]]}

    # Verbatim quotes, cached per source through the public history API.
    bodies: Dict[str, Dict[int, str]] = {}

    def quote_of(source: str, version: int, line: int) -> str:
        versions = bodies.get(source)
        if versions is None:
            versions = {ver: body for ver, body in book.mem.history(source)}
            bodies[source] = versions
        return versions[version].splitlines()[line - 1]

    def item(slot: _Slot, depth: int, link: Optional[dict]) -> dict:
        rows = live[slot]
        # ``policy`` guarantees a uniform value per surviving slot: an
        # unresolved conflict is blocked entirely, a decided one keeps
        # only its winner, a supported slot carries one value throughout.
        decision = decisions.get(slot)
        return {
            "subject": slot[0],
            "key": slot[1],
            "value": rows[0]["value"],
            "status": "resolved" if decision else "supported",
            "reason": decision[1] if decision else "",
            "depth": depth,
            "via": link,
            "evidence": [{
                "source": row["source"],
                "version": row["version"],
                "line": row["line"],
                "quote": quote_of(row["source"], row["version"], row["line"]),
                "date": row["date"],
                "confidence": row["confidence"],
            } for row in rows],
        }

    # Seeds first in BM25 order, then expansions in discovery order;
    # claim identity (subject, key, value) is deduplicated throughout.
    results: List[dict] = []
    seen: Set[Tuple[str, str, str]] = set()
    for slot in seeds:
        identity = (slot[0], slot[1], live[slot][0]["value"])
        if identity in seen:
            continue
        seen.add(identity)
        results.append(item(slot, 0, None))
        if len(results) >= limit:
            return results
    for slot, link in via.items():
        identity = (slot[0], slot[1], live[slot][0]["value"])
        if identity in seen:
            continue
        seen.add(identity)
        results.append(item(slot, 1, link))
        if len(results) >= limit:
            break
    return results