# SPDX-License-Identifier: AGPL-3.0-only
"""Append-only chat journal. Addresses are local to a book."""
import json
import os
import re
from pathlib import Path

from knit.memory import Memory


class Store:
    def __init__(self, path=None, book=None):
        path = Path(path or os.getenv("KNIT_DB", "runs/knit.sqlite"))
        path.parent.mkdir(parents=True, exist_ok=True)
        self.book = book or os.getenv("KNIT_BOOK", "default")
        self.memory = Memory(path, self.book)
        self.db = self.memory.db
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS chat_sessions(
                book TEXT, session INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(book, session));
            CREATE TABLE IF NOT EXISTS chat_messages(
                book TEXT, session INTEGER, num INTEGER, role TEXT, text TEXT,
                ref TEXT GENERATED ALWAYS AS ('s' || session || '.' || num),
                created TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(book, session, num), UNIQUE(book, ref));
            CREATE TABLE IF NOT EXISTS chat_documents(
                book TEXT, num INTEGER, name TEXT, version INTEGER, message TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(book, num));
            CREATE TABLE IF NOT EXISTS model_calls(
                book TEXT, caller TEXT, model TEXT, request TEXT, response TEXT,
                input_tokens INTEGER, output_tokens INTEGER, reasoning_tokens INTEGER,
                cost_rub REAL, elapsed_ms INTEGER, error TEXT, user_ref TEXT, reply_ref TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP);
        """)
        # Preserve early T1 journals that predate the currency suffix.
        if any(col[1] == "cost" for col in self.db.execute("PRAGMA table_info(model_calls)")):
            self.db.execute("ALTER TABLE model_calls RENAME COLUMN cost TO cost_rub")

    def close(self):
        self.memory.close()

    def sessions(self):
        return [r[0] for r in self.db.execute(
            "SELECT session FROM chat_sessions WHERE book=? ORDER BY session DESC",
            (self.book,))]

    def new_session(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            number = self.db.execute(
                "SELECT coalesce(max(session),0)+1 FROM chat_sessions WHERE book=?",
                (self.book,)).fetchone()[0]
            self.db.execute("INSERT INTO chat_sessions(book,session) VALUES(?,?)",
                            (self.book, number))
            return number

    def history(self, session):
        return self.db.execute(
            "SELECT ref,role,text FROM chat_messages WHERE book=? AND session=? ORDER BY num",
            (self.book, session)).fetchall()

    def _append(self, session, role, text):
        if not self.db.execute("SELECT 1 FROM chat_sessions WHERE book=? AND session=?",
                               (self.book, session)).fetchone():
            raise ValueError("Нет такой сессии")
        num = self.db.execute(
            "SELECT coalesce(max(num),0)+1 FROM chat_messages WHERE book=? AND session=?",
            (self.book, session)).fetchone()[0]
        self.db.execute("INSERT INTO chat_messages(book,session,num,role,text) VALUES(?,?,?,?,?)",
                        (self.book, session, num, role, text))
        return f"s{session}.{num}"

    def ask(self, session, text, files=()):
        # Memory.put owns its transaction. Pin the returned version even if
        # another upload under the same name arrives before we assign dN.
        documents = [(name, self.memory.put(name, body)) for name, body in files]
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            ref = self._append(session, "user", text)
            for name, version in documents:
                self.db.execute("""
                    INSERT INTO chat_documents(book,num,name,version,message)
                    SELECT ?,coalesce(max(num),0)+1,?,?,? FROM chat_documents WHERE book=?
                """, (self.book, name, version, ref, self.book))
            return ref

    def _body(self, name, version):
        for number, body in self.memory.history(name):
            if number == version:
                return body
        raise ValueError(f"Нет версии материала {name}@{version}")

    def materials(self, ref):
        rows = self.db.execute("""
            SELECT 'd'||num,name,version FROM chat_documents
            WHERE book=? AND message=? ORDER BY num
        """, (self.book, ref))
        return [(address, name, self._body(name, version)) for address, name, version in rows]

    def local_reply(self, session, text):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            return self._append(session, "assistant", text)

    def source(self, ref):
        """Return (original text, [(address, role, text), ...]) for the editor."""
        if re.fullmatch(r"d[1-9][0-9]*", ref):
            row = self.db.execute("""
                SELECT name,version,message FROM chat_documents
                WHERE book=? AND num=?
            """, (self.book, ref[1:])).fetchone()
            if not row:
                raise ValueError(f"Источник {ref} не существует")
            name, version, ref = row
            body = self._body(name, version)
        else:
            body = None
        row = self.db.execute(
            "SELECT session,num,role,text FROM chat_messages WHERE book=? AND ref=?",
            (self.book, ref)).fetchone()
        if not row:
            raise ValueError(f"Источник {ref} не существует")
        session, num, role, text = row
        start = num if role == "user" else num - 1
        exchange = self.db.execute("""
            SELECT ref,role,text FROM chat_messages WHERE book=? AND session=?
            AND ((num=? AND role='user') OR (num=? AND role='assistant')) ORDER BY num
        """, (self.book, session, start, start + 1)).fetchall()
        return text if body is None else body, exchange

    def finish(self, session, user_ref, model, messages, reply, usage, elapsed_ms, error=None):
        """Commit a complete answer and its accounting together, or just a failed call."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            ref = None
            if not error:
                ref = self._append(session, "assistant", reply)
            self.db.execute("""
                INSERT INTO model_calls(book,caller,model,request,response,input_tokens,
                    output_tokens,reasoning_tokens,cost_rub,elapsed_ms,error,user_ref,reply_ref)
                VALUES(?,'chat',?,?,?,?,?,?,?,?,?,?,?)
            """, (self.book, model, json.dumps(messages, ensure_ascii=False), reply,
                  usage.get("prompt_tokens"), usage.get("completion_tokens"),
                  (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                  usage.get("cost"), elapsed_ms, error, user_ref, ref))
            return ref
