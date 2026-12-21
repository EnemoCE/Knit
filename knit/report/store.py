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

from . import journal, spend, accounts

from knit.memory import Memory


def preview(question):
    text = " ".join(question.split())
    return text[:47].rstrip() + "…" if len(text) > 48 else text or "Новый чат"


class Exchange(list):
    """Keep (ref, role, text) triples stable for existing report readers."""
    replaced_by = None
    replaces = None
    status = "active"


class Store:
    def __init__(self, path=None, book=None):
        personal = path is None and accounts.enabled()
        if personal:
            identity = accounts.owner()
            if book is not None and book != identity.book:
                raise PermissionError("Тетрадь недоступна")
            path, book = identity.path, identity.book
        path = Path(path or os.getenv("KNIT_DB", "runs/knit.sqlite"))
        path.parent.mkdir(parents=True, exist_ok=True)
        self.track_spend = str(path) != ":memory:" and (
            accounts.enabled() or Path("runs").resolve() in path.resolve().parents or
            path.resolve() == Path(os.getenv("KNIT_DB", "runs/knit.sqlite")).resolve())
        self.book = book or os.getenv("KNIT_BOOK", "default")
        self.report_id = self.book
        self.memory = Memory(path, self.book)
        self.db = self.memory.db
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS chat_sessions(
                book TEXT, session INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(book, session));
            CREATE TABLE IF NOT EXISTS chat_threads(
                book TEXT, session INTEGER, id TEXT NOT NULL, title TEXT,
                manual INTEGER DEFAULT 0, PRIMARY KEY(book,session), UNIQUE(book,id));
            CREATE TABLE IF NOT EXISTS chat_feedback(
                id TEXT PRIMARY KEY, book TEXT, step_id TEXT, value INTEGER, comment TEXT);
            CREATE TABLE IF NOT EXISTS chat_replacements(
                book TEXT, old_ref TEXT, new_ref TEXT, user_ref TEXT,
                PRIMARY KEY(book,old_ref), UNIQUE(book,new_ref));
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
        # Keep citation data separate from immutable article text and quote offsets.
        fields = {r[1] for r in self.db.execute("PRAGMA table_info(chat_papers)")}
        for field in ("authors","year","journal","doi","abstract","source","accessed"):
            if field not in fields:
                try:
                    self.db.execute(f"ALTER TABLE chat_papers ADD COLUMN {field} TEXT")
                except sqlite3.OperationalError:
                    if field not in {r[1] for r in self.db.execute("PRAGMA table_info(chat_papers)")}:
                        raise
        from . import reports
        reports.setup(self)
        if self.db.execute("""SELECT 1 FROM chat_sessions s LEFT JOIN chat_threads t USING(book,session)
                              WHERE s.book=? AND t.id IS NULL LIMIT 1""", (self.book,)).fetchone():
            self.migrate_threads()
        self.db.execute("""CREATE INDEX IF NOT EXISTS spend_totals ON model_calls
                        (cost_rub,stage,caller,error,input_tokens,output_tokens,balance_rub,started_ms,elapsed_ms)""")

    def close(self):
        self.memory.close()

    def sessions(self):
        return [r[0] for r in self.db.execute(
            "SELECT session FROM chat_sessions WHERE book=? ORDER BY session DESC",
            (self.book,))]

    def migrate_threads(self):
        # Also expose chats created before Chainlit thread IDs were recorded.
        with self.db:
            self.db.execute("""
                INSERT OR IGNORE INTO chat_threads(book,session,id,report)
                SELECT book,session,lower(hex(randomblob(16))),book FROM chat_sessions s
                WHERE book=? AND NOT EXISTS (SELECT 1 FROM chat_threads t
                    WHERE t.book=s.book AND t.session=s.session)
            """, (self.book,))

    def threads(self):
        rows = self.db.execute("""
            SELECT t.id, t.session, t.title, max(m.created), substr(first.text,1,100)
            FROM chat_sessions s JOIN chat_threads t USING(book,session)
            JOIN chat_messages m USING(book,session)
            JOIN chat_messages first ON first.book=s.book AND first.session=s.session AND first.num=1
            WHERE s.book=? GROUP BY t.id ORDER BY max(m.rowid) DESC
        """, (self.book,))
        return [(uid, n, title or preview(question or ""), created)
                for uid, n, title, created, question in rows]

    def rename(self, thread_id, title, *, manual=True):
        if not title.strip():
            raise ValueError("Нужно название чата")
        with self.db:
            return self.db.execute("""
                UPDATE chat_threads SET title=?, manual=?
                WHERE book=? AND id=? AND (manual=0 OR ?)
            """, (title.strip(), manual, self.book, thread_id, manual)).rowcount == 1

    def new_session(self, thread_id=None):
        from . import reports
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            report_id = reports.reserve(self)
            number = self.db.execute(
                "SELECT coalesce(max(session),0)+1 FROM chat_sessions WHERE book=?",
                (self.book,)).fetchone()[0]
            self.db.execute("INSERT INTO chat_sessions(book,session) VALUES(?,?)",
                            (self.book, number))
            self.db.execute("INSERT INTO chat_threads(book,session,id,report) VALUES(?,?,?,?)",
                            (self.book, number, thread_id or str(uuid4()), report_id))
            return number

    def history(self, session):
        return self.db.execute(
            """SELECT ref,role,text FROM chat_messages m WHERE book=? AND session=?
               AND NOT EXISTS(SELECT 1 FROM chat_replacements r
                   WHERE r.book=m.book AND r.old_ref=m.ref) ORDER BY num""",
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
        metadata = {}
        if re.fullmatch(r"d[1-9][0-9]*", ref):
            row = self.db.execute("""
                SELECT name,version,message FROM chat_documents
                WHERE book=? AND num=?
            """, (self.book, ref[1:])).fetchone()
            if not row:
                raise ValueError(f"Источник {ref} не существует")
            paper = self.db.execute("""SELECT title,authors,year,journal,doi,url,abstract,source,accessed,full
                FROM chat_papers WHERE book=? AND num=?""",(self.book,ref[1:])).fetchone()
            if paper:
                metadata = dict(zip(("title","authors","year","journal","doi","url","abstract","source","accessed"),
                                    (v or "" for v in paper[:-1])))
                metadata["full"] = bool(paper[-1])
            name, version, ref = row
            metadata["name"] = name
            body = self._body(name, version)
        else:
            body = None
        row = self.db.execute(
            "SELECT session,num,role,text,created FROM chat_messages WHERE book=? AND ref=?",
            (self.book, ref)).fetchone()
        if not row:
            raise ValueError(f"Источник {ref} не существует")
        session, num, role, text, created = row
        # Multiple answers may point back to the same user message. A link to
        # an old answer must preserve the original text, including for hashes.
        if role == "user":
            exchange = [(ref, role, text)]
            following = self.db.execute("""
                SELECT ref,role,text FROM chat_messages m WHERE book=? AND session=? AND num>?
                AND NOT EXISTS(SELECT 1 FROM chat_replacements r
                    WHERE r.book=m.book AND r.old_ref=m.ref) ORDER BY num LIMIT 1
            """, (self.book, session, num)).fetchone()
            if following and following[1] == "assistant":
                exchange.append(following)
        else:
            exchange = self.db.execute("""
                SELECT ref,role,text FROM chat_messages WHERE book=? AND session=?
                AND role='user' AND num<? ORDER BY num DESC LIMIT 1
            """, (self.book, session, num)).fetchall()
            exchange.append((ref, role, text))
        exchange = Exchange(exchange)
        exchange.metadata = dict(metadata, created=created, role=role)
        if exchange[-1][1] == "assistant":
            address = exchange[-1][0]
            prev = self.db.execute("SELECT old_ref FROM chat_replacements WHERE book=? AND new_ref=?",
                                   (self.book, address)).fetchone()
            exchange.replaces = prev[0] if prev else None
            while row := self.db.execute("SELECT new_ref FROM chat_replacements WHERE book=? AND old_ref=?",
                                         (self.book, address)).fetchone():
                address = exchange.replaced_by = row[0]
                exchange.status = "replaced"
        return text if body is None else body, exchange

    def paper(self, key):
        row = self.db.execute("""
            SELECT num,title,url,full,source FROM chat_papers WHERE book=? AND (paper_id=? OR 'd'||num=?)
        """, (self.book, key, key)).fetchone()
        if row:
            num, title, url, full, origin = row
            ref = f"d{num}"
            body = self.source(ref)[0]
            return dict(ref=ref, title=title, url=url, full=bool(full), text=body, text_chars=len(body),
                        **({"source":origin} if origin else {}))

    def retry_paper(self, key):
        row = self.db.execute("""
            SELECT metadata FROM paper_retries JOIN chat_papers USING(book,paper_id)
            WHERE book=? AND (paper_id=? OR 'd'||num=?)
        """, (self.book, key, key)).fetchone()
        return json.loads(row[0]) if row else None

    def update_citation(self, paper):
        fields = tuple(str(paper.get(k) or "") for k in ("authors","year","journal","doi","abstract","source","accessed"))
        self.db.execute("""UPDATE chat_papers SET authors=coalesce(nullif(?,''),authors,''),
            year=coalesce(nullif(?,''),year,''), journal=coalesce(nullif(?,''),journal,''),
            doi=coalesce(nullif(?,''),doi,''), abstract=coalesce(nullif(?,''),abstract,''),
            source=coalesce(nullif(?,''),source), accessed=coalesce(nullif(?,''),accessed)
            WHERE book=? AND paper_id=?""", (*fields,self.book,paper["id"]))

    def save_paper(self, user_ref, paper):
        key = paper["id"]
        # Another task may have saved the same article while this one awaited HTTP.
        existing = self.paper(key)
        if existing and (existing["full"] or not paper["full"]):
            with self.db:
                self.update_citation(paper)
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
                self.db.execute("INSERT INTO chat_papers(book,paper_id,url,title,full,num) VALUES(?,?,?,?,?,?)",
                                (self.book, key, paper["url"], paper["title"], paper["full"], num))
            self.update_citation(paper)
        return self.paper(key)

    def finish(self, session, user_ref, model, messages, reply, usage, elapsed_ms, error=None,
               *, caller="chat", ttft_ms=None, finish_reason=None, meta=None,
               state_read=None, tools=None, replace_ref=None, state_written=None, visible_prefix=""):
        """Keep intermediate calls in the journal, only final answers in the transcript."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            ref = None
            if not error and caller == "chat" and finish_reason != "tool_calls":
                if replace_ref:
                    last = self.history(session)[-2:]
                    if [(r, kind) for r, kind, _ in last] != [
                            (user_ref, "user"), (replace_ref, "assistant")]:
                        raise ValueError("Заменить можно только последний ответ")
                ref = self._append(session, "assistant", visible_prefix + reply)
                if replace_ref:
                    self.db.execute("INSERT INTO chat_replacements VALUES(?,?,?,?)",
                                    (self.book, replace_ref, ref, user_ref))
            if ref:
                state_written = {"message": ref}
                if replace_ref:
                    state_written["replaces"] = replace_ref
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
                           state_written=journal.pack(state_written or {}),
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
