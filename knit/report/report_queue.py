# SPDX-License-Identifier: AGPL-3.0-only
"""Serialize editing per report, including catch-up after a chat switches reports."""
import asyncio
import json
import logging
from contextlib import closing, nullcontext
from uuid import uuid4
from weakref import WeakValueDictionary, ref as weakref

from . import accounts, reports
from .chat import local_question, model_client
from .editor import edit, setup
from .store import Store

_locks = WeakValueDictionary()
_tasks = set()


def lock_key(store, report_id=None):
    path = store.db.execute("PRAGMA database_list").fetchone()[2]
    return (path or weakref(store), report_id or store.report_id)


def busy(store, report_id):
    lock = _locks.get(lock_key(store,report_id))
    return bool(lock and lock.locked())


def preferences(store):
    setup(store)
    store.db.execute("""CREATE TABLE IF NOT EXISTS report_options(
        book TEXT PRIMARY KEY, enabled INTEGER DEFAULT 0, offer INTEGER DEFAULT 1,
        batch INTEGER DEFAULT 1, catch_up INTEGER DEFAULT 0)""")
    store.db.execute("""CREATE TABLE IF NOT EXISTS report_dismissals(
        book TEXT, thread_id TEXT, PRIMARY KEY(book, thread_id))""")
    store.db.execute("""CREATE TABLE IF NOT EXISTS report_catchups(
        report_id TEXT, session INTEGER, through INTEGER, PRIMARY KEY(report_id,session))""")
    with store.db:
        if store.report_id != store.book:
            store.db.execute("""INSERT OR IGNORE INTO report_options(book,offer,batch,enabled)
                SELECT ?,offer,batch,enabled FROM report_options WHERE book=?""",(store.report_id,store.book))
        store.db.execute("INSERT OR IGNORE INTO report_options(book) VALUES(?)", (store.report_id,))
    return dict(zip(("enabled", "offer", "batch", "catch_up"), store.db.execute(
        "SELECT enabled,offer,batch,catch_up FROM report_options WHERE book=?",
        (store.report_id,)).fetchone()))


def configure(store, *, batch=None, offer=None, start=False):
    preferences(store)
    if batch is not None and (type(batch) is not int or batch < 1):
        raise ValueError("K должно быть положительным целым числом")
    with store.db:
        store.db.execute("""UPDATE report_options SET batch=coalesce(?,batch), offer=coalesce(?,offer),
            enabled=max(enabled,?) WHERE book=?""",
            (batch, offer, start, store.report_id))
        if start:
            store.db.execute("""UPDATE report_options SET catch_up=(
                SELECT coalesce(max(rowid),0) FROM chat_messages WHERE book=? AND role='assistant'
            ) WHERE book=?""", (store.book, store.report_id))


def pending(store, *, session=None, report_id=None):
    target = report_id or store.report_id
    done = {ref for refs, in store.db.execute("""SELECT triggers FROM editor_runs
                WHERE report_id=? AND outcome IN ('ok','unchanged') UNION ALL
                SELECT triggers FROM report_versions WHERE report_id=?""", (target,target))
            for ref in json.loads(refs)}
    questions = {}
    for idx, session, ref, role, text in store.db.execute("""
        SELECT m.rowid,m.session,m.ref,m.role,m.text FROM chat_messages m
        JOIN chat_threads t ON t.session=m.session AND t.book=m.book
        WHERE m.book=? AND ((? IS NULL AND t.report=?) OR m.session=?)
        AND NOT EXISTS(SELECT 1 FROM chat_replacements r WHERE r.book=m.book AND r.old_ref=m.ref)
        ORDER BY m.rowid""", (store.book,session,target,session)):
        if role == "user":
            questions[session] = None if local_question(text) is not None else ref
        elif (user := questions.pop(session, None)) and ref not in done:
            yield idx, (user, ref), user in done


def failures(store, rows):
    """Keep separate failure counts for each still-unprocessed batch."""
    active = {ref for _,(_,ref),_ in rows}
    groups = {}
    for raw, operation, reason in store.db.execute("""
            SELECT triggers,operation,summary FROM editor_runs WHERE report_id=?
            AND outcome NOT IN ('ok','unchanged','running') ORDER BY rowid""",(store.report_id,)):
        refs = tuple(json.loads(raw))
        if set(refs[1::2]) <= active:
            groups[refs] = (groups.get(refs,(0,))[0]+1, operation, reason)
    return groups


async def drain(store, client_factory=model_client, *, retry=False):
    from .versions import Versions
    Versions(store)
    async with _locks.setdefault(lock_key(store), asyncio.Lock()):
        while True:
            options = preferences(store)
            if not options["enabled"]:
                return
            rows = list(pending(store))
            failed = failures(store, rows)
            skipped = {ref for refs,(count,_,_) in failed.items() if count>=2 for ref in refs[1::2]}
            # All unseen pairs of a newly attached chat go into one editor update.
            # A confirmed binding includes even old, twice-failed answers. Consume
            # this exception after success or a second failure, never on a new reply.
            attached = None
            catchup = []
            for session, through in store.db.execute(
                    "SELECT session,through FROM report_catchups WHERE report_id=? ORDER BY rowid",
                    (store.report_id,)):
                catchup = [r for r in rows if r[0]<=through and r[1][1].startswith(f"s{session}.")]
                if catchup:
                    break
            if catchup:
                attached = (store.report_id,session,through)
                triggers = [ref for _,pair,_ in catchup for ref in pair]
                retry = False
            elif retry and failed:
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
                await edit(store, client_factory(), triggers, uuid4().hex,
                           wishes=wishes.combined(store),
                           resume=previous[1] if previous else None)
            except (RuntimeError, ValueError, TimeoutError, asyncio.TimeoutError):
                if not previous or failures(store, rows).get(tuple(triggers), (0,))[0] <= previous[0]:
                    raise
                # A second failure is visible for explicit retry. Continue with later replies.
            if attached:
                with store.db:
                    store.db.execute("DELETE FROM report_catchups WHERE report_id=? AND session=? AND through=?",
                                     attached)


def schedule(store, *, retry=False):
    if not store.report_id or not preferences(store)["enabled"]:
        return

    async def work(book,path,report_id):
        try:
            # Keep account revocation checks while pinning explicit local journals.
            if accounts.enabled():
                connection = closing(Store(book=book))
            elif isinstance(path,str):
                connection = closing(Store(path,book))
            else:
                connection = nullcontext(store)
            with connection as background:
                if lock_key(background,report_id)[0] != path:
                    raise PermissionError("Тетрадь изменилась")
                reports.select(background,report_id)
                from .model_options import choice
                await drain(background, lambda: model_client(choice(background).editor), retry=retry)
        except Exception as exc:
            logging.getLogger(__name__).warning("Отчёт не обновлён (%s)", type(exc).__name__)

    task = asyncio.create_task(work(store.book,*lock_key(store)))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
