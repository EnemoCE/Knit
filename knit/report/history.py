# SPDX-License-Identifier: AGPL-3.0-only
"""Immutable rollbacks, explicit single-batch replay, and the interactive history panel."""
import asyncio
import hashlib
import json
import re
from contextlib import closing
from html import escape
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from fastapi import HTTPException, Query
from fastapi.responses import HTMLResponse

from . import claims, editor, model_options, rebuild, render, report_queue as queue, wishes
from .markup import Citations, LinkCounts, local_time, parse, reader_text
from .store import Store
from .versions import Versions

_ASSETS = Path(__file__).with_name("history.html").read_text(encoding="utf-8")
_RESTORE = re.compile(r"restore:([1-9][0-9]*):[a-f0-9]{32}")


def _id(versions):
    return getattr(versions, "report_id", versions.book)


def _select(store, report_id):
    if hasattr(store, "report_id"):
        from . import reports
        try:
            reports.select(store, report_id)
        except ValueError:
            raise HTTPException(404) from None
    elif store.book != report_id:
        raise HTTPException(404)
    return Versions(store)


def restore(versions, number, *, base):
    """Copy the exact saved snapshot, including deleted section IDs and source checksums."""
    db = versions.db
    key = _id(versions)
    # Existing one-report journals have a physical book column. P21 keeps that
    # name as a read-only alias, so write to the physical key on both schemas.
    column = "report_id" if hasattr(versions, "report_id") else "book"
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT number,last_id FROM report_versions
                            WHERE book=? ORDER BY number DESC LIMIT 1""", (key,)).fetchone()
        if not row or base != row[0]:
            raise ValueError("Отчёт изменился. Обновите страницу.")
        if not 0 < number < base:
            raise ValueError("Выберите предыдущую версию.")
        operation = f"restore:{number}:{uuid4().hex}"
        change = f"Возврат к версии {number}"
        created = db.execute(f"""INSERT INTO report_versions(
                {column},number,snapshot,operation,digest,change,triggers,cost_rub,elapsed_ms,last_id)
            SELECT {column},?,snapshot,?,?,?,'[]',0,0,? FROM report_versions
            WHERE book=? AND number=?""",
            (base + 1, operation, hashlib.sha256(operation.encode()).hexdigest(),
             change, row[1], key, number))
        if not created.rowcount:
            raise ValueError("Нет такой версии.")
        db.execute(f"""INSERT INTO report_fragments({column},number,ordinal,ref,offset,length,text,checksum)
            SELECT {column},?,ordinal,ref,offset,length,text,checksum FROM report_fragments
            WHERE book=? AND number=?""", (base + 1, key, number))
        if hasattr(claims, "withdraw_after"):
            claims.withdraw_after(versions.store, key, number)
        else:
            claims.setup(versions.store)
            db.execute("""DELETE FROM claims WHERE book=? AND version>? AND kind='finding'
                       AND status='proposed'""", (key, number))
        return versions.get(base + 1)


def _answers(versions):
    """Index real assistant replies, preserving both the chat label and original question."""
    return {ref: (user, thread, session, title, replaced, index)
            for ref, user, thread, session, title, replaced, index
            in versions.db.execute("""SELECT m.ref,
            (SELECT u.ref FROM chat_messages u WHERE u.book=m.book AND u.session=m.session
             AND u.role='user' AND u.num<m.num ORDER BY u.num DESC LIMIT 1),
            t.id,m.session,coalesce(t.title,substr(first.text,1,48)),r.new_ref,
            row_number() OVER (PARTITION BY m.session ORDER BY m.num)
            FROM chat_messages m JOIN chat_threads t USING(book,session)
            LEFT JOIN chat_messages first ON first.book=m.book AND first.session=m.session AND first.num=1
            LEFT JOIN chat_replacements r ON r.book=m.book AND r.old_ref=m.ref
            WHERE m.book=? AND m.role='assistant' ORDER BY m.rowid""", (versions.book,))}


def unanswered(versions, answers=None):
    """Follow the current snapshot's ancestors; rolled-back siblings remain in the journal."""
    db, key = versions.db, _id(versions)
    lineage = {}
    seen = set()
    for number, operation, raw in db.execute("""SELECT number,operation,triggers FROM report_versions
                    WHERE book=? ORDER BY number""", (key,)):
        match = _RESTORE.fullmatch(operation)
        parent = int(match[1]) if match and int(match[1]) < number else number - 1
        refs = set(json.loads(raw))
        seen.update(refs)
        lineage[number] = (parent, refs)
    if not lineage:
        return []
    # An editor may explicitly decide that the replay changes nothing. That
    # consumes this batch too, without manufacturing an extra report version.
    if db.execute("PRAGMA table_info(editor_runs)").fetchone():
        for op, raw in db.execute("""SELECT operation,triggers FROM editor_runs WHERE book=?
                AND operation LIKE 'catchup:%' AND outcome='unchanged'""", (key,)):
            match = re.fullmatch(r"catchup:(\d+):[a-f0-9]{32}", op)
            if match and int(match[1]) in lineage:
                lineage[int(match[1])][1].update(json.loads(raw))
    node = max(lineage)
    while node in lineage:
        node, refs = lineage[node]
        seen.difference_update(refs)
    if not seen:
        return []
    if answers is None:
        answers = _answers(versions)
    return [ref for reply, (user, _, _, _, replaced, _) in answers.items()
            if reply in seen and user and not replaced for ref in (user, reply)]


