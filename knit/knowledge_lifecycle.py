# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 3: knowledge lifecycle states for every fact row of one book.

The lifecycle answers a single question per fact row: *where does this piece of
knowledge stand right now?* It is a read-only view: nothing here mutates the
database, every state is recomputed from the current contents of ``facts``,
``sources`` and ``decisions`` on each call, so the view never goes stale.

Row states
----------
Every fact row gets exactly one state, decided by this precedence (the first
match wins):

``retracted``
    The row carries a retraction timestamp (``Facts.retract`` was called).
``stale``
    The row cites a ``(source, version)`` that is no longer current in this
    book: a newer version of that source exists, so the cited evidence aged.
``superseded``
    The row cites a current version, but its ``(subject, key)`` group has an
    explicit decision (``research.Book.resolve`` with a chosen winner) and this
    row is not the winner. Superseded knowledge is kept, never deleted.
``disputed``
    The row cites a current version and its group is in an unresolved
    contradiction: at least two different values are live (not retracted,
    current version) and no decision has picked a winner yet.
``active``
    The row cites a current version and its group is either consistent (one
    live value) or resolved with this row as the decided winner.

The group state ``unknown`` is not a row state: it describes a ``(subject,
key)`` group with no rows at all.

Group states
------------
The state of a whole ``(subject, key)`` group collapses its row states with the
precedence ``disputed > active > superseded > stale > retracted``: an
unresolved contradiction dominates, then live knowledge, then the degraded
states. A group with no rows is ``"unknown"`` — and only then.

Public interface
---------------
Lifecycle(memory, facts=None)
    Read-only lifecycle view scoped to ``memory.book``. When ``facts`` is
    given it must be a :class:`knit.facts.Facts` sharing the same memory.
states() -> dict[int, str]
    Lifecycle state of every fact row of the book, ordered by fact id.
state(fact_id) -> str
    State of one row; ``"unknown"`` when the id does not exist in this book.
group(subject, key) -> dict
    ``{"state": ..., "rows": [...], "counts": {...}}`` for one group.
group_states() -> dict
    Group state of every group, keyed by ``(subject, key)``, sorted.
summary() -> dict
    Row-state counts over the whole book (five row states, never ``unknown``).
