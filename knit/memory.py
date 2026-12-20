# SPDX-License-Identifier: AGPL-3.0-only
import sqlite3


class Memory:
    def __init__(self, path, book):
        self.book = book
        self.db = sqlite3.connect(path, timeout=5)
        self.db.execute("""CREATE TABLE IF NOT EXISTS sources(
            book TEXT, name TEXT, version INTEGER, body TEXT,
            PRIMARY KEY(book,name,version))""")

    def put(self, name, body):
        if not name.strip() or not body.strip():
            raise ValueError("empty source")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            last = self.db.execute(
                "SELECT version,body FROM sources WHERE book=? AND name=? "
                "ORDER BY version DESC LIMIT 1", (self.book, name)).fetchone()
            if last and last[1] == body:
                return last[0]
            version = last[0] + 1 if last else 1
            self.db.execute("INSERT INTO sources VALUES (?,?,?,?)",
                            (self.book, name, version, body))
            return version

    def current(self):
        return self.db.execute(
            "SELECT name,version,body FROM sources s WHERE book=? AND version="
            "(SELECT MAX(version) FROM sources WHERE book=s.book AND name=s.name) "
            "ORDER BY name", (self.book,)).fetchall()

    def history(self, name):
        return self.db.execute(
            "SELECT version,body FROM sources WHERE book=? AND name=? ORDER BY version",
            (self.book, name)).fetchall()

    def close(self):
        self.db.close()
