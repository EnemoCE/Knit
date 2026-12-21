# SPDX-License-Identifier: AGPL-3.0-only
"""Notebook-owned reports. Messages and source addresses stay scoped to the notebook."""
import json
from uuid import uuid4


def setup(store):
    """The first report keeps the notebook's old URL and every historical version ID."""
    db = store.db
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='reports'").fetchone():
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "reports" in tables:
            return
        db.execute("""CREATE TABLE reports(id TEXT PRIMARY KEY, owner TEXT NOT NULL, title TEXT NOT NULL,
                   created TEXT DEFAULT CURRENT_TIMESTAMP, archived INTEGER NOT NULL DEFAULT 0,
                   manual INTEGER NOT NULL DEFAULT 0)""")
        db.execute("CREATE INDEX reports_owner ON reports(owner,archived)")
        if "chat_threads" in tables and "report" not in {r[1] for r in db.execute("PRAGMA table_info(chat_threads)")}:
            db.execute("ALTER TABLE chat_threads ADD COLUMN report TEXT")
            db.execute("UPDATE chat_threads SET report=book")
        if "chat_threads" in tables:
            db.execute("CREATE INDEX threads_report ON chat_threads(book,report)")
        # SQLite preserves constraints, rowids and primary keys when renaming a column.
        # The read-only alias keeps earlier reporting and analysis queries operational.
        for table in ("report_versions", "report_fragments", "editor_runs"):
            if table in tables and "report_id" not in {r[1] for r in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"ALTER TABLE {table} RENAME COLUMN book TO report_id")
                db.execute(f"ALTER TABLE {table} ADD COLUMN book TEXT AS (report_id) VIRTUAL")
        if "report_versions" in tables:
            for book, raw, created in db.execute("""SELECT report_id,snapshot,created FROM report_versions
                    WHERE (report_id,number) IN (
                        SELECT report_id,max(number) FROM report_versions GROUP BY report_id)"""):
                db.execute("INSERT INTO reports(id,owner,title,created) VALUES(?,?,?,?)",
                           (book,book,json.loads(raw)["title"],created))


def select(store, report_id):
    """Resolve a published report or the reserved ID of a chat awaiting its first update."""
    if not isinstance(report_id,str) or not report_id:
        raise ValueError("Отчёт не найден")
    row = store.db.execute("SELECT owner,archived FROM reports WHERE id=?", (report_id,)).fetchone()
    if row:
        if row[0] != store.book or row[1]:
            raise ValueError("Отчёт недоступен")
    elif report_id != store.book and not store.db.execute(
            "SELECT 1 FROM chat_threads WHERE book=? AND report=?", (store.book,report_id)).fetchone():
        raise ValueError("Отчёт недоступен")
    store.report_id = report_id
    return report_id


def for_thread(store, thread):
    row = store.db.execute("SELECT report FROM chat_threads WHERE book=? AND id=?",
                           (store.book,thread)).fetchone()
    return row[0] if row else None


def for_session(store, session):
    row = store.db.execute("SELECT report FROM chat_threads WHERE book=? AND session=?",
                           (store.book,session)).fetchone()
    return row[0] if row else None


def reserve(store):
    if not store.db.execute("""SELECT 1 FROM chat_threads WHERE book=? UNION ALL
                               SELECT 1 FROM reports WHERE id=? LIMIT 1""",(store.book,store.book)).fetchone():
        return store.book
    return "r-"+uuid4().hex


def list_reports(store):
    from .report_size import saved
    from .versions import Versions
    Versions(store)
    rows = store.db.execute("""SELECT r.id,r.title,v.created,v.number,
            (SELECT count(*) FROM chat_threads WHERE book=r.owner AND report=r.id)
        FROM reports r JOIN report_versions v ON v.report_id=r.id
        WHERE owner=? AND archived=0 AND v.number=(
            SELECT max(number) FROM report_versions WHERE report_id=r.id)
        ORDER BY v.created DESC, r.id""", (store.book,))
    return [dict(id=key, title=title, updated=updated, chats=count, version=number,
                 size=saved(store.db,store.book,number,report_id=key).label())
            for key,title,updated,number,count in rows]


def rename(store, report_id, title):
    if not isinstance(title,str) or not title.strip() or len(title.strip())>160 or len(title.strip().splitlines())!=1:
        raise ValueError("Нужно название в одну строку до 160 знаков")
    with store.db:
        if not store.db.execute("""UPDATE reports SET title=?,manual=1 WHERE id=? AND owner=? AND archived=0""",
                                (title.strip(),report_id,store.book)).rowcount:
            raise ValueError("Отчёт недоступен")


def archive(store, report_id):
    from .report_queue import busy
    if busy(store, report_id):
        raise ValueError("Дождитесь окончания обновления отчёта")
    with store.db:
        if not store.db.execute("UPDATE reports SET archived=1 WHERE id=? AND owner=? AND archived=0",
                                (report_id,store.book)).rowcount:
            raise ValueError("Отчёт недоступен")
        store.db.execute("UPDATE chat_threads SET report=NULL WHERE book=? AND report=?", (store.book,report_id))


def bind(store, thread, report_id, confirmed=None):
    """Return a positive cost-confirmation count, or zero once binding is complete."""
    from . import report_queue as queue
    from .versions import Versions
    Versions(store)
    queue.preferences(store)
    if not isinstance(report_id,str) or not report_id:
        raise ValueError("Выберите отчёт")
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        row = store.db.execute("SELECT session,report FROM chat_threads WHERE book=? AND id=?",
                               (store.book,thread)).fetchone()
        if not row:
            raise ValueError("Сначала отправьте сообщение в этом чате")
        session, old = row
        if old and queue.busy(store, old):
            raise ValueError("Дождитесь окончания обновления отчёта")
        if report_id == "off":
            target = None
        elif report_id == "new":
            target = old if old and not store.db.execute(
                "SELECT 1 FROM reports WHERE id=?", (old,)).fetchone() else "r-"+uuid4().hex
        else:
            target = report_id
        if target and target != old and report_id != "new" and not store.db.execute(
                "SELECT 1 FROM reports WHERE owner=? AND id=? AND archived=0",
                (store.book,target)).fetchone():
            raise ValueError("Отчёт ещё не опубликован")
        pending = list(queue.pending(store,session=session,report_id=target)) if target else []
        if pending and (type(confirmed) is not int or confirmed != len(pending)):
            return len(pending)
        store.db.execute("UPDATE chat_threads SET report=? WHERE book=? AND session=?",
                         (target,store.book,session))
        if old:
            store.db.execute("DELETE FROM report_catchups WHERE report_id=? AND session=?", (old,session))
        if target:
            store.db.execute("""INSERT OR IGNORE INTO report_options(book,offer,batch)
                SELECT ?,offer,batch FROM report_options WHERE book=?""", (target,store.book))
            store.db.execute("""INSERT INTO report_options(book,enabled) VALUES(?,1)
                ON CONFLICT(book) DO UPDATE SET enabled=1""", (target,))
            if pending:
                store.db.execute("INSERT OR REPLACE INTO report_catchups VALUES(?,?,?)",
                                 (target,session,pending[-1][0]))
        store.report_id = target or ""
    return 0
