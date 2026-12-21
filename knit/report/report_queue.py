# SPDX-License-Identifier: AGPL-3.0-only
"""Serialized catch-up and live editing for one notebook across all its chats."""
import asyncio
import json
import logging
from contextlib import closing
from uuid import uuid4
from weakref import WeakValueDictionary

from .chat import local_question, model_client
from .editor import edit, setup
from .store import Store
from . import accounts, fact_options

_locks = WeakValueDictionary()
_tasks = set()


def preferences(store):
    setup(store)
    store.db.execute("""CREATE TABLE IF NOT EXISTS report_options(
        book TEXT PRIMARY KEY, enabled INTEGER DEFAULT 0, offer INTEGER DEFAULT 1,
        batch INTEGER DEFAULT 1, catch_up INTEGER DEFAULT 0)""")
    store.db.execute("""CREATE TABLE IF NOT EXISTS report_dismissals(
        book TEXT, thread_id TEXT, PRIMARY KEY(book, thread_id))""")
    with store.db:
        store.db.execute("INSERT OR IGNORE INTO report_options(book) VALUES(?)", (store.book,))
    return dict(zip(("enabled", "offer", "batch", "catch_up"), store.db.execute(
        "SELECT enabled,offer,batch,catch_up FROM report_options WHERE book=?",
        (store.book,)).fetchone()))


def configure(store, *, batch=None, offer=None, start=False):
    preferences(store)
    if batch is not None and (type(batch) is not int or batch < 1):
        raise ValueError("K должно быть положительным целым числом")
    with store.db:
        store.db.execute("""UPDATE report_options SET batch=coalesce(?,batch), offer=coalesce(?,offer),
            enabled=max(enabled,?) WHERE book=?""",
            (batch, offer, start, store.book))
        if start:
            store.db.execute("""UPDATE report_options SET catch_up=(
                SELECT coalesce(max(rowid),0) FROM chat_messages WHERE book=? AND role='assistant'
            ) WHERE book=?""", (store.book, store.book))


def pending(store):
    done = {ref for refs, in store.db.execute("""SELECT triggers FROM editor_runs
                WHERE book=? AND outcome IN ('ok','unchanged') UNION ALL
                SELECT triggers FROM report_versions WHERE book=?""", (store.book,store.book))
            for ref in json.loads(refs)}
    questions = {}
    for idx, session, ref, role, text in store.db.execute("""
        SELECT rowid,session,ref,role,text FROM chat_messages m WHERE book=?
        AND NOT EXISTS(SELECT 1 FROM chat_replacements r WHERE r.book=m.book AND r.old_ref=m.ref)
        ORDER BY rowid""", (store.book,)):
        if role == "user":
            questions[session] = None if local_question(text) is not None else ref
        elif (user := questions.pop(session, None)) and ref not in done:
            yield idx, (user, ref), user in done


def failures(store, rows):
    """Keep separate failure counts for each still-unprocessed batch."""
    active = {ref for _,(_,ref),_ in rows}
    groups = {}
    for raw, operation, reason in store.db.execute("""
            SELECT triggers,operation,summary FROM editor_runs WHERE book=?
            AND outcome NOT IN ('ok','unchanged','running') ORDER BY rowid""",(store.book,)):
        refs = tuple(json.loads(raw))
        if set(refs[1::2]) <= active:
            groups[refs] = (groups.get(refs,(0,))[0]+1, operation, reason)
    return groups


async def drain(store, client_factory=model_client, *, retry=False):
    from .versions import Versions
    Versions(store)
    async with _locks.setdefault(store.book, asyncio.Lock()):
        while True:
            options = preferences(store)
            if not options["enabled"]:
                return
            rows = list(pending(store))
            failed = failures(store, rows)
            skipped = {ref for refs,(count,_,_) in failed.items() if count>=2 for ref in refs[1::2]}
            if retry and failed:
                triggers = list(max(failed, key=lambda group: failed[group][0]))
                retry = False
            else:
                rows = [row for row in rows if row[1][1] not in skipped]
                if not rows:
                    return
                batch = 1 if rows[0][0] <= options["catch_up"] else options["batch"]
                if len(rows) < batch and not any(replaced for _, _, replaced in rows):
                    return
                triggers = [ref for _, pair, _ in rows[:batch] for ref in pair]
            previous = failed.get(tuple(triggers))
            try:
                from . import wishes
                client = client_factory()
                version = await edit(store, client, triggers, uuid4().hex,
                           wishes=wishes.combined(store),
                           resume=previous[1] if previous else None)
                await fact_options.after_publish(store, client, version)
            except (RuntimeError, ValueError, TimeoutError, asyncio.TimeoutError):
                if not previous or failures(store, rows).get(tuple(triggers), (0,))[0] <= previous[0]:
                    raise
                # A second failure is visible for explicit retry. Continue with later replies.


def schedule(store, *, retry=False):
    if not preferences(store)["enabled"]:
        return

    async def work(book):
        try:
            with closing(Store(book=book)) as background:
                from .model_options import choice
                await drain(background, lambda: model_client(choice(background).editor), retry=retry)
        except Exception as exc:
            logging.getLogger(__name__).warning("Отчёт не обновлён (%s)", type(exc).__name__)

    task = asyncio.create_task(work(store.book))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def update_decisions(store):
    """Apply a human correction even when there is no new message. Keep the current report."""
    async def work(book, path):
        from . import ledger, wishes
        from .model_options import choice
        from .versions import Versions
        async with _locks.setdefault(book, asyncio.Lock()):
            with closing(Store(None if accounts.enabled() else path, book)) as current:
                last = Versions(current).get()
                if not last or not last.triggers or not fact_options.enabled(current):
                    return
                if not ledger.changes(current, last.number):
                    return
                client = model_client(choice(current).editor)
                version = await edit(current, client, list(last.triggers), "decision:" + uuid4().hex,
                                     wishes=wishes.combined(current))
                await fact_options.after_publish(current, client, version)

    def done(task):
        _tasks.discard(task)
        if not task.cancelled() and task.exception():
            logging.getLogger(__name__).warning("Решение сохранено, отчёт не обновлён (%s)",
                                                type(task.exception()).__name__)

    path = store.db.execute("PRAGMA database_list").fetchone()[2]
    if path:
        task = asyncio.create_task(work(store.book, path))
        _tasks.add(task)
        task.add_done_callback(done)
