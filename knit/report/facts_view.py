# SPDX-License-Identifier: AGPL-3.0-only
"""Standalone facts panel. POST only to this notebook's authenticated page."""
from html import escape
from pathlib import Path
from urllib.parse import quote

from knit.research import Book
from . import claims, ledger

TEMPLATE = Path(__file__).with_name("facts_view.html").read_text(encoding="utf-8")
STATUS = {"conflict": "Расхождение", "resolved": "Выбрано человеком", "supported": "Подтверждено"}


def _form(action, button, fields, extra=""):
    hidden = "".join(f'<input type="hidden" name="{name}" value="{escape(str(value))}">'
                     for name, value in fields.items())
    reason = ('<input name="reason" placeholder="Почему?" aria-label="Причина" required maxlength="500">'
              if action in ("choose", "merge", "split") else "")
    return (f'<form data-action="{action}">{hidden}{extra}{reason}'
            f'<button type="submit">{escape(button)}</button></form>')


def _slot(row):
    conflict = row["status"] == "conflict"
    content = [f'<section class="{row["status"]}"><div class="top"><b>{escape(row["key"])}</b>'
               f'<small>{STATUS[row["status"]]}</small></div>']
    for fact in row["facts"]:
        source = escape(fact["source_title"])
        chosen = " · Выбрано" if row["current"] == fact["id"] and row["status"] == "resolved" else ""
        content.append(f'<article><div class="top"><strong>{escape(fact["value"])}{chosen}</strong>'
                       f'<span>{source} · {escape(fact["observed_day"])}</span></div>'
                       f'<details {"open" if conflict else ""}><summary>Цитата</summary>'
                       f'<blockquote>{escape(fact["quote"] or "")}</blockquote></details>')
        if conflict:
            content.append(_form("choose", "Выбрать это значение", {"id": fact["id"]}))
        content.append(_form("retract", "Отозвать", {"id": fact["id"]}) + "</article>")
    if row["reason"]:
        content.append(f'<p>Причина выбора — {escape(row["reason"])}</p>')
    return "".join(content) + "</section>"


def _topics(store, slots):
    topics = Book(store.memory).subjects()
    for topic in topics:
        name = topic["subject"]
        yield f'<h2>{escape(name)}</h2>'
        options = "".join(f'<option>{escape(t["subject"])}</option>' for t in topics if t != topic)
        if options or topic["aliases"]:
            yield '<details><summary>Названия предмета</summary>'
            if options:
                yield _form("merge", "Объединить", {"alias": name},
                            f'<label>Это то же, что… <select name="canonical">{options}</select></label>')
            for alias in topic["aliases"]:
                yield _form("split", "Разделить", {"alias": alias}, f'<span>{escape(alias)}</span>')
            yield "</details>"
        for row in slots:
            if row["subject"] == name:
                yield _slot(row)


def _diagram(data):
    for edge in data["edges"]:
        left, right, key = (escape(edge[k]) for k in ("source", "target", "key"))
        yield (f'<section class="{edge["status"]}"><div class="edge"><b>{left}</b>'
               f'<div>{key}<svg viewBox="0 0 120 18" aria-hidden="true">'
               '<path d="M2 9H114 M105 2L114 9L105 16" stroke="currentColor" fill="none" stroke-width="2"/>'
               f'</svg></div><b>{right}</b></div></section>')
    for node in data["nodes"]:
        if node["properties"]:
            yield f'<section><h2>{escape(node["subject"])}</h2>'
            for prop in node["properties"]:
                yield (f'<div class="top {prop["status"]}"><span>{escape(prop["key"])}</span>'
                       f'<b>{escape(prop["value"])}</b></div>')
            yield "</section>"


def page(store, enabled=False, *, panel=False):
    slots = ledger.table(store)
    titles = dict(store.db.execute("""SELECT 'd' || d.num, coalesce(nullif(p.title, ''), d.name)
        FROM chat_documents d LEFT JOIN chat_papers p USING(book, num) WHERE d.book=?""", (store.book,)))
    for row in slots:
        for fact in row["facts"]:
            fact["source_title"] = titles.get(fact["ref"], fact["source"])
    switch = (_form("disable", "Выключить учёт фактов", {}) + "<small>Изменения фактов могут запустить платное обновление отчёта.</small>" if enabled else
              _form("enable", "Включить учёт фактов", {}) + "<small>Дополнительный вызов модели оплачивается отдельно.</small>")
    back = "/report/" + quote(store.book, safe="") + ("?panel=1" if panel else "")
    content = (f'<nav><a href="{back}">← Отчёт</a><a href="#facts">Факты</a><a href="#links">Связи</a></nav>'
               + switch)
    empty = "<p>Фактов пока нет: они появляются, когда отчёт ссылается на материалы</p>"
    diagram = "".join(_diagram(ledger.graph(store))) if slots else empty
    facts = "".join(_topics(store, slots)) if slots else empty
    content += ('<div id="links"><h1>Связи</h1>' + diagram + '</div>'
                '<div id="facts"><h1>Факты</h1>' + facts + claims.panel(store) + "</div>")
    return TEMPLATE.replace("<!--ledger-->", content)
