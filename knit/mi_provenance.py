# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 8: knowledge provenance graph over the live facts of one book.

``build(book)`` turns the verified knowledge of one notebook into a small,
deterministic, JSON-compatible graph that answers *where every live claim
comes from*: which source, which version and which exact line support it,
and in which conflict state the knowledge currently stands. The graph is a
read-only view: nothing here writes to the database, and no status is ever
upgraded implicitly — only ``research.Book.choose`` (an explicit decision)
can turn a conflict into ``resolved``.

Design rules
------------
* Five node kinds, each with typed, content-derived stable IDs:

  ``entity``
      a ``(subject, key)`` slot of knowledge;
  ``claim``
      a concrete ``(subject, key, value)`` assertion;
  ``source``
      a named source of this book;
  ``version``
      one version of a source;
  ``evidence``
      an exact ``(source, version, line)`` citation, carrying the verbatim
      quote of the cited line.

  An ID is ``"<kind>:<sha1-hex>"`` where ``<kind>`` is exactly one of
  :data:`NODE_KINDS` and the digest is computed over the node's identity
  parts joined with ``\\x1f``; the same content always yields the same ID,
  in any database and any notebook.
* Edges are typed and directed, and they exist only where a fact row says
  so: ``claim_of`` (claim → entity), ``supported_by`` (claim → evidence),
  ``located_in`` (evidence → version) and ``revision_of`` (version →
  source). Every live fact row contributes exactly one ``supported_by``
  edge. Relationships are never inferred from shared text or similarity:
  two claims supported by the same source are *not* linked to each other.
