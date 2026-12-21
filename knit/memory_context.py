# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 7: retrieval-augmented memory context for one book.

This module answers one question: *what should the model be shown?* Given a
question, :class:`MemoryContext` retrieves the most relevant lines of the
current source versions, ranks them with BM25, attaches the verified facts
that cite each line, and packs the result into a character budget. The output
is a plain JSON-serialisable dict, so it can be fed to any prompt builder or
transport without further transformation.

Retrieval
---------
The corpus is the set of lines of every *current* source version (exactly what
``Memory.current()`` returns, ordered by source name). A line becomes a
candidate when BM25 (``knit.ranking.rank``) scores it above zero for the
question; candidates keep the BM25 order, with ties broken by the deterministic
source order of ``Memory.current()``. Lines of superseded versions never
become candidates: retrieval only ever sees current text.

Fact metadata
-------------
Every candidate line is enriched with the verified fact that cites it: when one
or more *live* fact rows (not retracted, citing the current version — the same
liveness rule as stages 4 and 6) reference this exact ``(source, version,
line)``, the fact with the smallest ``id`` contributes its ``subject``, ``key``
and ``fact_id`` to the item. Unverified lines keep ``subject``/``key``/
``fact_id`` as ``None``; provenance (source, version, line, quote) is always
kept, verified or not.

Selection: top_k and the character budget
----------------------------------------
Two independent limits shape the context, and both always hold:

* at most ``top_k`` items are selected;
* the rendered context text never exceeds ``char_budget`` characters.

Candidates are walked in BM25 order and adopted greedily: an item is skipped
when adding it would breach the budget, and the walk *continues*, so a later,
shorter line can still fill the remaining budget. Nothing is ever truncated —
a line either fits whole or is left out, because a provenance quote cut in
half is worse than a missing quote.

Rendering
---------
Each selected item renders as ``"[source vN Lline] quote"``; items are joined
with a single newline. ``chars`` in the result is ``len(text)``, so the budget
is enforced against exactly what a caller would send to a model.

Public interface
---------------
DEFAULT_TOP_K
    The default item limit (``5``).
DEFAULT_CHAR_BUDGET
    The default character budget (``4000``).
ContextItem
    Frozen dataclass describing one selected line; :meth:`to_dict` yields a
    JSON-serialisable plain dict and :meth:`render` yields its citation line.
MemoryContext
    Read-only context builder over one Memory book. Methods recompute
    everything from the current database contents on each call, so new source
    versions, new facts and retractions change the answer immediately. Nothing
    here ever mutates the database.
