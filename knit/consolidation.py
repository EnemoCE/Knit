# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 6: consolidation proposals over the live facts of one book.

Where conflict analysis (stage 4) asks *where sources disagree*, consolidation
asks *where knowledge can be merged*: values that are already corroborated by
several independent sources, and values that are near-duplicates of each other.
Like every other view in this layer it is strictly read-only — nothing here
mutates the database — and conflicts are never resolved implicitly: stage 4 and
``research.Book.resolve`` remain the only way a conflict becomes resolved.

Liveness
--------
A fact row takes part in consolidation only when it is *live*: not retracted
and citing a ``(source, version)`` that is still current in this book — the
exact liveness rule of ``knit.facts.Facts.list_facts`` and of the stage 4
analyzer. Retracted rows and rows citing aged versions never appear in a
proposal; they stay in the audit trail (``include_history=True``).

Proposal kinds
-------------
``corroborate``
    One literal value of a ``(subject, key)`` group is confirmed by two or
    more *distinct sources*. The proposal records the agreeing fact ids and
    sources so a higher layer can aggregate confidence; nothing is suggested
    for deletion and ``keep_id`` is ``None``.
``dedupe``
    Two or more *different literal values* of one group that become identical
    after :func:`normalize` (case folding plus whitespace collapsing), for
    example ``"Ёлка"`` and ``"ёлка "``. The proposal names the row to keep
    (``keep_id``): the literal value backed by the most distinct sources,
    ties broken by the smallest fact id. Applying a proposal — retracting the
    losers with ``Facts.retract`` — stays an explicit caller decision.

Public interface
---------------
CONSOLIDATION_KINDS
    The two proposal kinds, in reporting order.
normalize(value) -> str
    The pure duplicate-detection normalisation: case folding plus whitespace
    collapsing. Raises ``ValueError`` on a non-string.
Proposal
    Frozen dataclass describing one proposal; :meth:`to_dict` yields a
    JSON-serialisable plain dict.
Consolidator
    Read-only consolidation view over the facts of one Memory book. Methods
    ``corroborations``, ``duplicates``, ``proposals``, ``report`` and
    ``summary`` recompute everything from the current database contents on
    each call, so retractions, new source versions and new facts change the
    answer immediately. All queries are scoped to ``memory.book``.
