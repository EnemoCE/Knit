# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 11: the chronology of knowledge for one knowledge slot.

``timeline(book, subject, key)`` reconstructs the history the engine holds
for one ``(subject, key)`` slot of one notebook: every fact row ever
created for that pair — live evidence, retracted claims, superseded
versions and unverified records — together with every explicit decision
about the pair and whether that decision still holds. The result is a
plain list of flat, JSON-compatible rows that can be filtered, stored and
diffed. The view is read-only: it never writes to the database, never
deletes a row and never re-stamps a timestamp.

Design rules
------------
* Current evidence is read through ``Book.groups()`` and the conflict
  state through ``Book.resolve`` — the very engines the notebook already
  uses. ``resolve`` is called without ``choose``, so the timeline never
  creates a decision of its own and never resolves a conflict implicitly.
* A fact row carries one ``status``: ``live`` when the fact is current
  evidence (not retracted, citing the current version of its source and
  verified), otherwise the first reason in :data:`HISTORY_REASONS` order
  (``retracted``, ``superseded``, ``unverified``) — the same
  classification as :mod:`knit.mi_provenance` applies to the row.
* Observation date and recording time stay distinct: ``observed_day`` is
  the ``verified.day`` the caller confirmed (``None`` for a fact that was
  never verified), while ``recorded_utc`` and ``decided`` are the
  engine-stamped recording times. Missing timestamps stay ``None``;
  none is ever invented.
* Exact quotes are copied verbatim from the cited source line and never
  interpreted: source content is untrusted data.
* Decisions are reported as stored: winner, member ids, reason, decision
  time and a read-only ``valid`` flag — ``True`` only for the current
  decision returned by Book.resolve. A decision is never rewritten: retraction
  or supersession simply invalidates it.
* Every query is scoped to ``book.book``: two notebooks sharing one
  database file never leak into each other's timeline, and ``timeline``
  rejects anything that is not a ``research.Book``.
* Subject and key are matched the way the engine stores them: trimmed and
  casefolded, exactly like ``Book.confirm`` does on the way in.
* The output is deterministic: fact rows are ordered by ``fact_id``
  (creation order) and decision rows by acceptance order, so identical
  notebook content produces byte-identical ``json.dumps`` results.
"""
import json
from typing import Dict, List, Optional, Set, Tuple

from .research import Book

__all__ = ["HISTORY_REASONS", "timeline"]

#: Why a fact row is not current evidence, in the order in which they are
#: reported per row. Mirrors :data:`knit.mi_provenance.HISTORY_REASONS`.
HISTORY_REASONS = ("retracted", "superseded", "unverified")


def timeline(book: Book, subject: str, key: str) -> List[dict]:
    """Reconstruct the chronology of knowledge for one slot.

    Args:
        book: a :class:`research.Book` whose history is mapped.
        subject: the subject of the knowledge slot. Matching is trimmed
            and casefolded, exactly like ``Book.confirm`` stores it, so
            any letter case finds the same history.
        key: the field/key of the knowledge slot; same matching rules.

    Returns:
        A list of flat, JSON-compatible dicts. Fact rows (``event``
        ``"fact"``) come first, ordered by ``fact_id`` — the exact
        creation order of the evidence; decision rows (``event``
        ``"decision"``) follow, ordered by acceptance. The list is empty
        when the engine never saw this ``(subject, key)`` pair. Nothing
        is ever written to the database.

    Raises:
        TypeError: when ``book`` is not a :class:`research.Book`.
        ValueError: when ``subject`` or ``key`` is not a non-empty string.
    """
    if not isinstance(book, Book):
        raise TypeError("timeline requires a research.Book")
    for field, value in (("subject", subject), ("key", key)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(field + " must be a non-empty string")

    pair = (book.canonical(subject), key.strip().casefold())

    # Current evidence, straight from the engine: the live rows of this
    # slot and the conflict state of the slot as a whole. ``resolve``
    # without ``choose`` is read-only, so the timeline stays a view.
    live_rows = book.groups().get(pair, [])
    resolution = book.resolve(live_rows) if live_rows else None
    current_id = resolution["current"] if resolution else None

    # The liveness inputs of the history classification: which source
    # versions are still current, and which facts were ever verified.
    current_versions = {
        (name, version) for name, version, _body in book.mem.current()
    }
    verified: Dict[int, Tuple[Optional[str], Optional[float]]] = {
        row[0]: (row[1], row[2])
        for row in book.db.execute(
            "SELECT fid, day, confidence FROM verified WHERE fid IN "
            "(SELECT id FROM facts WHERE book=? AND key=?)",
            (book.book, pair[1]),
        )
    }

    bodies: Dict[Tuple[str, int], List[str]] = {}

    def body_lines(name: str, version: int) -> List[str]:
        """Lines of one source version, fetched once per version."""
        identity = (name, version)
        if identity not in bodies:
            row = book.db.execute(
                "SELECT body FROM sources WHERE book=? AND name=? AND version=?",
                (book.book, name, version),
            ).fetchone()
            bodies[identity] = row[0].splitlines() if row else []
        return bodies[identity]

    fact_rows: List[dict] = []
    fact_ids: Set[int] = set()
    history = [r for name in book.variants(pair[0])
               for r in book.facts.list_facts(name, pair[1], True)]
    for row in sorted(history, key=lambda item: item["id"]):
        fid = row["id"]
        fact_ids.add(fid)
        reasons: List[str] = []
        if row["retracted_utc"] is not None:
            reasons.append("retracted")
        if (row["source"], row["version"]) not in current_versions:
            reasons.append("superseded")
        if fid not in verified:
            reasons.append("unverified")
        status = reasons[0] if reasons else "live"
        day, confidence = verified.get(fid, (None, None))
        lines = body_lines(row["source"], row["version"])
        line = row["line"]
        quote = lines[line - 1] if 1 <= line <= len(lines) else None
        fact_rows.append({
            "event": "fact",
            "fact_id": fid,
            "subject": pair[0],
            "key": pair[1],
            "value": row["value"],
            "source": row["source"],
            "version": row["version"],
            "line": line,
            "quote": quote,
            "status": status,
            "current": fid == current_id,
            "observed_day": day,
            "confidence": confidence,
            "recorded_utc": row["recorded_utc"],
            "retracted_utc": row["retracted_utc"],
        })

    decision_rows: List[dict] = []
    for members_json, winner, reason, decided in book.db.execute(
        "SELECT members, winner, reason, decided FROM decisions "
        "WHERE book=? ORDER BY rowid",
        (book.book,),
    ):
        # A decision belongs to this slot exactly when its winner is one
        # of the slot's fact rows — the same rule the CLI history view
        # applies. Winners of other slots never leak into this timeline.
        if winner not in fact_ids:
            continue
        try:
            parsed = json.loads(members_json)
            members = sorted(int(i) for i in parsed[1]) if (
                isinstance(parsed, list)
                and len(parsed) in (2, 3)
                and isinstance(parsed[1], list)
            ) else []
        except (TypeError, ValueError):
            members = []
        decision_rows.append({
            "event": "decision",
            "winner": winner,
            "subject": pair[0],
            "key": pair[1],
            "members": members,
            "reason": reason,
            "decided": decided,
            "valid": False,
        })

    if resolution and resolution["status"] == "resolved":
        for d in reversed(decision_rows):
            if d["winner"] == current_id and d["reason"] == resolution["reason"]:
                d["valid"] = True
                break
    return fact_rows + decision_rows