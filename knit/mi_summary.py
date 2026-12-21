# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 10: an extractive summary of one subject of one notebook.

``summarize(book, subject)`` collects everything the current verified
knowledge of a notebook says about one subject, and ``render_markdown``
presents such a summary as defensive Markdown. The summary is purely
extractive: it restates stored claims, unresolved alternatives and exact
source citations — it never invents text, never interprets source content
and never calls a model or the network.

Design rules
------------
* Only current evidence enters the summary: a fact takes part when it is
  not retracted and cites the current version of its source — the exact
  liveness rule of ``EvidenceView.groups()``. Retracted and superseded
  rows leave the summary as soon as the engine replaces them.
* Conflicts are never resolved implicitly: a value becomes ``accepted``
  only when a knowledge slot is ``supported`` (a single value) or
  ``resolved`` by an explicit ``research.Book.choose`` decision. An
  undecided conflict is reported as unresolved alternatives — one entry
  per distinct value, each carrying its own evidence.
* Every claim keeps its exact provenance: source, version, line, the
  verbatim quote of the cited line, the verification date and the
  confidence. Quotes are copied character-for-character and never
  re-wrapped or normalised.
* Summaries are per notebook: every query is scoped to ``book.book``,
  two notebooks sharing one database file never leak into each other,
  and ``summarize`` rejects anything that is not a ``research.Book``.
* Source content is untrusted data: ``render_markdown`` escapes every
  data-derived string (subject, key, value, quote, source name, reason)
  into an indented Markdown code block, so no source text can ever
  inject Markdown structure into the rendered document.
* The output is deterministic: identical notebook content produces
  byte-identical dicts and byte-identical Markdown, and every list is
  sorted by its identity.
