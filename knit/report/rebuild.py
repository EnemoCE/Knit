# SPDX-License-Identifier: AGPL-3.0-only
"""One background rebuild per notebook, with a single publication at the end."""
import asyncio
import math
import time
from dataclasses import dataclass, replace
from weakref import ref as weakref
from uuid import uuid4

from . import editor, model_options, report_queue
from .chat import model_client
from .markup import parse
from .store import Store
from .versions import Report, Versions

BATCH = 5
_jobs = {}


@dataclass
class _Job:
    mode: str
    total: int
    done: int = 0
    error: str = ""
    task: asyncio.Task | None = None
    stopped: bool = False


def _key(store):
    path = store.db.execute("PRAGMA database_list").fetchone()[2]
    return path or weakref(store), store.book


def status(store):
    editor.setup(store)
    job = _jobs.get(_key(store))
    active = bool(job and job.task)
    count = sum(1 for _ in report_queue.pending(store, all_pairs=True))
    # One successful editor run is our proxy for one five-answer batch.
    average, = store.db.execute("""
        SELECT avg(cost_rub) FROM editor_runs WHERE book=? AND cost_rub>0
        AND (outcome IN ('ok','unchanged') OR (outcome='draft' AND operation LIKE 'regenerate:%'))
    """, (store.book,)).fetchone()
    estimate = round(average * math.ceil(count / BATCH), 2) if average is not None else None
    return dict(active=active, done=job.done if job else 0, total=job.total if active else count,
                estimate=estimate, error=job.error if job else "", mode=job.mode if job else "")


def start(store, mode):
    if mode not in ("regenerate", "restructure"):
        raise ValueError("Неизвестный режим обновления отчёта")
    key = _key(store)
    lock = report_queue._locks.setdefault(store.book, asyncio.Lock())
    if lock.locked() or (key in _jobs and _jobs[key].task):
        raise RuntimeError("Редактор уже работает")
    previous = Versions(store).get()
    if mode == "restructure" and not previous:
        raise ValueError("Сначала создайте отчёт")

    # Snapshot before yielding to the event loop. Later replies stay in the normal queue.
    if mode == "restructure" and len(previous.triggers) >= 2:
        pairs = [previous.triggers[-2:]]
    else:
        pairs = [pair for _, pair, _ in report_queue.pending(store, all_pairs=True)]
        if mode == "restructure":
            pairs = pairs[-1:]
    if not pairs:
        raise ValueError("Нет завершённых ответов для отчёта")

    loop = asyncio.get_running_loop()
    job = _Job(mode, len(pairs))
    path, book = key
    # The HTTP request closes its own connection as soon as start() returns.
    background = Store(path, book) if isinstance(path, str) else store

    def finished(task):
        if task.cancelled():
            job.error = "Остановлено. Черновик не опубликован."
        elif task.exception() is not None:
            job.error = job.error or "Не удалось обновить отчёт. Черновик не опубликован."
        job.task = None
        try:
            report_queue.schedule(background)
        finally:
            if background is not store:
                background.close()

    _jobs[key] = job
    job.task = loop.create_task(_run(background, job, lock, previous, pairs))
    job.task.add_done_callback(finished)


def stop(store):
    job = _jobs.get(_key(store))
    if not job or not job.task or job.task.done():
        raise RuntimeError("Нет активного обновления отчёта")
    job.stopped = True
    job.task.cancel()


async def _run(store, job, lock, previous, pairs):
    async with lock:
        started = time.monotonic()
        versions = Versions(store)
        base = previous.number if previous else 0
        restructure = job.mode == "restructure"
        draft = previous.report if restructure else Report("Исследовательский отчёт", ())
        current, = store.db.execute(
            "SELECT coalesce(max(number),0) FROM report_versions WHERE book=?", (store.book,)).fetchone()
        if current != base:
            job.error = "Версия отчёта изменилась. Запустите обновление ещё раз."
            return
        client = model_client(model_options.choice(store).editor)
        wishes = model_options.storage(store).get("wishes", "")
        operation = f"{job.mode}:{uuid4().hex}"
        for index in range(0, len(pairs), BATCH):
            batch = pairs[index:index+BATCH]
            refs = [ref for pair in batch for ref in pair]
            draft = await editor.edit(store, client, refs, f"{operation}:{index//BATCH + 1}",
                                      draft_report=draft, restructure=restructure, wishes=wishes)
            job.done += len(batch)
            await asyncio.sleep(0)
            if job.stopped:
                raise asyncio.CancelledError

        if not draft.sections:
            job.error = "Редактор вернул пустой отчёт. Черновик не опубликован."
            return
        if restructure:
            # Never mark an unprocessed reply as covered by a formatting-only operation.
            triggers = previous.triggers
            change = "Отчёт приведён в порядок"
            fragments = {f for s in draft.sections for f in parse(s.body, store.source)[1]}
            if fragments != set(previous.fragments):
                job.error = "При перестройке изменились ссылки. Черновик не опубликован."
                return
        else:
            triggers = [ref for pair in pairs for ref in pair]
            change = "Отчёт сгенерирован заново"
            # Draft IDs belong only to this run. Versions assigns permanent fresh IDs.
            draft = Report(draft.title, tuple(replace(s, id="new") for s in draft.sections))
        cost, = store.db.execute("""
            SELECT coalesce(sum(cost_rub),0) FROM editor_runs
            WHERE book=? AND operation LIKE ? AND outcome='draft'
        """, (store.book, operation + ":%")).fetchone()
        versions.save(draft, operation, change, triggers, cost,
                      round((time.monotonic()-started)*1000), base=base)