"""
import sqlite3
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

__all__ = [
    "CONSOLIDATION_KINDS",
    "normalize",
    "Proposal",
    "Consolidator",
]

#: The proposal kinds, in reporting order.
CONSOLIDATION_KINDS = ("corroborate", "dedupe")


def normalize(value: str) -> str:
    """Return the duplicate-detection form of ``value``.

    Normalisation case-folds the value and collapses every run of whitespace
    (spaces, tabs, newlines) to a single space, with the ends stripped:
    ``"  ЁЛКА\\t42 "`` and ``"ёлка 42"`` normalise to the same string. Pure;
    raises ``ValueError`` when ``value`` is not a string.
    """
    if not isinstance(value, str):
        raise ValueError("value must be a string")
    return " ".join(value.casefold().split())


@dataclass(frozen=True)
class Proposal:
    """One consolidation proposal, as produced by :class:`Consolidator`.

    ``values`` lists the distinct literal values involved, sorted; ``fact_ids``
    the live fact ids involved, sorted by id; ``sources`` the distinct source
    names, sorted. ``keep_id`` names the fact to keep for a ``dedupe``
    proposal and is ``None`` for a ``corroborate`` proposal (corroboration
    suggests deleting nothing). ``reason`` is a fixed, deterministic string
    per kind.
    """

    kind: str
    subject: str
    key: str
    values: Tuple[str, ...]
    fact_ids: Tuple[int, ...]
    sources: Tuple[str, ...]
    keep_id: Optional[int]
    reason: str

    def to_dict(self) -> dict:
        """Return a JSON-serialisable plain dict of this proposal."""
        return {
            "kind": self.kind,
            "subject": self.subject,
            "key": self.key,
            "values": list(self.values),
            "fact_ids": list(self.fact_ids),
            "sources": list(self.sources),
            "keep_id": self.keep_id,
            "reason": self.reason,
        }


class Consolidator:
    """Read-only consolidation view over the facts of one Memory book.

    All queries are scoped to ``memory.book``, so two books sharing one SQLite
    file never see each other's facts. Every view is recomputed from the
    current database contents on each call: retractions, new source versions
    and new facts change the answer immediately, and nothing here ever mutates
    the database.
    """

    def __init__(self, memory) -> None:
        self.memory = memory
        self.book = memory.book
        # Share the Memory connection: the facts live in the very same
        # database file as the sources.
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
        ``knit.facts.Facts.list_facts``. A book that never created the
        ``facts`` table simply has no live rows.
        """
        current = self._current_versions()
        rows = []
        try:
            cur = self.db.execute(
                "SELECT id,book,subject,key,value,source,version,line,"
                "retracted_utc FROM facts WHERE book=? ORDER BY id",
                (self.book,))
        except sqlite3.OperationalError:
            return []
        columns = [column[0] for column in cur.description]
        for row in cur.fetchall():
            item = dict(zip(columns, row))
            if (item["retracted_utc"] is None
                    and (item["source"], item["version"]) in current):
                rows.append(item)
        return rows

    def _sorted_groups(self) -> List[Tuple[Tuple[str, str], List[dict]]]:
        """Live rows grouped by ``(subject, key)``, groups in sorted order.

        Each group is the list of its live rows ordered by fact id. Groups are
        keyed by the exact ``(subject, key)`` pair, so values of different
        keys are never merged into one proposal.
        """
        groups: Dict[Tuple[str, str], List[dict]] = {}
        for row in self._live_rows():
            groups.setdefault((row["subject"], row["key"]), []).append(row)
        return [(pair, groups[pair]) for pair in sorted(groups)]

    @staticmethod
    def _keep_id(rows: List[dict]) -> int:
        """Deterministically name the keeper row of a duplicate cluster.

        The keeper is the row whose literal value is backed by the most
        distinct sources within the cluster; ties are broken by the smallest
        fact id. Rows arrive ordered by id, so the result is unique.
        """
        support: Dict[str, set] = {}
        for row in rows:
            support.setdefault(row["value"], set()).add(row["source"])
        keeper = min(rows, key=lambda row: (-len(support[row["value"]]),
                                            row["id"]))
        return keeper["id"]

    def corroborations(self) -> List[Proposal]:
        """Corroboration proposals of this book, ordered by ``(subject, key)``.

        A proposal exists for every literal value of every group that two or
        more *distinct sources* confirm. Two rows from the same source (for
        example two lines of one document) are one source, not corroboration;
        conflicting values of one group are stage 4's business and never turn
        into a corroboration proposal.
        """
        proposals = []
        for (subject, key), rows in self._sorted_groups():
            by_value: Dict[str, List[dict]] = {}
            for row in rows:
                by_value.setdefault(row["value"], []).append(row)
            for value in sorted(by_value):
                members = by_value[value]
                sources = sorted({row["source"] for row in members})
                if len(sources) < 2:
                    continue
                proposals.append(Proposal(
                    kind="corroborate",
                    subject=subject,
                    key=key,
                    values=(value,),
                    fact_ids=tuple(sorted(row["id"] for row in members)),
                    sources=tuple(sources),
                    keep_id=None,
                    reason="%d independent sources agree" % len(sources),
                ))
        return proposals

    def duplicates(self) -> List[Proposal]:
        """Deduplication proposals of this book, ordered by ``(subject, key)``.

        A proposal exists for every ``(subject, key)`` group whose live values
        contain two or more *different literal values* that become identical
        after :func:`normalize` — that is, values differing only in case or
        whitespace. Truly different values (``"42"`` versus ``"43"``) are a
        conflict, not a duplicate, and produce no proposal here.
        """
        proposals = []
        for (subject, key), rows in self._sorted_groups():
            clusters: Dict[str, List[dict]] = {}
            for row in rows:
                clusters.setdefault(normalize(row["value"]), []).append(row)
            for canonical in sorted(clusters):
                members = clusters[canonical]
                literals = sorted({row["value"] for row in members})
                if len(literals) < 2:
                    continue
                proposals.append(Proposal(
                    kind="dedupe",
                    subject=subject,
                    key=key,
                    values=tuple(literals),
                    fact_ids=tuple(sorted(row["id"] for row in members)),
                    sources=tuple(sorted({row["source"] for row in members})),
                    keep_id=self._keep_id(members),
                    reason="values differ only in case or whitespace",
                ))
        return proposals

    def proposals(self) -> List[Proposal]:
        """Every proposal of this book, ordered deterministically.

        The list is sorted by ``(subject, key, kind, values)``, so within one
        group ``corroborate`` proposals precede ``dedupe`` ones and the whole
        view is reproducible across calls and processes.
        """
        everything = self.corroborations() + self.duplicates()
        return sorted(everything,
                      key=lambda p: (p.subject, p.key, p.kind, p.values))

    def report(self, subject: str, key: str) -> List[Proposal]:
        """The proposals of one ``(subject, key)`` group, in proposal order.

        Returns an empty list when the group does not exist in this book or
        carries no consolidation opportunity. Raises ``ValueError`` on an
        empty subject or key, mirroring ``knit.facts.Facts``.
        """
        self._require_text("subject", subject)
        self._require_text("key", key)
        return [proposal for proposal in self.proposals()
                if proposal.subject == subject and proposal.key == key]

    def summary(self) -> dict:
        """Counts over the consolidation state of this book.

        Always returns ``groups`` (the ``(subject, key)`` groups holding at
        least one live fact), ``facts`` (the live fact rows considered),
        ``proposals`` (total) and ``by_kind`` carrying every kind of
        :data:`CONSOLIDATION_KINDS` as a key (``0`` when absent), in
        reporting order.
        """
        groups = self._sorted_groups()
        by_kind = {kind: 0 for kind in CONSOLIDATION_KINDS}
        proposals = self.proposals()
        for proposal in proposals:
            by_kind[proposal.kind] += 1
        return {
            "groups": len(groups),
            "facts": sum(len(rows) for _pair, rows in groups),
            "proposals": len(proposals),
            "by_kind": by_kind,
        }