def _lock(store):
    key = queue.lock_key(store) if hasattr(queue, "lock_key") else store.book
    lock = queue._locks.setdefault(key, asyncio.Lock())
    if lock.locked() or rebuild.status(store)["active"]:
        raise ValueError("Редактор занят. Дождитесь окончания обновления.")
    return lock


async def catchup(versions, base, client_factory=None):
    """Same queue lock and settings as live edits. Never issue calls from a restore."""
    store = versions.store
    async with _lock(store):
        latest = versions.get()
        if not latest or latest.number != base:
            raise ValueError("Отчёт изменился. Обновите страницу.")
        pending = unanswered(versions)
        if not pending:
            raise ValueError("Ответы уже учтены.")
        client = (client_factory or queue.model_client)(model_options.choice(store).editor)
        return await editor.edit(store, client, pending, f"catchup:{base}:{uuid4().hex}",
                                 wishes=wishes.combined(store))


def _duration(ms):
    if not ms:
        return "0 с"
    if hasattr(render, "duration"):
        return render.duration(ms)
    return f"{(ms or 0) / 1000:.1f} с".replace(".", ",")


def _visible_links(version, source):
    """Match the bibliography, including legacy verbatim excerpts without q."""
    citations = Citations(source, for_html=True)
    try:
        for section in version.report.sections:
            parse(section.body, source, citations=citations)
    except ValueError:
        # A missing source in a historical version must not block a newer one.
        return None
    papers = sum(item.ref.startswith("d") for item, *_ in citations.links.values())
    quotes = sum(len(citations.quotes.get(ref, ())) for ref in citations.papers)
    return LinkCounts(papers, quotes, len(citations.links) - papers)


def panel(versions, pages, current):
    from .web import message_link
    answers = _answers(versions)
    base = pages[-1].number
    missing = len(unanswered(versions, answers)) // 2
    path = quote(_id(versions), safe="")
    body = [f'<nav id="knit-history" aria-label="История" data-report="{path}" data-base="{base}">']
    if current > 1:
        counts = {v.number: _visible_links(v, versions.source)
                  for v in pages if v.number in (current - 1, current)}
        if (counts.get(current) and counts.get(current - 1)
                and (warning := counts[current].warning(counts[current - 1]))):
            body.append(f'<div class="omitted"><strong>{warning}</strong></div>')
    if missing:
        body.append(f'<div class="omitted">После возврата не учтены ответы: {missing} · '
                    f'<button type="button" data-catchup="{missing}">Учесть</button></div>')
    body.append(f'<details open><summary>История · {len(pages)}</summary>')
    for v in reversed(pages):
        n = v.number
        selected = ' aria-current="page"' if n == current else ""
        summary = " ".join(reader_text(v.change, versions.source).split())
        date = local_time(v.created).strftime("%d.%m.%Y %H:%M")
        cost = f"{v.cost_rub or 0:.2f}".replace(".", ",")
        body.append(f'<section{selected}><b>Версия {n}</b><small>{date} · {_duration(v.elapsed_ms)} · '
                    f'{cost} ₽</small><span title="{escape(summary)}">{escape(summary)}</span>')
        for ref in v.triggers:
            if ref not in answers:
                continue
            _, _, session, title, _, index = answers[ref]
            url = message_link(versions, ref)[0]
            label = escape(title or f"Чат {session}")
            body.append(f'<a href="{escape(url)}" target="_blank" rel="noopener">'
                        f'{label} · ответ {index} ↗</a>')
        # Opening the current report resumes live updates. Fixed version URLs
        # remain available for the older snapshots and the standalone export.
        target = f"/report/{path}" if n == base else f"/report/{path}/{n}"
        body.append(f'<div class="history-actions"><a href="{target}">Открыть</a>')
        if n > 1:
            body.append(f'<button data-compare="{n-1},{n}">Что изменилось</button>')
        if n < base:
            body.append(f'<button data-compare="{n},{base}">Сравнить с текущей</button>'
                        f'<button data-restore="{n}">Вернуться к этой версии</button>')
        body.append('</div></section>')
    body.append('</details><div role="status"></div></nav>' + _ASSETS)
    return "".join(body)


def install(routes):
    @routes.get("/knit/history/{report_id}/diff")
    def compare(report_id: str, before: int = Query(gt=0), after: int = Query(gt=0)):
        from .web import changes
        with closing(Store()) as store:
            versions = _select(store, report_id)
            try:
                html = changes(versions, after, before=before)
            except (ValueError, OverflowError):
                raise HTTPException(404) from None
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @routes.post("/knit/history/{report_id}/restore")
    async def revert(report_id: str, version: int = Query(gt=0), base: int = Query(gt=0)):
        with closing(Store()) as store:
            versions = _select(store, report_id)
            queue.preferences(store)
            try:
                async with _lock(store):
                    result = restore(versions, version, base=base)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            return dict(version=result.number, missing=len(unanswered(versions)) // 2)

    @routes.post("/knit/history/{report_id}/catchup")
    async def replay(report_id: str, base: int = Query(gt=0)):
        with closing(Store()) as store:
            versions = _select(store, report_id)
            queue.preferences(store)
            try:
                result = await catchup(versions, base)
            except (ValueError, RuntimeError, TimeoutError, KeyError):
                raise HTTPException(409, "Не удалось учесть ответы. Проверьте состояние отчёта.") from None
            return dict(version=result.number if result else base)
