# SPDX-License-Identifier: AGPL-3.0-only
"""Copy a prepared demo notebook, never the source SQLite file or its request history."""
from contextlib import closing
from pathlib import Path
import sqlite3
from uuid import uuid4

from . import email_address
from ..report_queue import preferences
from ..store import Store
from ..versions import Versions

# Deliberately omit credentials, account state, requests, calls, feedback,
# note history, private wishes, unreferenced sources and model preferences.
CHAT = {
    "chat_sessions": "session created",
    "chat_messages": "session num role text created",
    "chat_replacements": "old_ref new_ref user_ref",
    "chat_documents": "num name version message",
    "chat_papers": "paper_id url title full num authors year journal doi abstract source accessed",
    "sources": "name version body",
}
HISTORY = {
    "report_versions": "number snapshot operation digest change triggers cost_rub elapsed_ms last_id created",
    "report_fragments": "number ordinal ref offset length text checksum",
}


def tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def columns(db, table):
    return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def check_empty(db):
    protected = set(CHAT) | set(HISTORY) | {"chat_threads", "reports", "model_calls", "editor_runs",
                                           "claims", "tool_calls", "facts", "decisions"}
    for table in protected & tables(db):
        if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            raise ValueError("Аккаунт уже содержит данные. Нужен пустой аккаунт.")


def copy_rows(src, dest, table, names, old, new, *, where="", key="book", target="book"):
    existing = columns(src, table)
    fields = ",".join(name for name in names.split() if name in existing)
    rows = src.execute(f"SELECT {fields} FROM {table} WHERE {key}=? {where} ORDER BY rowid", (old,))
    marks = ",".join("?" for _ in range(fields.count(",")+2))
    dest.executemany(f"INSERT INTO {table}({target},{fields}) VALUES({marks})", ((new,*r) for r in rows))


def copy_chats(src, store, old, mapping):
    db = store.db
    names = tables(src)
    for table, fields in CHAT.items():
        if table not in names:
            continue
        where = ""
        if table == "chat_documents":
            where = """AND EXISTS(SELECT 1 FROM chat_messages m WHERE m.book=chat_documents.book
                       AND m.ref=chat_documents.message)"""
        if table in ("sources","chat_papers"):
            if "chat_documents" not in names:
                continue
            link = ("d.name=sources.name AND d.version=sources.version" if table == "sources"
                    else "d.num=chat_papers.num")
            where = f"""AND EXISTS(SELECT 1 FROM chat_documents d JOIN chat_messages m
                        ON m.book=d.book AND m.ref=d.message WHERE d.book={table}.book AND {link})"""
        copy_rows(src,db,table,fields,old,store.book,where=where)
    thread_fields = columns(src, "chat_threads")
    for session in store.sessions():
        original = src.execute("SELECT * FROM chat_threads WHERE book=? AND session=?",
                               (old,session)).fetchone() if thread_fields else None
        row = dict(original) if original else {}
        args = (store.book,session,str(uuid4()),row.get("title"),row.get("manual",0))
        if "report" in columns(db, "chat_threads"):
            source_id = row.get("report",old)
            if source_id is not None and source_id not in mapping:
                # A chat can reserve an unpublished report ID. Never reuse a foreign ID.
                mapping[source_id] = "r-"+uuid4().hex
            db.execute("INSERT INTO chat_threads(book,session,id,title,manual,report) VALUES(?,?,?,?,?,?)",
                       (*args,mapping.get(source_id)))
        else:
            db.execute("INSERT INTO chat_threads(book,session,id,title,manual) VALUES(?,?,?,?,?)", args)


def copy_reports(src, store, old, versions):
    db = store.db
    modern = "reports" in tables(db)
    if "report_id" in columns(src,"report_versions"):
        key = "report_id"
        catalog = {row["id"]:dict(row) for row in src.execute("SELECT * FROM reports WHERE owner=?", (old,))}
    else:
        key, catalog = "book", {old:{}}
    if not catalog or (not modern and len(catalog)>1):
        raise ValueError("Проверьте наличие отчёта и поддержку нескольких отчётов")
    mapping = {rid:store.book if rid==old or len(catalog)==1 else "r-"+uuid4().hex for rid in catalog}
    copy_chats(src, store, old, mapping)
    count = 0
    for rid, meta in catalog.items():
        destination = mapping[rid]
        for table, fields in HISTORY.items():
            copy_rows(src,db,table,fields,rid,destination,key=key,target="report_id" if modern else "book")
        if modern:
            versions.report_id = destination
        history = versions.history()
        if not history:
            raise ValueError("Нет готовых версий отчёта")
        for version in history:
            for ref in version.triggers:
                store.source(ref)
            for fragment in version.fragments:
                versions.open_source(fragment)
        if modern:
            db.execute("""INSERT INTO reports(id,owner,title,created,archived,manual)
                          VALUES(?,?,?,?,?,?)""",
                       (destination,store.book,meta.get("title",history[-1].report.title),
                        meta.get("created",history[0].created),meta.get("archived",0),meta.get("manual",0)))
        db.execute("""INSERT INTO report_options(book,enabled) VALUES(?,1)
                      ON CONFLICT(book) DO UPDATE SET enabled=1""", (destination,))
        count += len(history)
    return dict(chats=len(store.sessions()),reports=len(catalog),versions=count)


def seed(accounts, email, source):
    """Populate an invited or active account without activating it or changing its budget."""
    with accounts.db() as index:
        row = index.execute("SELECT * FROM accounts WHERE email=? AND blocked=0",
                            (email_address(email),)).fetchone()
        if not row:
            raise ValueError("Сначала пригласите пользователя или проверьте адрес и статус аккаунта")
        target, book = accounts.path(row), row["book"]
    source = Path(source).resolve(strict=True)
    if target.exists():
        if target.samefile(source):
            raise ValueError("Источник совпадает с аккаунтом назначения")
        with closing(sqlite3.connect(target.resolve().as_uri()+"?mode=ro",uri=True)) as existing:
            check_empty(existing)
    with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True)) as src:
        src.row_factory = sqlite3.Row
        src.execute("PRAGMA trusted_schema=OFF")
        src.execute("BEGIN")
        if not {"chat_messages","chat_sessions",*HISTORY} <= tables(src):
            raise ValueError("Нужна подготовленная база с чатами и отчётом")
        books = src.execute("SELECT book FROM chat_sessions UNION SELECT book FROM chat_messages").fetchall()
        if len(books)!=1 or not src.execute("SELECT 1 FROM chat_messages LIMIT 1").fetchone():
            raise ValueError("В исходной базе должна быть одна непустая тетрадь")
        with closing(Store(target,book)) as store:
            versions = Versions(store)
            preferences(store)
            with store.db:
                store.db.execute("BEGIN IMMEDIATE")
                check_empty(store.db)
                return copy_reports(src,store,books[0][0],versions)