"""
import sqlite3
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .ranking import rank
from .research import Book, EvidenceView, policy
from .search import terms

__all__ = [
    "DEFAULT_TOP_K",
    "DEFAULT_CHAR_BUDGET",
    "ContextItem",
    "MemoryContext",
]

#: Default number of items placed into a context.
DEFAULT_TOP_K = 5

#: Default maximum length (in characters) of the rendered context text.
DEFAULT_CHAR_BUDGET = 4000


def _require_positive_int(value, name):
    """Validate a positive-integer setting, mirroring the facts layer."""
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError("%s must be a positive integer" % name)


@dataclass(frozen=True)
class ContextItem:
    """One selected line of the memory context.

    ``source``/``version``/``line``/``quote`` carry the full provenance of the
    quoted line; ``matches`` counts the query terms (three or more characters,
    stop words removed — the ``knit.search.terms`` notion) the quote shares
    with the question; ``position`` is the item's 0-based place in the BM25
    order. ``subject``/``key``/``fact_id`` describe the live verified fact that
    cites this line, when one exists, and are ``None`` otherwise.
    """

    source: str
    version: int
    line: int
    quote: str
    matches: int
    position: int
    subject: Optional[str] = None
    key: Optional[str] = None
    fact_id: Optional[int] = None

    def to_dict(self) -> dict:
        """Return a JSON-serialisable plain dict of this item."""
        return {
            "source": self.source,
            "version": self.version,
            "line": self.line,
            "quote": self.quote,
            "matches": self.matches,
            "position": self.position,
            "subject": self.subject,
            "key": self.key,
            "fact_id": self.fact_id,
        }

    def render(self) -> str:
        """Return the citation line shown in the rendered context text."""
        return "[%s v%d L%d] %s" % (self.source, self.version, self.line,
                                     self.quote)


class MemoryContext:
    """Read-only retrieval-augmented context builder over one Memory book.

    All queries are scoped to ``memory.book``, so two books sharing one SQLite
    file never see each other's text. Every :meth:`build` recomputes retrieval
    from the current database contents: new source versions, new facts and
    retractions change the answer immediately, and nothing here ever mutates
    the database.
    """

    def __init__(self, memory, top_k: int = DEFAULT_TOP_K,
                 char_budget: int = DEFAULT_CHAR_BUDGET) -> None:
        """Validate the settings and bind to ``memory``.

        Raises ``ValueError`` when ``top_k`` or ``char_budget`` is not a
        positive integer.
        """
        _require_positive_int(top_k, "top_k")
        _require_positive_int(char_budget, "char_budget")
        self.memory = memory.mem if isinstance(memory, Book) else memory
        self.book = memory.book
        self.top_k = top_k
        self.char_budget = char_budget

    def build(self, question: str) -> dict:
        """Return the memory context for ``question`` as a plain dict.

        The result is JSON-serialisable and has the keys ``question``,
        ``status`` (``"found"`` when at least one item was selected,
        ``"insufficient_evidence"`` otherwise — the same vocabulary as
        ``knit.search.answer``), ``items`` (a list of item dicts in BM25
        order), ``text`` (the rendered context), ``chars`` (``len(text)``),
        ``top_k`` and ``char_budget``. Raises ``ValueError`` when ``question``
        is not a non-empty string.
        """
        if not isinstance(question, str) or not question.strip():
            raise ValueError("empty question")
        query = terms(question)
        _, blocked = policy(self.memory)
        lines = [row for row in self._lines() if row[:3] not in blocked]
        # Expand verified subject labels for ranking only, never the source quote.
        view = EvidenceView(self.memory)
        labels = {}
        aliases = view.aliases()
        if aliases or self.memory.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fact_mentions'"
        ).fetchone():
            for (name, _), rows in view.groups().items():
                variants = view.variants(name)
                for row in rows:
                    ref = (row["source"], row["version"], row["line"])
                    labels.setdefault(ref, set()).update(variants)
        corpus = [quote + "".join(" " + word for word in sorted(labels.get((src, v, n), ()))
                                  if word not in quote.casefold())
                  for src, v, n, quote in lines]
        candidates: List[ContextItem] = []
        for position, index in enumerate(
                rank(question, corpus)):
            name, version, line, quote = lines[index]
            subject, key, fact_id = self._fact_meta(name, version, line)
            candidates.append(ContextItem(
                source=name,
                version=version,
                line=line,
                quote=quote,
                matches=len(query & terms(quote)),
                position=position,
                subject=aliases.get(subject, subject),
                key=key,
                fact_id=fact_id,
            ))
        selected = self._pack(candidates)
        text = "\n".join(item.render() for item in selected)
        return {
            "question": question,
            "status": "found" if selected else "insufficient_evidence",
            "items": [item.to_dict() for item in selected],
            "text": text,
            "chars": len(text),
            "top_k": self.top_k,
            "char_budget": self.char_budget,
        }

    def _lines(self) -> List[Tuple[str, int, int, str]]:
        """Return ``(source, version, line, quote)`` for every current line.

        Mirrors the retrieval corpus of ``knit.search.answer``: one entry per
        line of one current source version, in the deterministic order of
        ``Memory.current()``.
        """
        lines: List[Tuple[str, int, int, str]] = []
        for name, version, body in self.memory.current():
            for line, quote in enumerate(body.splitlines(), 1):
                lines.append((name, version, line, quote))
        return lines

    def _fact_meta(self, source: str, version: int,
                   line: int) -> Tuple[Optional[str], Optional[str],
                                       Optional[int]]:
        """Return ``(subject, key, fact_id)`` of the smallest live fact.

        A fact row is live when it is not retracted and cites the current
        version; since retrieval only walks current versions, only the
        retraction flag and the book scope matter here. When the ``facts``
        table does not exist yet, every line simply stays unverified.
        """
        try:
            row = self.memory.db.execute(
                "SELECT id, subject, key FROM facts WHERE book=? AND "
                "source=? AND version=? AND line=? AND retracted_utc IS NULL "
                "ORDER BY id LIMIT 1",
                (self.book, source, version, line)).fetchone()
        except sqlite3.OperationalError:
            return (None, None, None)
        if row is None:
            return (None, None, None)
        return (row[1], row[2], row[0])

    def _pack(self, candidates: List[ContextItem]) -> List[ContextItem]:
        """Greedily select items under both limits, in BM25 order.

        An item is adopted only when the rendered text stays within
        ``char_budget``; skipped items do not stop the walk, so later, shorter
        lines can still fill the remaining budget. At most ``top_k`` items are
        returned.
        """
        selected: List[ContextItem] = []
        used = 0
        for item in candidates:
            if len(selected) >= self.top_k:
                break
            cost = len(item.render()) + (1 if selected else 0)
            if used + cost <= self.char_budget:
                selected.append(item)
                used += cost
        return selected