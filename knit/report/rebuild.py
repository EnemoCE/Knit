# SPDX-License-Identifier: AGPL-3.0-only
"""Repeat one update against its original input, keeping the previous publication live."""
import asyncio
import json
from dataclasses import dataclass
from uuid import uuid4

from . import editor, model_options, report_queue, reports, wishes
from .chat import model_client
from .store import Store
from .versions import Versions

_jobs = {}


@dataclass
class _Job:
    task: asyncio.Task | None = None
    error: str = ""


def _key(store):
    return report_queue.lock_key(store)


def target(store, *, with_recovery=False):
    editor.setup(store)
    v = Versions(store).get()
    latest = v.number if v else 0
    last = store.db.execute("""SELECT operation,triggers,outcome FROM editor_runs
        WHERE report_id=? ORDER BY rowid DESC LIMIT 1""",(store.report_id,)).fetchone()
    resume_sources = last[0] if last and last[2] in ("error", "timeout") else None
    if last and last[2] != "ok":
        operation, refs = last[0], json.loads(last[1])
        base = latest
    elif v:
        operation, refs, base = v.operation, list(v.triggers), latest-1
    else:
        return None
    if operation.startswith("repeat:"):
        base = int(operation.split(":")[1])
    if not refs:
        return None
    return (latest,base,refs,resume_sources) if with_recovery else (latest,base,refs)


def status(store):
    job = _jobs.get(_key(store))
    return dict(active=bool(job and job.task), error=job.error if job else "",
                available=bool(store.db.execute("""SELECT 1 FROM editor_runs WHERE report_id=?
                        UNION ALL SELECT 1 FROM report_versions WHERE report_id=? LIMIT 1""",
                        (store.report_id,store.report_id)).fetchone()))


def start(store):
    key = _key(store)
    lock = report_queue._locks.setdefault(key, asyncio.Lock())
    if lock.locked() or (key in _jobs and _jobs[key].task):
        raise RuntimeError("Редактор уже работает")
    update = target(store,with_recovery=True)
    if not update:
        raise ValueError("Нет обновления для повтора")
    path, report_id = key
    background = Store(path, store.book) if isinstance(path, str) else store
    reports.select(background, report_id)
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
        if target(store,with_recovery=True) != update:
            raise RuntimeError("Обновление уже изменилось")
        latest, base, refs, resume_sources = update
        client = model_client(model_options.choice(store).editor)
        await editor.edit(store, client, refs, f"repeat:{base}:{latest}:{uuid4().hex}",
                          repeat_base=base, wishes=wishes.combined(store), resume_sources=resume_sources)
