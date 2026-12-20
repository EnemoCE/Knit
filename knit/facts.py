# SPDX-License-Identifier: AGPL-3.0-only
"""Explicit facts about subjects, kept in a separate SQLite table.

Facts(memory) reuses the Memory connection (``memory.db``) and isolates every
row by ``memory.book``. Each stored fact keeps its provenance (source, version,
line) together with an autoincrement ``id`` and a UTC observation timestamp.

Public interface
---------------
record(subject, key, value, source, version, line) -> int
    Store one fact and return its integer ``id``. Idempotent: repeating the exact
    same record returns the same ``id`` instead of creating a duplicate. Raises
    ``ValueError`` when subject/key/value/source are empty, when version or line
    is not a positive integer, or when the cited source/version/line does not
    really exist in this book (the referenced line must be present).
list_facts(subject, key, include_history=False) -> list[dict]
    Return the facts for the given (subject, key) as dicts ordered by ``id``.
    By default only the live facts are returned: those citing a version that is
    still current in this book (see ``Memory.current()``) and not retracted.
    Pass ``include_history=True`` for the full audit trail (superseded versions
    and retracted facts included, each row carrying ``retracted_utc``).
retract(fact_id) -> bool
    Mark the fact with ``fact_id`` as retracted: store a UTC retraction
    timestamp and keep the row (nothing is ever deleted). Idempotent: repeated
    calls leave the same state and keep the first timestamp. Returns True when
    this call performed the retraction, False when the fact is already retracted,
    belongs to another book, or does not exist. Raises ``ValueError`` when
    ``fact_id`` is not a positive integer.
resolve(subject, key) -> dict
    Summarise the live facts for (subject, key) as ``{"status": ..., "facts":
    ...}``. ``status`` is ``"unknown"`` when no live fact exists, ``"supported"``
    when every live fact carries the same value, and ``"conflict"`` when at least
    two different values are live. Different values are never overwritten:
    recording a second, different value keeps both rows and yields ``"conflict"``.
    ``facts`` holds every live fact as a dict ordered by ``id``. Raises
    ``ValueError`` when subject or key is empty.
"""
from datetime import datetime, timezone


def _utc_now():
    """ISO-8601 UTC timestamp used for the observation date of a fact."""
    return datetime.now(timezone.utc).isoformat()


