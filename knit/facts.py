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
list_facts(subject, key) -> list[dict]
    Return the facts for the given (subject, key) as dicts ordered by ``id``.
"""
from datetime import datetime, timezone


def _utc_now():
    """ISO-8601 UTC timestamp used for the observation date of a fact."""
    return datetime.now(timezone.utc).isoformat()


class Facts:
    """Store and query explicit facts, scoped to one Memory book."""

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
            UNIQUE(book, subject, key, value, source, version, line))""")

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

    def list_facts(self, subject, key):
        """Return facts for (subject, key) as a list of dicts ordered by id."""
        cur = self.db.execute(
            "SELECT id,book,subject,key,value,source,version,line,recorded_utc "
            "FROM facts WHERE book=? AND subject=? AND key=? ORDER BY id",
            (self.book, subject, key))
        columns = [column[0] for column in cur.description]
        return [dict(zip(columns, row)) for row in cur.fetchall()]