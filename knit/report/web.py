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

from . import report_queue as queue, spend, rebuild, wishes, report_size, accounts, findings
from .markup import reader_text
from .pdf import PDFUnavailable, pdf_bytes
from .render import page_html
from .store import Store
from .versions import Versions

_printing = asyncio.Semaphore(1)


def status(store, thread=None):
    opts = queue.preferences(store)
    Versions(store)
    latest = store.db.execute("SELECT max(number) FROM report_versions WHERE book=?", (store.book,)).fetchone()[0]
    row = store.db.execute("""SELECT outcome FROM editor_runs WHERE book=?
                           ORDER BY rowid DESC LIMIT 1""",
                           (store.book,)).fetchone()
    state = row[0] if row else "idle"
    # The single local server owns every live editor task. A journal row can survive its process.
    repeat = rebuild.status(store)
    lock = queue._locks.get(store.book)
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
    return dict(book=quote(store.book, safe=""), version=latest, state=state, skipped=skipped,
                size=report_size.saved(store.db, store.book, latest).label() if latest else "",
                findings=findings.pending(store, latest),
                enabled=bool(opts["enabled"]), batch=opts["batch"], rebuild=repeat, wishes=wishes.read(store),
                suggest=bool(available and any(not row or pair[0].startswith(f"s{row[0]}.")
                    for _,pair,_ in queue.pending(store))))


def changes(versions, number):
    if number <= 1:
        return ""
    rows = []
    for key, (before,after) in sorted(versions.diff(number-1,number).items()):
        def lines(side):
            if not side:
                return []
            plain = re.sub(r'</?src\b[^>]*>', '', side[1].body).replace("**", "")
            return [reader_text(side[1].title,versions.source), *reader_text(plain,versions.source).splitlines()]
        rows.append(f"<h3>{escape(reader_text((after or before)[1].title, versions.source))}</h3>")
        for line in difflib.ndiff(lines(before), lines(after)):
            if line[:2] in ("- ", "+ "):
                tag = "del" if line.startswith("-") else "ins"
                rows.append(f"<{tag}>{escape(line[2:])}</{tag}>")
    return f'<details class="changes"><summary>Что изменилось с версии {number-1}</summary>{"".join(rows)}</details>'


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
        if request.url.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise HTTPException(403)
        if request.method != "GET" and (request.headers.get("x-knit") != "1" or
                request.headers.get("origin") != str(request.base_url).rstrip("/")):
            raise HTTPException(403)

    routes = APIRouter(dependencies=[Depends(local), Depends(get_current_user)])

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
            totals["limit"] = None
        return HTMLResponse(card(totals),headers={"Cache-Control":"no-store"})

    @routes.get("/knit/status")
    async def current(thread: str = ""):
        with closing(Store()) as store:
            return status(store,thread)

    @routes.post("/knit/{action}")
    async def control(request: Request, action: str, thread: str = ""):
        with closing(Store()) as store:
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
    async def source(anchor: str):
        with closing(Store()) as store:
            return excerpt(Versions(store),anchor)

    @routes.api_route("/report/{book}/facts", methods=["GET", "POST"])
    async def evidence(book: str, request: Request, panel: bool = False):
        from . import claims, ledger, fact_options, facts_view
        with closing(Store()) as store:
            if book != store.book:
                raise HTTPException(404)
            if request.method == "GET":
                return HTMLResponse(facts_view.page(store, enabled=fact_options.enabled(store), panel=panel),
                                    headers={"Cache-Control": "no-store", "X-Frame-Options": "SAMEORIGIN"})
            try:
                payload = await request.json()
                action = payload.get("action") if isinstance(payload, dict) else None
                if action in ("enable", "disable"):
                    fact_options.configure(store, action == "enable")
                elif action == "revoke":
                    number = str(payload.get("id", ""))
                    if not re.fullmatch(r"[1-9][0-9]{0,17}", number):
                        raise ValueError("Укажите запись для отзыва.")
                    claims.revoke(store, int(number))
                else:
                    ledger.apply(store, payload)
                    if fact_options.enabled(store):
                        queue.update_decisions(store)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
            return {"ok": True}

    @routes.get("/report/{book}")
    @routes.get("/report/{book}/{number:int}")
    async def show(book: str, number: int | None = None, version: int | None = None,
                   format: str = "html", panel: bool = False):
        with closing(Store()) as store:
            if book != store.book:
                raise HTTPException(404)
            versions = Versions(store)
            selected = version if version is not None else number
            try:
                item = versions.get(selected)
            except ValueError:
                raise HTTPException(404) from None
            if not item:
                raise HTTPException(404, "Версия не найдена")
            headers = {"Cache-Control":"no-store", "X-Frame-Options":"SAMEORIGIN",
                       "Referrer-Policy":"no-referrer"}
            if format in ("md", "tags"):
                md = item.report.render(store.source if format == "md" else None)
                headers["Content-Disposition"] = f'attachment; filename="Knit-{item.number}-{format}.md"'
                return Response(md, media_type="text/markdown", headers=headers)
            html = page_html(item, versions.history(), store.source,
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
        facts = target + "/facts" + ("?panel=1" if panel else "")
        links = (f'<div class="downloads"><a href="?version={num}&format=md">Markdown</a>'
                 '<button type="button" id="copy-md">Скопировать как Markdown</button>'
                 f'<a href="{target}/{num}" target="_blank" rel="noopener">Открыть отдельно ↗</a>'
                 f'<a href="{facts}">Факты</a><a href="{facts}#links">Связи</a>'
                 f'<a href="{target}">Последняя версия</a></div>')
        extra = Path(__file__).with_name("report_view.html").read_text(encoding="utf-8")
        html = html.replace("<main>", f'<main>{links}{delta}',1).replace(
            "<body>",f'<body data-panel="{int(panel)}" data-version="{num}" data-live="{int(selected is None)}">',1)
        return HTMLResponse(html.replace("</body>",extra+"</body>"), headers=headers)

    # Chainlit ends with a catch-all SPA route. Put the report endpoints before it.
    app.router.routes[0:0] = routes.routes