class Facts:
    """Store and query explicit facts, scoped to one Memory book.

    Every query filters by ``book``, so facts, retractions and the audit view
    of one book never leak into another book sharing the same database file.
    """

    def __init__(self, memory):
        self.memory = memory
        self.book = memory.book
        # Share the Memory connection so ":memory:" books keep working and the
        # facts live in the very same database file as the sources.
        self.db = memory.db
        self.db.execute("""CREATE TABLE IF NOT EXISTS facts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book TEXT NOT NULL,
            subject TEXT NOT NULL,
            key TEXT NOT NULL,
            value TEXT NOT NULL,
            source TEXT NOT NULL,
            version INTEGER NOT NULL,
            line INTEGER NOT NULL,
            recorded_utc TEXT NOT NULL,
            retracted_utc TEXT,
            UNIQUE(book, subject, key, value, source, version, line))""")
        # Migrate database files created before retraction support existed.
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(facts)")}
        if "retracted_utc" not in columns:
            self.db.execute("ALTER TABLE facts ADD COLUMN retracted_utc TEXT")

    @staticmethod
    def _require_text(field, text):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty " + field)

    def _version_body(self, source, version):
        """Return the stored body of ``source`` at ``version``.

        Raises ValueError when the source or the version is unknown in this
        book, so a fact can never cite a line that does not really exist.
        """
        for ver, body in self.memory.history(source):
            if ver == version:
                return body
        raise ValueError("unknown source or version: %s v%s" % (source, version))

    def _current_versions(self):
        """The set of (source, version) pairs that are current in this book.

        Mirrors ``Memory.current()``: for every source only its newest version
        counts as current, so a fact citing a superseded version is not live.
        """
        return {(name, version) for name, version, _body in self.memory.current()}

    def record(self, subject, key, value, source, version, line):
        """Store one fact; idempotent on the full tuple of fields.

        Returns the integer ``id`` of the fact (the existing one on a repeat).
        Raises ``ValueError`` on empty subject/key/value/source, on a non
        positive version/line, or when the cited source/version/line is not real.
        """
        self._require_text("subject", subject)
        self._require_text("key", key)
        self._require_text("value", value)
        self._require_text("source", source)
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValueError("version must be a positive integer")
        if not isinstance(line, int) or isinstance(line, bool) or line < 1:
            raise ValueError("line must be a positive integer")
        body = self._version_body(source, version)
        if line > len(body.splitlines()):
            raise ValueError("line %s does not exist in %s v%s"
                             % (line, source, version))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT id FROM facts WHERE book=? AND subject=? AND key=? "
                "AND value=? AND source=? AND version=? AND line=?",
                (self.book, subject, key, value, source, version, line)).fetchone()
            if row:
                return row[0]
            cur = self.db.execute(
                "INSERT INTO facts(book,subject,key,value,source,version,line,"
                "recorded_utc) VALUES (?,?,?,?,?,?,?,?)",
                (self.book, subject, key, value, source, version, line, _utc_now()))
            return cur.lastrowid

    def list_facts(self, subject, key, include_history=False):
        """Return facts for (subject, key) as a list of dicts ordered by id.

        By default only the live facts are returned: those citing a version that
        is still current in this book and not retracted. With
        ``include_history=True`` every fact of the book is returned for auditing
        (superseded versions and retracted facts included).
        """
        cur = self.db.execute(
            "SELECT id,book,subject,key,value,source,version,line,recorded_utc,"
            "retracted_utc FROM facts WHERE book=? AND subject=? AND key=? "
            "ORDER BY id",
            (self.book, subject, key))
        columns = [column[0] for column in cur.description]
        rows = [dict(zip(columns, row)) for row in cur.fetchall()]
        if include_history:
            return rows
        current = self._current_versions()
        return [row for row in rows
                if row["retracted_utc"] is None
                and (row["source"], row["version"]) in current]

    def retract(self, fact_id):
        """Mark one fact as retracted; the row itself is never deleted.

        Idempotent: a repeated call keeps the first retraction timestamp and the
        stored state does not change. Returns True when this call performed the
        retraction and False when the fact was already retracted, belongs to
        another book, or does not exist. Raises ``ValueError`` when ``fact_id``
        is not a positive integer.
        """
        if not isinstance(fact_id, int) or isinstance(fact_id, bool) or fact_id < 1:
            raise ValueError("fact_id must be a positive integer")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            cur = self.db.execute(
                "UPDATE facts SET retracted_utc=? WHERE id=? AND book=? "
                "AND retracted_utc IS NULL",
                (_utc_now(), fact_id, self.book))
            return cur.rowcount > 0

    def resolve(self, subject, key):
        """Summarise the live facts for (subject, key).

        Returns ``{"status": ..., "facts": [...]}`` where ``status`` is:

        - ``"unknown"``: no live fact exists for this (subject, key);
        - ``"supported"``: every live fact carries the same value;
        - ``"conflict"``: at least two different values are live.

        Different values are never overwritten: recording a second, distinct
        value keeps both rows and turns the status into ``"conflict"``.
        ``facts`` lists every live (non-retracted, current-version) fact as a
        dict ordered by ``id``. Raises ``ValueError`` when subject or key is
        empty, mirroring ``record``'s validation.
        """
        self._require_text("subject", subject)
        self._require_text("key", key)
        live = self.list_facts(subject, key)
        values = {row["value"] for row in live}
        if not live:
            status = "unknown"
        elif len(values) > 1:
            status = "conflict"
        else:
            status = "supported"
        return {"status": status, "facts": live}