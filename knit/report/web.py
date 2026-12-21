# SPDX-License-Identifier: AGPL-3.0-only
"""Local report views and controls. Only the active notebook is accessible."""
import asyncio
import difflib
import re
import uuid
from contextlib import closing
from html import escape
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from . import report_queue as queue, spend, rebuild, wishes, report_size, accounts, findings, reports, timing
from .markup import reader_text
from .pdf import PDFUnavailable, pdf_bytes
from .render import page_html
from .store import Store
from .versions import Versions
from . import history

_printing = asyncio.Semaphore(1)


def status(store, thread=None):
    if thread is not None:
        target = reports.for_thread(store,thread)
        if not target:
            return dict(book="", report_id=None, reports=reports.list_reports(store), version=None, enabled=False,
                        suggest=False, state="idle", skipped=0, size="", findings=[], wishes="",
                        rebuild=dict(active=False, error="", available=False))
        reports.select(store,target)
    opts = queue.preferences(store)
    Versions(store)
    latest = store.db.execute("SELECT max(number) FROM report_versions WHERE report_id=?", (store.report_id,)).fetchone()[0]
    row = store.db.execute("""SELECT outcome FROM editor_runs WHERE report_id=?
                           ORDER BY rowid DESC LIMIT 1""",
                           (store.report_id,)).fetchone()
    state = row[0] if row else "idle"
    # The single local server owns every live editor task. A journal row can survive its process.
    repeat = rebuild.status(store)
    lock = queue._locks.get(queue.lock_key(store))
    if state == "running" and not repeat["active"] and not (lock and lock.locked()):
        state = "interrupted"
        repeat["error"] = "Обновление прервалось. Нажмите «Обновить отчёт ещё раз»."
    failures = queue.failures(store, list(queue.pending(store))) if opts["enabled"] else {}
    skipped = sum(len(refs)//2 for refs in failures)
    available = not opts["enabled"] and opts["offer"]
    if thread is not None:
        row = store.db.execute("""SELECT session FROM chat_threads WHERE book=? AND id=?
              AND NOT EXISTS(SELECT 1 FROM report_dismissals WHERE book=? AND thread_id=?)""",
              (store.book,thread,store.book,thread)).fetchone()
        available = available and bool(row)
    else:
        row = None
    return dict(book=quote(store.report_id, safe=""), version=latest, state=state, skipped=skipped,
                report_id=store.report_id, reports=reports.list_reports(store),
                timing=timing.status(store, latest, state, repeat),
                size=report_size.saved(store.db, store.book, latest, report_id=store.report_id).label() if latest else "",
                findings=findings.pending(store, latest),
                enabled=bool(opts["enabled"]), batch=opts["batch"], rebuild=repeat, wishes=wishes.read(store),
                suggest=bool(available and any(not row or pair[0].startswith(f"s{row[0]}.")
                    for _,pair,_ in queue.pending(store))))


def changes(versions, number, *, before=None):
    if before is None and number <= 1:
        return ""
    start = number - 1 if before is None else before
    left, right = (versions.get(n).report.title for n in (start, number))
    rows = []
    if left != right:
        rows.append(f"<del>{escape(reader_text(left, versions.source))}</del>"
                    f"<ins>{escape(reader_text(right, versions.source))}</ins>")
    for key, (before,after) in sorted(versions.diff(start,number).items()):
        def lines(side):
            if not side:
                return []
            plain = re.sub(r'</?src\b[^>]*>', '', side[1].body).replace("**", "")
            return [reader_text(side[1].title,versions.source), *reader_text(plain,versions.source).splitlines()]
        rows.append(f"<h3>{escape(reader_text((after or before)[1].title, versions.source))}</h3>")
        if before and after and before[0] != after[0]:
            rows.append(f"<p>Раздел перемещён с позиции {before[0]+1} на {after[0]+1}</p>")
        for line in difflib.ndiff(lines(before), lines(after)):
            if line[:2] in ("- ", "+ "):
                tag = "del" if line.startswith("-") else "ins"
                rows.append(f"<{tag}>{escape(line[2:])}</{tag}>")
    return (f'<details class="changes"><summary>Что изменилось с версии {start} до {number}</summary>'
            + ("".join(rows) or "Текст одинаковый") + "</details>")


def excerpt(versions, anchor):
    anchor = anchor.removeprefix("#")
    try:
        text, exchange = versions.open_source(anchor)
    except ValueError:
        raise HTTPException(404) from None
    ref = exchange[-1][0]
    if anchor.startswith("s"):
        ref = anchor.split(":")[0]
    url, step = message_link(versions,ref)
    role, body = next((role, body) for address, role, body in exchange if address == ref)
    session = int(ref[1:].split(".")[0])
    # Live Chainlit steps have transient IDs. Container order within the thread
    # still matches visible journal entries, excluding superseded answers.
    index = versions.db.execute("""
        SELECT position FROM (
            SELECT ref, row_number() OVER (ORDER BY num)-1 AS position FROM chat_messages m
            WHERE book=? AND session=? AND NOT EXISTS (
                SELECT 1 FROM chat_replacements r WHERE r.book=m.book AND r.old_ref=m.ref)
        ) WHERE ref=?""", (versions.book, session, ref)).fetchone()
    offset = 0
    if anchor.startswith("s") and ":" in anchor:
        url += "~" + anchor
        offset = int(anchor.split(":")[1])
    return dict(text=reader_text(text, versions.source), quote=text, ref=ref, role=role,
                before=body[:offset], whole=text==body, index=index[0] if index else None,
                exchange=[(address,role,reader_text(body, versions.source)) for address,role,body in exchange],
                status=exchange.status, url=url, step=step)


def message_link(versions,ref):
    session = int(ref[1:].split(".")[0])
    thread = versions.db.execute("SELECT id FROM chat_threads WHERE book=? AND session=?",
                                 (versions.book, session)).fetchone()[0]
    step = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{thread}/{ref}"))
    return f"/thread/{quote(thread,safe='')}#knit-{step}", step


def install(app):
    from chainlit.auth import get_current_user

    def local(request: Request):
        expected = accounts.origin.expected(request)
        if not expected or request.headers.get("origin", expected) != expected:
            raise HTTPException(403)
        if request.method != "GET" and (request.headers.get("x-knit") != "1" or
                request.headers.get("origin") != expected):
            raise HTTPException(403)

    routes = APIRouter(dependencies=[Depends(local), Depends(get_current_user)])
    from . import nav
    nav.install(routes)

    history.install(routes)

    @routes.get("/knit/spending")
    async def spending(thread: str = ""):
        from .sidebar import session_for
        with closing(Store()) as store:
            chat = spend.chat_costs(store, session_for(store, thread))
        if accounts.enabled():
            data = await asyncio.to_thread(spend.summarize, [accounts.owner().path])
            data["balance_rub"] = None
        else:
            data = await asyncio.to_thread(spend.refresh)
        from .spend_card import card
        totals = spend.card(data,chat)
        if accounts.enabled():
            totals["limit"] = accounts.budget.rubles(accounts.owner().budget_kopecks)
            totals["personal"] = True
        return HTMLResponse(card(totals),headers={"Cache-Control":"no-store"})

    @routes.get("/knit/status")
    async def current(thread: str | None = None, report_id: str | None = None):
        with closing(Store()) as store:
            if report_id is not None:
                try:
                    reports.select(store,report_id)
                except ValueError:
                    raise HTTPException(404) from None
            return status(store,thread)

    @routes.post("/knit/{action}")
    async def control(request: Request, action: str, thread: str | None = None, report_id: str | None = None):
        with closing(Store()) as store:
            if report_id and report_id != reports.for_thread(store,thread):
                raise HTTPException(409, "Отчёт чата изменился. Обновите панель.")
            if action == "bind" or (action == "start" and thread is not None):
                try:
                    data = await request.json() if action == "bind" else {}
                    target = data["report_id"] if action == "bind" else reports.for_thread(store,thread)
                    count = reports.bind(store,thread,target,data.get("confirmed"))
                except (KeyError, TypeError, ValueError) as exc:
                    raise HTTPException(409, str(exc)) from None
                if count:
                    return {"count":count}
                if store.report_id:
                    queue.schedule(store)
                return status(store,thread)
            if thread is not None and action != "dismiss":
                try:
                    reports.select(store,reports.for_thread(store,thread))
                except ValueError:
                    raise HTTPException(404) from None
            if action in ("wishes", "repeat"):
                raw = await request.body()
                if raw or action == "wishes":
                    wishes.save(store, raw.decode("utf-8"))
                if action == "wishes":
                    return {"wishes": wishes.read(store)}
            if action == "findings":
                try:
                    data = await request.json()
                    findings.decide(store, data["version"], data["shown"], data["selected"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise HTTPException(409, "Не удалось применить выбор. Обновите список.") from exc
            elif action == "start":
                queue.configure(store, start=True)
                queue.schedule(store)
            elif action == "dismiss":
                queue.preferences(store)
                with store.db:
                    store.db.execute("""INSERT OR IGNORE INTO report_dismissals
                        SELECT book,id FROM chat_threads WHERE book=? AND id=?""",(store.book, thread))
            elif action == "retry":
                queue.schedule(store,retry=True)
            elif action in ("repeat", "stop"):
                try:
                    if action == "stop":
                        rebuild.stop(store)
                    else:
                        rebuild.start(store)
                except (ValueError,RuntimeError) as exc:
                    raise HTTPException(409, str(exc)) from None
            else:
                raise HTTPException(404)
            return status(store,thread)

    @routes.get("/knit/source")
    async def source(anchor: str, report_id: str | None = None):
        with closing(Store()) as store:
            if report_id is None and ":" in anchor:
                Versions(store)
                row = store.db.execute("""SELECT f.report_id FROM report_fragments f JOIN reports r
                    ON r.id=f.report_id WHERE r.owner=? AND archived=0 AND
                    (ref || ':' || offset || ':' || length)=? LIMIT 1""",
                    (store.book,anchor.removeprefix("#"))).fetchone()
                if not row:
                    raise HTTPException(404)
                report_id = row[0]
            try:
                return excerpt(Versions(store,report_id),anchor)
            except ValueError:
                raise HTTPException(404) from None

    @routes.get("/report/{book}")
    @routes.get("/report/{book}/{number:int}")
    async def show(book: str, number: int | None = None, version: int | None = None,
                   format: str = "html", panel: bool = False):
        with closing(Store()) as store:
            selected = version if version is not None else number
            try:
                versions = Versions(store,book)
                item = versions.get(selected)
            except ValueError:
                raise HTTPException(404) from None
            if not item:
                raise HTTPException(404, "Версия не найдена")
            headers = {"Cache-Control":"no-store", "X-Frame-Options":"SAMEORIGIN",
                       "Referrer-Policy":"same-origin"}
            if format in ("md", "tags"):
                md = item.report.render(store.source if format == "md" else None)
                headers["Content-Disposition"] = f'attachment; filename="Knit-{item.number}-{format}.md"'
                return Response(md, media_type="text/markdown", headers=headers)
            pages = versions.history()
            html = page_html(item, pages, store.source,
                             history_panel=None if format == "pdf" else history.panel(versions, pages, item.number),
                             chat_link=None if format == "pdf" else lambda ref: message_link(versions,ref)[0])
            delta = changes(versions, item.number)
        if format == "pdf":
            try:
                async with _printing:
                    pdf = await asyncio.to_thread(pdf_bytes, html)
            except PDFUnavailable as exc:
                return HTMLResponse(html.replace("<main>", f"<main><p>{escape(str(exc))}</p>"),headers=headers)
            headers["Content-Disposition"] = f'attachment; filename="Knit-{item.number}.pdf"'
            return Response(pdf, media_type="application/pdf", headers=headers)
        target = f"/report/{quote(book,safe='')}"
        num = item.number
        links = (f'<div class="downloads"><a href="?version={num}&format=md">Markdown</a>'
                 '<button type="button" id="copy-md">Скопировать как Markdown</button>'
                 f'<a href="{target}/{num}" target="_blank" rel="noopener">Открыть отдельно ↗</a>'
                 f'<a href="{target}">Последняя версия</a></div>')
        extra = Path(__file__).with_name("report_view.html").read_text(encoding="utf-8")
        html = html.replace("<main>", f'<main>{links}{delta}',1).replace(
            "<body>",f'<body data-panel="{int(panel)}" data-version="{num}" data-live="{int(selected is None)}">',1)
        return HTMLResponse(html.replace("</body>",extra+"</body>"), headers=headers)

    # Chainlit ends with a catch-all SPA route. Put the report endpoints before it.
    app.router.routes[0:0] = routes.routes
