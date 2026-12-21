# SPDX-License-Identifier: AGPL-3.0-only
"""Repeat one update against its original input, keeping the previous publication live."""
import asyncio
import json
from dataclasses import dataclass
from weakref import ref as weakref
from uuid import uuid4

from . import accounts, fact_options, editor, model_options, report_queue, wishes
from .chat import model_client
from .store import Store
from .versions import Versions

_jobs = {}


@dataclass
class _Job:
    task: asyncio.Task | None = None
    error: str = ""


def _key(store):
    path = store.db.execute("PRAGMA database_list").fetchone()[2]
    return path or weakref(store), store.book


def target(store):
    editor.setup(store)
    v = Versions(store).get()
    latest = v.number if v else 0
    last = store.db.execute("""SELECT operation,triggers,outcome FROM editor_runs
        WHERE book=? ORDER BY rowid DESC LIMIT 1""",(store.book,)).fetchone()
    if last and last[2] != "ok":
        operation, refs = last[0], json.loads(last[1])
        base = latest
    elif v:
        operation, refs, base = v.operation, list(v.triggers), latest-1
    else:
        return None
    if operation.startswith("repeat:"):
        base = int(operation.split(":")[1])
    return (latest,base,refs) if refs else None


def status(store):
    job = _jobs.get(_key(store))
    return dict(active=bool(job and job.task), error=job.error if job else "",
                available=bool(store.db.execute("""SELECT 1 FROM editor_runs WHERE book=?
                        UNION ALL SELECT 1 FROM report_versions WHERE book=? LIMIT 1""",
                        (store.book,store.book)).fetchone()))


def start(store):
    key = _key(store)
    lock = report_queue._locks.setdefault(store.book, asyncio.Lock())
    if lock.locked() or (key in _jobs and _jobs[key].task):
        raise RuntimeError("Редактор уже работает")
    update = target(store)
    if not update:
        raise ValueError("Нет обновления для повтора")
    path, book = key
    background = Store(None if accounts.enabled() else path, book) if isinstance(path, str) else store
    job = _Job()

    def finished(task):
        if task.cancelled():
            job.error = "Обновление остановлено."
        elif task.exception() is not None:
            job.error = "Не удалось обновить отчёт. Повторите попытку."
        job.task = None
        if background is not store:
            background.close()

    _jobs[key] = job
    job.task = asyncio.get_running_loop().create_task(_run(background, lock, update))
    job.task.add_done_callback(finished)


def stop(store):
    job = _jobs.get(_key(store))
    if not job or not job.task or job.task.done():
        raise RuntimeError("Нет активного обновления отчёта")
    job.task.cancel()


async def _run(store, lock, update):
    async with lock:
        if target(store) != update:
            raise RuntimeError("Обновление уже изменилось")
        latest, base, refs = update
        client = model_client(model_options.choice(store).editor)
        version = await editor.edit(store, client, refs, f"repeat:{base}:{latest}:{uuid4().hex}",
                          repeat_base=base, wishes=wishes.combined(store))
        await fact_options.after_publish(store, client, version)