"""
from __future__ import annotations

from .research import policy
from typing import Dict, List, Optional, Tuple

from .facts import Facts
from .memory import Memory

__all__ = ["STATES", "ROW_STATES", "GROUP_PRECEDENCE", "Lifecycle"]

#: Every lifecycle state recognised by this module.
STATES = ("active", "stale", "superseded", "retracted", "disputed", "unknown")
#: The states a single fact row can take (``unknown`` is group-only).
ROW_STATES = ("active", "stale", "superseded", "retracted", "disputed")
#: Precedence used when collapsing row states into one group state.
GROUP_PRECEDENCE = ("disputed", "active", "superseded", "stale", "retracted")


class Lifecycle:
    """Read-only lifecycle view over the facts of one Memory book.

    All queries are scoped to ``memory.book``, so two books sharing one SQLite
    file never see each other's rows, retractions or decisions.
    """

    def __init__(self, memory: Memory, facts: Optional[Facts] = None) -> None:
        self.memory = memory
        self.facts = facts if facts is not None else Facts(memory)
        self.book = memory.book
        # Share the Memory connection: the facts and decisions live in the very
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

    def _all_rows(self) -> List[dict]:
        """Every fact row of this book as dicts, ordered by ``id``."""
        cur = self.db.execute(
            "SELECT id,book,subject,key,value,source,version,line,recorded_utc,"
            "retracted_utc FROM facts WHERE book=? ORDER BY id", (self.book,))
        columns = [column[0] for column in cur.description]
        return [dict(zip(columns, row)) for row in cur.fetchall()]

    def _current_versions(self) -> set:
        """The ``(source, version)`` pairs that are current in this book.

        Mirrors ``knit.facts.Facts._current_versions``: only the newest
        version of each source counts as current.
        """
        return {(name, version) for name, version, _body in
                self.memory.current()}

    def _decision_winners(self) -> Dict[Tuple[str, str], int]:
        return {k: v[0] for k, v in policy(self.memory)[0].items()}

    @staticmethod
    def _row_state(row: dict, current: set,
                    winners: Dict[Tuple[str, str], int],
                    live_values: Dict[Tuple[str, str], set]) -> str:
        """Return the one lifecycle state of a single fact row.

        Precedence: ``retracted`` > ``stale`` > ``superseded`` > ``disputed``
        > ``active``. A retracted row citing an aged version is ``retracted``,
        not ``stale``; a decided loser citing an aged version is ``stale``,
        not ``superseded``.
        """
        if row["retracted_utc"] is not None:
            return "retracted"
        if (row["source"], row["version"]) not in current:
            return "stale"
        pair = (row["subject"], row["key"])
        winner = winners.get(pair)
        if winner is not None and row["id"] != winner:
            return "superseded"
        if winner is None and len(live_values.get(pair, ())) > 1:
            return "disputed"
        return "active"

    def states(self) -> Dict[int, str]:
        """Lifecycle state of every fact row of this book, ordered by ``id``.

        The result is recomputed from the current database contents on every
        call, so it always reflects retractions, new source versions and
        decisions made since the last call.
        """
        current = self._current_versions()
        winners = self._decision_winners()
        live_values: Dict[Tuple[str, str], set] = {}
        rows = self._all_rows()
        for row in rows:
            if (row["retracted_utc"] is None
                    and (row["source"], row["version"]) in current):
                live_values.setdefault(
                    (row["subject"], row["key"]), set()).add(row["value"])
        return {
            row["id"]: self._row_state(row, current, winners, live_values)
            for row in rows
        }

    def state(self, fact_id: int) -> str:
        """Lifecycle state of one fact row; ``"unknown"`` when it is missing.

        ``"unknown"`` here means the id does not exist in this book (including
        ids owned by other books sharing the same file). Raises ``ValueError``
        when ``fact_id`` is not a positive integer.
        """
        if not isinstance(fact_id, int) or isinstance(fact_id, bool) or fact_id < 1:
            raise ValueError("fact_id must be a positive integer")
        if self.db.execute(
                "SELECT id FROM facts WHERE id=? AND book=?",
                (fact_id, self.book)).fetchone() is None:
            return "unknown"
        return self.states()[fact_id]

    def group(self, subject: str, key: str) -> dict:
        """Lifecycle view of one ``(subject, key)`` group.

        Returns ``{"state": ..., "rows": [...], "counts": {...}}`` where
        ``state`` is the group state (``"unknown"`` when the group has no
        rows), ``rows`` lists every fact row of the group as a dict with keys
        ``id``, ``value``, ``source``, ``version``, ``line`` and ``state``
        ordered by ``id``, and ``counts`` maps each row state present in the
        group to its number of rows. Matching is exact: the facts layer stores
        subject and key as given by the caller. Raises ``ValueError`` on an
        empty subject or key, mirroring ``knit.facts.Facts``.
        """
        self._require_text("subject", subject)
        self._require_text("key", key)
        rows = self.facts.list_facts(subject, key, include_history=True)
        states = self.states()
        row_views = [
            {"id": row["id"], "value": row["value"], "source": row["source"],
             "version": row["version"], "line": row["line"],
             "state": states[row["id"]]}
            for row in rows
        ]
        counts: Dict[str, int] = {}
        for view in row_views:
            counts[view["state"]] = counts.get(view["state"], 0) + 1
        return {"state": self._group_state([v["state"] for v in row_views]),
                "rows": row_views, "counts": counts}

    @staticmethod
    def _group_state(row_states: List[str]) -> str:
        """Collapse row states into one group state.

        Precedence: ``disputed > active > superseded > stale > retracted``;
        ``"unknown"`` only when there are no rows at all.
        """
        if not row_states:
            return "unknown"
        present = set(row_states)
        for state in GROUP_PRECEDENCE:
            if state in present:
                return state
        return "unknown"  # pragma: no cover — unreachable for valid row states

    def group_states(self) -> Dict[Tuple[str, str], str]:
        """Group state of every ``(subject, key)`` group, keyed and sorted.

        Groups with no rows do not appear here; ask :meth:`group` for a
        specific pair to get the ``"unknown"`` group state.
        """
        rows = self._all_rows()
        states = self.states()
        by_pair: Dict[Tuple[str, str], List[str]] = {}
        for row in rows:
            by_pair.setdefault((row["subject"], row["key"]), []).append(
                states[row["id"]])
        return {pair: self._group_state(row_states)
                for pair, row_states in sorted(by_pair.items())}

    def summary(self) -> Dict[str, int]:
        """Count of fact rows per lifecycle state over the whole book.

        Always returns all five row states as keys (``0`` when absent), in
        :data:`ROW_STATES` order. The ``"unknown"`` state is group-only and is
        never counted here.
        """
        counts = {state: 0 for state in ROW_STATES}
        for state in self.states().values():
            counts[state] += 1
        return counts