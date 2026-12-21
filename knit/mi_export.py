# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 13: a deterministic export snapshot of one notebook's state.

``snapshot(book)`` serialises the current state of one notebook into a
single plain, JSON-compatible dict: a schema version, per-source content
hashes, the current knowledge summary, typed provenance of every live
fact, the unresolved conflicts and the citation references of the current
knowledge. The snapshot is a read-only manifest: nothing here writes to
the database or to the file system, and no status is ever upgraded
implicitly — only ``research.Book.choose`` (an explicit decision) can turn
a conflict into ``resolved``.

Design rules
------------
* Only current evidence is described: a fact takes part when it is not
  retracted and cites the current version of its source — the exact
  liveness rule of ``EvidenceView.groups()``. Historical rows stay in the
  database; the snapshot is a manifest of the present state, not an
  archive, so it never grows without bound.
* ``schema`` is the export format version (:data:`SCHEMA_VERSION`), a
  plain integer that is bumped only when the shape changes; consumers can
  branch on it. The snapshot carries no wall-clock timestamps, so repeated
  exports of unchanged data are byte-identical.
* Content hashes are full SHA-256 hex digests of source bodies: one per
  stored version and one per source over its latest body. They are
  integrity and diff values — equal hashes mean equal bodies, and a
  changed hash pinpoints which source changed.
* Conflicts are reported verbatim from ``Book.resolve`` and are never
  resolved implicitly: a slot is ``supported`` or ``resolved`` only when
  the engine says so, and every unresolved conflict is listed separately
  with its distinct values and fact ids.
* The snapshot never carries credentials or local paths: it contains only
  the notebook name and data already stored in this book's tables — no
  file system location, environment value or secret can leak into it.
* Every query is scoped to ``book.book``: two notebooks sharing one
  database file never leak into each other's snapshot, and ``snapshot``
  rejects anything that is not a ``research.Book``. Source content is
  treated as untrusted data: values are copied verbatim, never
  interpreted.
* The output is deterministic: every list is sorted by its identity and
  every dict is built in a fixed order, so ``json.dumps`` of two snapshots
  of unchanged data compares byte-for-byte equal.
"""
import hashlib
from typing import Dict, List, Tuple

from .research import Book

__all__ = ["SCHEMA_VERSION", "SLOT_STATUSES", "snapshot"]

#: The version of the export format produced by :func:`snapshot`. It is
#: bumped only when the shape of the snapshot changes.
SCHEMA_VERSION = 1

#: The states a knowledge slot can be in, reported verbatim by
#: ``research.Book.resolve``: a single value, an undecided conflict, or a
#: slot resolved by an explicit decision.
SLOT_STATUSES = ("supported", "conflict", "resolved")


def _content_hash(body: str) -> str:
    """Full SHA-256 hex digest of one source body (content hash)."""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def snapshot(book: Book) -> dict:
    """Export the current state of one notebook as a deterministic dict.

    The snapshot describes only current evidence (not retracted, citing the
    current version of its source — the liveness rule of
    :meth:`research.EvidenceView.groups`), reports conflict states verbatim
    from :meth:`research.EvidenceView.resolve` and never writes to the
    database or to the file system. It carries no timestamps, no local
    paths and no credentials, so repeated exports of unchanged data are
    byte-identical.

    Args:
        book: a :class:`research.Book` whose notebook is exported.

    Returns:
        A deterministic, JSON-compatible dict with the keys ``schema``,
        ``book``, ``counts``, ``sources``, ``knowledge``, ``provenance``,
        ``conflicts`` and ``references``:

        ``schema``
            the export format version (:data:`SCHEMA_VERSION`);
        ``book``
            the notebook name;
        ``counts``
            ``sources``, ``versions``, ``slots``, ``facts``, ``conflicts``,
            ``references`` — the sizes of the sections below;
        ``sources``
            one entry per source name, sorted by name, each with
            ``version_count``, ``latest_version``, the ``content_hash`` of
            its latest body and one ``versions`` entry per stored version
            (``version``, ``content_hash``, ``lines``), sorted by version;
        ``knowledge``
            the current summary: one entry per ``(subject, key)`` slot,
            sorted by ``(subject, key)``, with ``status`` (one of
            :data:`SLOT_STATUSES`), the winning ``value``, the winning fact
            ``current`` id, the decision ``reason`` and the ``fact_ids``;
        ``provenance``
            typed provenance of every live fact, sorted by slot and fact id:
            ``id``, ``subject``, ``key``, ``value``, ``source``, ``version``,
            ``line``, ``date``, ``confidence``;
        ``conflicts``
            the unresolved conflicts, sorted by ``(subject, key)``, each with
            its distinct ``values`` and ``fact_ids``;
        ``references``
            the citation index of the current knowledge, sorted by
            ``(source, version, line)``: every cited line with the sorted
            ``fact_ids`` that cite it.

    Raises:
        TypeError: when ``book`` is not a :class:`research.Book`.
    """
    if not isinstance(book, Book):
        raise TypeError("snapshot requires a research.Book")

    # --- sources: every stored version with a content hash ---
    versions: Dict[str, List[dict]] = {}
    latest_bodies: Dict[str, str] = {}
    for name, version, body in book.db.execute(
        "SELECT name, version, body FROM sources WHERE book=? "
        "ORDER BY name, version",
        (book.book,),
    ):
        versions.setdefault(name, []).append({
            "version": version,
            "content_hash": _content_hash(body),
            "lines": len(body.splitlines()),
        })
        # rows arrive in version order, so the last body wins
        latest_bodies[name] = body

    sources: List[dict] = [
        {
            "name": name,
            "version_count": len(entries),
            "latest_version": entries[-1]["version"],
            "content_hash": _content_hash(latest_bodies[name]),
            "versions": entries,
        }
        for name, entries in sorted(versions.items())
    ]

    # --- current knowledge, typed provenance, conflicts, references ---
    groups = book.groups()
    knowledge: List[dict] = []
    conflicts: List[dict] = []
    provenance: List[dict] = []
    citations: Dict[Tuple[str, int, int], List[int]] = {}

    for (subject, key), rows in sorted(groups.items()):
        state = book.resolve(rows)
        fact_ids = sorted(row["id"] for row in rows)
        knowledge.append({
            "subject": subject,
            "key": key,
            "status": state["status"],
            "value": state["value"],
            "current": state["current"],
            "reason": state["reason"],
            "fact_ids": fact_ids,
        })
        if state["status"] == "conflict":
            conflicts.append({
                "subject": subject,
                "key": key,
                "values": sorted({row["value"] for row in rows}),
                "fact_ids": fact_ids,
            })
        for row in rows:
            provenance.append({
                "id": row["id"],
                "subject": subject,
                "key": key,
                "value": row["value"],
                "source": row["source"],
                "version": row["version"],
                "line": row["line"],
                "date": row["date"],
                "confidence": row["confidence"],
            })
            citation = (row["source"], row["version"], row["line"])
            citations.setdefault(citation, []).append(row["id"])

    references: List[dict] = [
        {
            "source": source,
            "version": version,
            "line": line,
            "fact_ids": sorted(ids),
        }
        for (source, version, line), ids in sorted(citations.items())
    ]

    return {
        "schema": SCHEMA_VERSION,
        "book": book.book,
        "counts": {
            "sources": len(sources),
            "versions": sum(entry["version_count"] for entry in sources),
            "slots": len(knowledge),
            "facts": len(provenance),
            "conflicts": len(conflicts),
            "references": len(references),
        },
        "sources": sources,
        "knowledge": knowledge,
        "provenance": provenance,
        "conflicts": conflicts,
        "references": references,
    }