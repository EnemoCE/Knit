# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 4: deterministic conflict analysis over the live facts of one book.

A *conflict* is a ``(subject, key)`` group in which at least two **different**
values are live, where "live" means the fact row is not retracted and cites a
``(source, version)`` that is still current in this book — the exact liveness
rule used by ``knit.facts.Facts.list_facts`` and the lifecycle states of
stage 3. Retracted rows and rows citing aged versions never take part in a
conflict, so retracting a disputed value or replacing a source version
silences the conflict without deleting anything.

Nothing here mutates the database and nothing is ever resolved implicitly:
an explicit decision (``research.Book.resolve`` with a chosen winner) is the
only way a conflict becomes ``resolved``, and the decision's winner and reason
are reported verbatim.

Classification
-------------
Every conflict group is classified by the shape of its values:

``numeric``
    every distinct value parses as a finite float;
``temporal``
    every distinct value parses as an ISO-8601 date (checked only when the
    values are not numeric, e.g. ``"20240101"`` counts as numeric);
``textual``
    anything else, including groups that mix numbers and words.

Severity
--------
Severity measures how much disagreement there is, as a deterministic count::

    points = (n_values - 1) + (n_sources - 1)

with ``1 <= points`` for every real conflict (at least two values). ``low``
covers ``points <= 1`` (two values from a single source), ``medium`` covers
``points == 2`` (e.g. two values from two sources) and ``high`` covers
``points >= 3``.

Public interface
---------------
classify(values) -> str
    Kind of a non-empty sequence of values: ``"numeric"``, ``"temporal"`` or
    ``"textual"``. Pure; raises ``ValueError`` on malformed input.
severity(n_values, n_sources) -> str
    Severity label for a disagreement shape. Pure; validates its arguments.
Conflict
    Frozen dataclass describing one conflicting group; :meth:`to_dict` yields
    a JSON-serialisable plain dict.
ConflictAnalyzer(memory)
    Read-only conflict view scoped to ``memory.book``.
analyze() -> dict
    Every conflicting group keyed by ``(subject, key)``, sorted.
report(subject, key) -> Conflict | None
    One group's conflict, or ``None`` when the group does not conflict.
open_conflicts() -> list
    Unresolved conflicts only, ordered by ``(subject, key)``.
summary() -> dict
    Group counts per kind and severity, plus open/resolved totals.
