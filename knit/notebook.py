# SPDX-License-Identifier: AGPL-3.0-only
"""Task 12 «Интеграция»: one entry point joining the fact layer and the
raw evidence layer.

``inspect_fact(memory, subject, key)`` returns a dict with:

- ``status``: the ``Facts.resolve`` summary of the active (live) facts for
  the pair — ``"unknown"``, ``"supported"`` or ``"conflict"``;
- ``facts``: the live fact rows from ``Facts.resolve``, ordered by ``id``;
- ``conflict``: an explicit boolean flag, True exactly when ``status`` is
  ``"conflict"``;
- ``evidence``: the full ``answer(memory, subject, mode="system")`` result
  (``status``/``answer``/``citations``), i.e. the raw source quotes that
  textually match the subject.

Raw quotes (``evidence``) and active facts (``facts``) stay in separate
layers: recording or retracting facts changes ``facts``/``status`` but never
rewrites the raw citations coming from the sources.
"""
from .facts import Facts
from .search import answer


def inspect_fact(memory, subject, key):
    """Inspect the active facts and the raw evidence for (subject, key).

    Returns the dict described in the module docstring. Raises ``ValueError``
    when subject or key is empty, mirroring ``Facts.resolve``'s validation.
    The memory, the facts table and the source text are never modified.
    """
    resolved = Facts(memory).resolve(subject, key)
    evidence = answer(memory, subject, mode="system")
    return {
        "status": resolved["status"],
        "conflict": resolved["status"] == "conflict",
        "facts": resolved["facts"],
        "evidence": evidence,
    }