* Only current evidence builds the graph: a fact takes part when it is not
  retracted and cites the current version of its source — the exact
  liveness rule of ``EvidenceView.groups()``. Conflict states are reported
  verbatim from ``Book.resolve``: ``supported``, ``conflict`` or
  ``resolved`` (with the decision's reason).
* Historical rows — retracted facts, facts of superseded versions and facts
  that were never verified — never enter the graph nodes. They are listed
  separately under ``history`` for timeline reconstruction only, each with
  its reasons (``retracted``, ``superseded``, ``unverified``).
* Every query is scoped to ``book.book``: two notebooks sharing one
  database file never leak into each other's graph, and ``build`` rejects
  anything that is not a ``research.Book``. Source content is treated as
  untrusted data: quotes are stored verbatim and never interpreted.
* The output is deterministic: identical notebook content produces
  byte-identical ``json.dumps`` results, and every list is sorted by its
  identity, so the graph can be stored and diffed as plain JSON.
"""
import hashlib
from typing import Dict, List, Set, Tuple

from .research import Book

__all__ = ["NODE_KINDS", "EDGE_TYPES", "HISTORY_REASONS", "build"]

#: The five node kinds of the provenance graph, in ID-prefix order.
NODE_KINDS = ("entity", "claim", "source", "version", "evidence")

#: The typed, directed edge kinds: ``claim_of``, ``supported_by``,
#: ``located_in`` and ``revision_of``.
EDGE_TYPES = ("claim_of", "supported_by", "located_in", "revision_of")

#: Why a historical fact row left the current evidence, in the order in
#: which they are reported per row.
HISTORY_REASONS = ("retracted", "superseded", "unverified")


def _stable_id(kind: str, *parts: object) -> str:
    """Content-derived ID ``"<kind>:<sha1-hex>"`` of a node's identity.

    ``kind`` must be one of :data:`NODE_KINDS`. The payload joins ``parts``
    with ``\\x1f`` (a character that cannot occur inside the validated
    strings of the facts layer), so distinct identities get distinct
    payloads and, in practice, distinct IDs.
    """
    payload = "\x1f".join(str(part) for part in parts)
    return kind + ":" + hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def build(book: Book) -> dict:
    """Build the knowledge provenance graph of one notebook.

    Args:
        book: a :class:`research.Book` whose current evidence is mapped.

    Returns:
        A deterministic, JSON-compatible dict with the keys ``book`` (the
        notebook name) and the sections ``entities``, ``claims``,
        ``sources``, ``versions``, ``evidence``, ``edges``, ``conflicts``
        and ``history`` — each a list sorted by node identity.

    Raises:
        TypeError: when ``book`` is not a :class:`research.Book`.
    """
    if not isinstance(book, Book):
        raise TypeError("provenance graph requires a research.Book")

    groups = book.groups()
    current_versions = {
        (name, version) for name, version, _body in book.mem.current()
    }
    verified_ids = {
        row[0] for row in book.db.execute("SELECT fid FROM verified")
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
            bodies[identity] = row[0].splitlines()
        return bodies[identity]

    entities: List[dict] = []
    claims: Dict[Tuple[str, str, str], dict] = {}
    sources: Dict[str, dict] = {}
    versions: Dict[Tuple[str, int], dict] = {}
    evidence: Dict[Tuple[str, int, int], dict] = {}
    edges: Set[Tuple[str, str, str]] = set()
    conflicts: List[dict] = []

    for (subject, key), rows in sorted(groups.items()):
        state = book.resolve(rows)
        ent_id = _stable_id("entity", subject, key)
        winner_value = state["value"]
        current_claim = (
            _stable_id("claim", subject, key, winner_value)
            if winner_value is not None
            else None
        )
        entity_claims: Set[str] = set()

        for row in rows:
            value = row["value"]
            clm_id = _stable_id("claim", subject, key, value)
            entity_claims.add(clm_id)
            claims.setdefault((subject, key, value), {
                "id": clm_id,
                "subject": subject,
                "key": key,
                "value": value,
            })
            edges.add(("claim_of", clm_id, ent_id))

            src_id = _stable_id("source", row["source"])
            sources.setdefault(row["source"], {
                "id": src_id,
                "name": row["source"],
            })
            ver_id = _stable_id("version", row["source"], row["version"])
            versions.setdefault((row["source"], row["version"]), {
                "id": ver_id,
                "name": row["source"],
                "version": row["version"],
            })

            ev_id = _stable_id(
                "evidence", row["source"], row["version"], row["line"]
            )
            lines = body_lines(row["source"], row["version"])
            line = row["line"]
            evidence.setdefault((row["source"], row["version"], line), {
                "id": ev_id,
                "source": row["source"],
                "version": row["version"],
                "line": line,
                "quote": lines[line - 1] if 1 <= line <= len(lines) else "",
            })
            edges.add(("supported_by", clm_id, ev_id))
            edges.add(("located_in", ev_id, ver_id))
            edges.add(("revision_of", ver_id, src_id))

        entities.append({
            "id": ent_id,
            "subject": subject,
            "key": key,
            "status": state["status"],
            "current": current_claim,
            "reason": state["reason"],
            "claims": sorted(entity_claims),
        })
        if state["status"] == "conflict":
            conflicts.append({
                "entity": ent_id,
                "subject": subject,
                "key": key,
                "values": sorted({row["value"] for row in rows}),
            })

    history: List[dict] = []
    for (fid, subject, key, value, source, version, line,
         recorded, retracted) in book.db.execute(
        "SELECT id,subject,key,value,source,version,line,"
        "recorded_utc,retracted_utc FROM facts WHERE book=? ORDER BY id",
        (book.book,),
    ):
        live = (
            retracted is None
            and (source, version) in current_versions
            and fid in verified_ids
        )
        if live:
            continue
        reasons: List[str] = []
        if retracted is not None:
            reasons.append("retracted")
        if (source, version) not in current_versions:
            reasons.append("superseded")
        if fid not in verified_ids:
            reasons.append("unverified")
        history.append({
            "id": fid,
            "subject": subject,
            "key": key,
            "value": value,
            "source": source,
            "version": version,
            "line": line,
            "recorded_utc": recorded,
            "retracted_utc": retracted,
            "reasons": sorted(reasons),
        })

    return {
        "book": book.book,
        "entities": entities,
        "claims": [claims[identity] for identity in sorted(claims)],
        "sources": [sources[name] for name in sorted(sources)],
        "versions": [versions[identity] for identity in sorted(versions)],
        "evidence": [evidence[identity] for identity in sorted(evidence)],
        "edges": [
            {"type": kind, "from": src, "to": dst}
            for kind, src, dst in sorted(edges)
        ],
        "conflicts": conflicts,
        "history": history,
    }