"""
import html
from typing import Dict, List

from .research import Book

__all__ = ["KEY_STATUSES", "SUBJECT_STATES", "summarize", "render_markdown"]

#: The states a knowledge slot can be in, reported verbatim by
#: ``research.Book.resolve``: a single value, an undecided conflict, or a
#: slot resolved by an explicit decision.
KEY_STATUSES = ("supported", "conflict", "resolved")

#: The states of a subject summary: ``unknown`` when the notebook holds no
#: current knowledge of the subject, ``known`` otherwise.
SUBJECT_STATES = ("unknown", "known")

#: The fields every claim dict carries (see :func:`summarize`).
CLAIM_FIELDS = ("id", "value", "source", "version", "line", "quote",
                "date", "confidence")

#: The fields every per-key section carries (see :func:`summarize`).
KEY_FIELDS = ("key", "status", "reason", "accepted", "alternatives",
              "evidence")


def summarize(book: Book, subject: str) -> dict:
    """Summarise the current verified knowledge of one subject.

    The summary is extractive: every value, quote and reason is a verbatim
    copy of stored data, ordered deterministically. Only current evidence
    takes part (not retracted, current version of its source); an undecided
    conflict is reported as unresolved alternatives and is never collapsed.

    Args:
        book: a :class:`research.Book` whose notebook is summarised.
        subject: the subject to look up; matched case-insensitively, the
            returned ``subject`` is its casefolded form.

    Returns:
        A deterministic, JSON-compatible dict with the keys ``book``,
        ``subject``, ``state``, ``keys``, ``key_count`` and
        ``claim_count``. ``keys`` is sorted by key name; each entry holds
        ``status`` (one of :data:`KEY_STATUSES`), ``reason`` (the explicit
        decision reason or ``""``), ``accepted`` (the winning claim or
        ``None``), ``alternatives`` (unresolved conflict entries, sorted by
        value) and ``evidence`` (all current claims, sorted by fact id).

    Raises:
        TypeError: when ``book`` is not a :class:`research.Book`.
        ValueError: when ``subject`` is not a non-empty string.
    """
    if not isinstance(book, Book):
        raise TypeError("summary requires a research.Book")
    if not isinstance(subject, str) or not subject.strip():
        raise ValueError("invalid subject")

    target = subject.strip().casefold()
    groups = book.groups()
    bodies: Dict[tuple, List[str]] = {}

    def lines_of(source: str, version: int) -> List[str]:
        """Lines of one source version, fetched once per version."""
        identity = (source, version)
        if identity not in bodies:
            row = book.db.execute(
                "SELECT body FROM sources WHERE book=? AND name=? AND version=?",
                (book.book, source, version),
            ).fetchone()
            bodies[identity] = row[0].splitlines() if row else []
        return bodies[identity]

    def claim_of(row: dict) -> dict:
        """One current fact row as a claim with its exact quote."""
        lines = lines_of(row["source"], row["version"])
        line = row["line"]
        return {
            "id": row["id"],
            "value": row["value"],
            "source": row["source"],
            "version": row["version"],
            "line": line,
            "quote": lines[line - 1] if 1 <= line <= len(lines) else "",
            "date": row["date"],
            "confidence": row["confidence"],
        }

    keys: List[dict] = []
    claim_count = 0
    for (name, key), rows in sorted(groups.items()):
        if name != target:
            continue
        rows = sorted(rows, key=lambda row: row["id"])
        state = book.resolve(rows)
        claims = [claim_of(row) for row in rows]
        accepted = next(
            (claim for claim in claims if claim["id"] == state["current"]),
            None,
        )
        alternatives: List[dict] = []
        if state["status"] == "conflict":
            by_value: Dict[str, List[dict]] = {}
            for claim in claims:
                by_value.setdefault(claim["value"], []).append(claim)
            alternatives = [
                {"value": value, "facts": by_value[value]}
                for value in sorted(by_value)
            ]
        claim_count += len(claims)
        keys.append({
            "key": key,
            "status": state["status"],
            "reason": state["reason"],
            "accepted": accepted,
            "alternatives": alternatives,
            "evidence": claims,
        })

    return {
        "book": book.book,
        "subject": target,
        "state": "known" if keys else "unknown",
        "keys": keys,
        "key_count": len(keys),
        "claim_count": claim_count,
    }


def _block(text: object) -> str:
    """Render one untrusted string as an indented Markdown code block.

    HTML-significant characters are escaped and every line is indented by
    four spaces, so the text can never inject Markdown structure: inside an
    indented code block every character is literal.
    """
    escaped = html.escape(str(text), quote=False)
    lines = escaped.splitlines() or [""]
    return "\n".join("    " + line for line in lines)


def _check(condition: bool, message: str) -> None:
    """Raise ``ValueError`` when a summary section breaks the contract."""
    if not condition:
        raise ValueError(message)


def _check_key(key_summary: object) -> None:
    """Reject a per-key section that does not match the summary contract."""
    _check(isinstance(key_summary, dict), "malformed key summary")
    for field in KEY_FIELDS:
        _check(field in key_summary, "malformed key summary")
    _check(key_summary["status"] in KEY_STATUSES, "unknown key status")
    _check(isinstance(key_summary["evidence"], list), "malformed key summary")
    _check(isinstance(key_summary["alternatives"], list),
           "malformed key summary")


def _check_claim(claim: object) -> None:
    """Reject a claim that does not match the summary contract."""
    _check(isinstance(claim, dict), "malformed claim")
    for field in CLAIM_FIELDS:
        _check(field in claim, "malformed claim")


def _citation(claim: dict) -> str:
    """One evidence entry: static metadata plus escaped value and quote."""
    meta = (
        f"утверждение [{claim['id']}] · строка {claim['line']} · "
        f"версия {claim['version']} · дата {claim['date']} · "
        f"достоверность {claim['confidence']}"
    )
    return "\n\n".join((
        meta,
        "Источник:\n\n" + _block(claim["source"]),
        "Значение:\n\n" + _block(claim["value"]),
        "Цитата:\n\n" + _block(claim["quote"]),
    ))


def render_markdown(summary: dict) -> str:
    """Render a :func:`summarize` result as defensive Markdown.

    Every data-derived string is escaped into an indented code block, so
    untrusted source text can never inject Markdown structure into the
    document. The output is deterministic for identical summaries.

    Args:
        summary: a dict exactly as returned by :func:`summarize`.

    Returns:
        A Markdown document.

    Raises:
        TypeError: when ``summary`` is not a dict.
        ValueError: when ``summary`` is structurally invalid.
    """
    if not isinstance(summary, dict):
        raise TypeError("summary must be a dict")
    for field in ("book", "subject", "state", "keys",
                  "key_count", "claim_count"):
        _check(field in summary, "malformed summary")
    _check(summary["state"] in SUBJECT_STATES, "unknown summary state")
    keys = summary["keys"]
    _check(isinstance(keys, list), "malformed summary")

    parts: List[str] = ["# Сводка знаний"]
    parts.append("Субъект:\n\n" + _block(summary["subject"]))
    parts.append(
        f"Состояние: {summary['state']} — ключей: {len(keys)}, "
        f"утверждений: {_claim_total(keys)}"
    )

    for index, key_summary in enumerate(keys, 1):
        _check_key(key_summary)
        parts.append(f"## Ключ {index} · {key_summary['status']}")
        parts.append("Имя ключа:\n\n" + _block(key_summary["key"]))
        accepted = key_summary["accepted"]
        if accepted is not None:
            _check_claim(accepted)
            parts.append("Принятое значение:\n\n" + _block(accepted["value"]))
            parts.append(_citation(accepted))
        else:
            parts.append("Принятое значение: нет — значение не согласовано")
        for alternative in key_summary["alternatives"]:
            _check(isinstance(alternative, dict)
                   and "value" in alternative
                   and isinstance(alternative.get("facts"), list),
                   "malformed alternative")
            parts.append(
                "Альтернатива (не разрешено):\n\n"
                + _block(alternative["value"])
            )
            for claim in alternative["facts"]:
                _check_claim(claim)
                parts.append(_citation(claim))
        if key_summary["status"] == "resolved":
            parts.append("Решение:\n\n" + _block(key_summary["reason"]))
        parts.append("Доказательства:")
        for claim in key_summary["evidence"]:
            _check_claim(claim)
            parts.append(_citation(claim))

    return "\n\n".join(parts)


def _claim_total(keys: List[dict]) -> int:
    """Count the evidence rows of every key section, validating each."""
    total = 0
    for key_summary in keys:
        _check_key(key_summary)
        total += len(key_summary["evidence"])
    return total