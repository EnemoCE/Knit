# SPDX-License-Identifier: AGPL-3.0-only
"""Append-only chat journal. Addresses are local to a book."""
import os
import json
import re
import time
import sqlite3
import logging
from pathlib import Path
from uuid import uuid4

from . import journal, spend

from knit.memory import Memory


class Store:
    def __init__(self, path=None, book=None):
        path = Path(path or os.getenv("KNIT_DB", "runs/knit.sqlite"))
        path.parent.mkdir(parents=True, exist_ok=True)
        self.track_spend = str(path) != ":memory:" and (
            Path("runs").resolve() in path.resolve().parents or
            path.resolve() == Path(os.getenv("KNIT_DB", "runs/knit.sqlite")).resolve())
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
            CREATE TABLE IF NOT EXISTS chat_papers(
                book TEXT, paper_id TEXT, url TEXT, title TEXT, full INTEGER, num INTEGER,
                PRIMARY KEY(book,paper_id), UNIQUE(book,num));
            CREATE TABLE IF NOT EXISTS paper_retries(
                book TEXT, paper_id TEXT, metadata TEXT, PRIMARY KEY(book,paper_id));
            CREATE TABLE IF NOT EXISTS tool_calls(
                book TEXT, user_ref TEXT, name TEXT, input TEXT, output TEXT,
                elapsed_ms INTEGER, error TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS model_calls(
                book TEXT, caller TEXT, model TEXT, request TEXT, response TEXT,
                input_tokens INTEGER, output_tokens INTEGER, reasoning_tokens INTEGER,
                cost_rub REAL, elapsed_ms INTEGER, error TEXT, user_ref TEXT, reply_ref TEXT,
                created TEXT DEFAULT CURRENT_TIMESTAMP);
        """)
        # Preserve early T1 journals that predate the currency suffix.
        if any(col[1] == "cost" for col in self.db.execute("PRAGMA table_info(model_calls)")):
            self.db.execute("ALTER TABLE model_calls RENAME COLUMN cost TO cost_rub")

        journal.migrate(self.db)
        self.db.execute("""CREATE INDEX IF NOT EXISTS spend_totals ON model_calls
                        (cost_rub,stage,caller,error,input_tokens,output_tokens,balance_rub,started_ms,elapsed_ms)""")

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
            WHERE book=? AND message=? AND num NOT IN
              (SELECT num FROM chat_papers WHERE book=chat_documents.book)
            ORDER BY num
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

    def paper(self, key):
        row = self.db.execute("""
            SELECT num,title,url,full FROM chat_papers WHERE book=? AND (paper_id=? OR 'd'||num=?)
        """, (self.book, key, key)).fetchone()
        if row:
            num, title, url, full = row
            ref = f"d{num}"
            body = self.source(ref)[0]
            return dict(ref=ref, title=title, url=url, full=bool(full), text=body, text_chars=len(body))

    def retry_paper(self, key):
        row = self.db.execute("""
            SELECT metadata FROM paper_retries JOIN chat_papers USING(book,paper_id)
            WHERE book=? AND (paper_id=? OR 'd'||num=?)
        """, (self.book, key, key)).fetchone()
        return json.loads(row[0]) if row else None

    def save_paper(self, user_ref, paper):
        key = paper["id"]
        # Another task may have saved the same article while this one awaited HTTP.
        existing = self.paper(key)
        if existing and (existing["full"] or not paper["full"]):
            return existing
        name = "paper-" + key
        body = "\n".join(str(paper[k]) for k in ("title", "authors", "year", "journal",
                                                  "url", "abstract", "body") if paper.get(k))
        version = self.memory.put(name, body)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            previous = self.paper(key)
            if previous and not previous["full"] and paper["full"]:
                self.db.execute("UPDATE chat_documents SET version=? WHERE book=? AND num=?",
                                (version, self.book, previous["ref"][1:]))
                self.db.execute("UPDATE chat_papers SET full=1 WHERE book=? AND paper_id=?", (self.book, key))
                self.db.execute("DELETE FROM paper_retries WHERE book=? AND paper_id=?", (self.book, key))
            elif not previous:
                if paper.get("warning"):
                    self.db.execute("INSERT INTO paper_retries VALUES(?,?,?)",
                                    (self.book, key, journal.pack(dict(paper, full=True))))
                num = self.db.execute(
                    "SELECT coalesce(max(num),0)+1 FROM chat_documents WHERE book=?",
                    (self.book,)).fetchone()[0]
                self.db.execute("INSERT INTO chat_documents(book,num,name,version,message) VALUES(?,?,?,?,?)",
                                (self.book, num, name, version, user_ref))
                self.db.execute("INSERT INTO chat_papers VALUES(?,?,?,?,?,?)",
                                (self.book, key, paper["url"], paper["title"], paper["full"], num))
        return self.paper(key)

    def finish(self, session, user_ref, model, messages, reply, usage, elapsed_ms, error=None,
               *, caller="chat", ttft_ms=None, finish_reason=None, meta=None,
               state_read=None, tools=None, visible_prefix=""):
        """Keep intermediate calls in the journal, only final answers in the transcript."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            ref = None
            if not error and caller == "chat" and finish_reason != "tool_calls":
                ref = self._append(session, "assistant", visible_prefix + reply)
            if meta is None:
                meta = journal.metadata(uuid4().hex, messages, temperature=None, max_tokens=None,
                                        started_ms=round(time.time()*1000) - elapsed_ms)
            outcome = journal.outcome(error)
            if outcome in ("timeout", "error") and not usage and (
                    reply or ttft_ms is not None or error in ("cancelled", "KeyboardInterrupt")):
                outcome = "interrupted"
            journal.insert(self.db, "model_calls", book=self.book, caller=caller, model=model,
                           request=journal.pack(messages), response=reply,
                           input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
                           reasoning_tokens=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
                           cost_rub=usage.get("cost_rub", usage.get("cost")), elapsed_ms=elapsed_ms,
                           error=error, user_ref=user_ref, reply_ref=ref, ttft_ms=ttft_ms,
                           finish_reason=finish_reason, kind=caller, outcome=outcome,
                           state_read=journal.pack(state_read or {}),
                           state_written=journal.pack({"message": ref} if ref else {}),
                           stage=os.getenv("KNIT_STAGE", "dev"),
                           cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                           balance_rub=usage.get("balance") if isinstance(usage.get("balance"), (int, float)) else None,
                           tools=journal.pack(tools or []), **meta)
        if self.track_spend:
            try:
                spend.refresh()
            except (sqlite3.Error, OSError) as exc:
                logging.getLogger(__name__).warning("Сводка расходов не обновлена (%s)", type(exc).__name__)
        return ref