"""
from __future__ import annotations

import math
from .research import policy
from collections.abc import Sequence as _ABCSequence
from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional, Sequence, Tuple

from .memory import Memory

__all__ = [
    "CONFLICT_KINDS",
    "SEVERITIES",
    "classify",
    "severity",
    "Conflict",
    "ConflictAnalyzer",
]

#: Every conflict kind recognised by :func:`classify`, in check order.
CONFLICT_KINDS = ("numeric", "temporal", "textual")
#: Every severity label produced by :func:`severity`, lowest first.
SEVERITIES = ("low", "medium", "high")


def _require_count(field: str, number: object) -> int:
    """Return ``number`` when it is a positive int (bool rejected)."""
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise ValueError(field + " must be a positive integer")
    return number


def classify(values: Sequence[str]) -> str:
    """Return the conflict kind of a non-empty sequence of distinct values.

    ``"numeric"`` when every value parses as a finite float (``inf``/``nan``
    do not qualify), ``"temporal"`` when every value parses as an ISO-8601
    date, and ``"textual"`` otherwise (including mixed groups). Numeric is
    checked first, so a value such as ``"20240101"`` — parseable as both a
    float and a date — makes the whole group numeric. Raises ``ValueError``
    when ``values`` is not a non-empty sequence of strings.
    """
    if isinstance(values, (str, bytes)) or not isinstance(values, _ABCSequence):
        raise ValueError("values must be a non-empty sequence of strings")
    if len(values) == 0:
        raise ValueError("values must be a non-empty sequence of strings")
    for value in values:
        if not isinstance(value, str):
            raise ValueError("values must be a non-empty sequence of strings")
    numeric = True
    temporal = True
    for value in values:
        try:
            number = float(value)
            if math.isnan(number) or math.isinf(number):
                numeric = False
        except ValueError:
            numeric = False
        try:
            date.fromisoformat(value)
        except ValueError:
            temporal = False
        if not numeric and not temporal:
            return "textual"
    if numeric:
        return "numeric"
    return "temporal"


def severity(n_values: int, n_sources: int) -> str:
    """Return the severity label of a disagreement shape.

    ``points = (n_values - 1) + (n_sources - 1)``; ``points <= 1`` is
    ``"low"``, ``points == 2`` is ``"medium"`` and ``points >= 3`` is
    ``"high"``. Raises ``ValueError`` unless both arguments are positive
    integers (bool rejected).
    """
    _require_count("n_values", n_values)
    _require_count("n_sources", n_sources)
    points = (n_values - 1) + (n_sources - 1)
    if points <= 1:
        return "low"
    if points == 2:
        return "medium"
    return "high"


@dataclass(frozen=True)
class Conflict:
    """One conflicting ``(subject, key)`` group, as reported by the analyzer.

    ``values`` and ``sources`` are sorted tuples; ``row_ids`` lists the live
    fact ids of the group ordered by id. ``resolved`` is True only when the
    book holds an explicit decision for the group, in which case ``winner``
    is the decided fact id and ``reason`` the decision's reason string.
    """

    subject: str
    key: str
    values: Tuple[str, ...]
    sources: Tuple[str, ...]
    n_values: int
    n_sources: int
    kind: str
    severity: str
    resolved: bool
    winner: Optional[int]
    reason: str
    row_ids: Tuple[int, ...]

    def to_dict(self) -> dict:
        """Return a JSON-serialisable plain dict of this conflict."""
        return {
            "subject": self.subject,
            "key": self.key,
            "values": list(self.values),
            "sources": list(self.sources),
            "n_values": self.n_values,
            "n_sources": self.n_sources,
            "kind": self.kind,
            "severity": self.severity,
            "resolved": self.resolved,
            "winner": self.winner,
            "reason": self.reason,
            "row_ids": list(self.row_ids),
        }


class ConflictAnalyzer:
    """Read-only conflict view over the facts of one Memory book.

    All queries are scoped to ``memory.book``, so two books sharing one SQLite
    file never see each other's facts or decisions. Every view is recomputed
    from the current database contents on each call: retractions, new source
    versions and decisions change the answer immediately.
    """

    def __init__(self, memory: Memory) -> None:
        self.memory = memory
        self.book = memory.book
        # Share the Memory connection: facts and decisions live in the very
        # same database file as the sources.
        self.db = memory.db

    @staticmethod
    def _require_text(field: str, text: object) -> None:
        """Raise ``ValueError`` unless ``text`` is a non-empty string.

        Mirrors ``knit.facts.Facts._require_text`` so the error messages stay
        consistent across the facts layer.
        """
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty " + field)

    def _current_versions(self) -> set:
        """The ``(source, version)`` pairs that are current in this book.

        Mirrors ``knit.facts.Facts._current_versions``: only the newest
        version of each source counts as current.
        """
        return {(name, version) for name, version, _body in
                self.memory.current()}

    def _live_rows(self) -> List[dict]:
        """Every live fact row of this book as dicts, ordered by ``id``.

        A row is live when it is not retracted and cites a current
        ``(source, version)`` — the liveness rule of
        ``knit.facts.Facts.list_facts``.
        """
        current = self._current_versions()
        rows = []
        cur = self.db.execute(
            "SELECT id,book,subject,key,value,source,version,line,"
            "retracted_utc FROM facts WHERE book=? ORDER BY id", (self.book,))
        columns = [column[0] for column in cur.description]
        for row in cur.fetchall():
            item = dict(zip(columns, row))
            if (item["retracted_utc"] is None
                    and (item["source"], item["version"]) in current):
                rows.append(item)
        return rows

    def _decisions(self) -> Dict[Tuple[str, str], Tuple[int, str]]:
        return policy(self.memory)[0]

    def analyze(self) -> dict:
        """Every conflicting group of this book, keyed by ``(subject, key)``.

        A group conflicts when at least two **different** values are live
        (not retracted, current version); retracted and stale rows never take
        part. The returned dict is inserted in sorted ``(subject, key)`` order
        and maps each group to a :class:`Conflict`. Resolved groups are
        included with ``resolved=True``; use :meth:`open_conflicts` for the
        unresolved ones only.
        """
        decisions = self._decisions()
        groups: Dict[Tuple[str, str], List[dict]] = {}
        for row in self._live_rows():
            groups.setdefault((row["subject"], row["key"]), []).append(row)
        result: dict = {}
        for pair in sorted(groups):
            rows = groups[pair]
            values = sorted({row["value"] for row in rows})
            if len(values) < 2:
                continue
            sources = sorted({row["source"] for row in rows})
            winner, reason = decisions.get(pair, (None, ""))
            result[pair] = Conflict(
                subject=pair[0],
                key=pair[1],
                values=tuple(values),
                sources=tuple(sources),
                n_values=len(values),
                n_sources=len(sources),
                kind=classify(values),
                severity=severity(len(values), len(sources)),
                resolved=winner is not None,
                winner=winner,
                reason=reason,
                row_ids=tuple(sorted(row["id"] for row in rows)),
            )
        return result

    def report(self, subject: str, key: str) -> Optional[Conflict]:
        """The conflict of one ``(subject, key)`` group, or ``None``.

        Returns ``None`` when the group does not exist in this book or carries
        no conflict (one live value, or every disagreement retracted or stale).
        Raises ``ValueError`` on an empty subject or key, mirroring
        ``knit.facts.Facts``.
        """
        self._require_text("subject", subject)
        self._require_text("key", key)
        return self.analyze().get((subject, key))

    def open_conflicts(self) -> List[Conflict]:
        """Unresolved conflicts of this book, ordered by ``(subject, key)``.

        A conflict is resolved only by an explicit decision recorded through
        ``research.Book.resolve`` with a chosen winner; nothing here resolves
        implicitly.
        """
        return [conflict for pair, conflict in sorted(self.analyze().items())
                if not conflict.resolved]

    def summary(self) -> dict:
        """Counts over every conflicting group of this book.

        Always returns ``groups`` (total conflicting groups), ``open`` and
        ``resolved`` totals plus ``by_kind`` and ``by_severity`` mappings that
        carry every kind and severity as a key (``0`` when absent), in
        :data:`CONFLICT_KINDS` and :data:`SEVERITIES` order.
        """
        conflicts = list(self.analyze().values())
        by_kind = {kind: 0 for kind in CONFLICT_KINDS}
        by_severity = {level: 0 for level in SEVERITIES}
        for conflict in conflicts:
            by_kind[conflict.kind] += 1
            by_severity[conflict.severity] += 1
        return {
            "groups": len(conflicts),
            "open": sum(1 for c in conflicts if not c.resolved),
            "resolved": sum(1 for c in conflicts if c.resolved),
            "by_kind": by_kind,
            "by_severity": by_severity,
        }