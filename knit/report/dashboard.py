# SPDX-License-Identifier: AGPL-3.0-only
"""Offline SLI summary. Example: python -m knit.report.dashboard --db runs/calibration/reward-long/journal.sqlite"""
import argparse
import json
import math
import os
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date
from pathlib import Path
from statistics import mean

from markdown_it import MarkdownIt

from .markup import count_links
from .versions import Report, Section


def journal(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("BEGIN")
    return db


def _percentile(samples, p):
    if samples:
        return sorted(samples)[math.ceil(len(samples) * p / 100) - 1]


def _timing(calls):
    first = calls[0]["started_ms"]
    if first is None:
        return calls[0]["ttft_ms"], sum(c["elapsed_ms"] or 0 for c in calls)
    tokens = [c["started_ms"] + c["ttft_ms"] - first for c in calls
              if c["ttft_ms"] is not None and c["started_ms"] is not None]
    return (min(tokens, default=None),
            max((c["started_ms"] or first) + (c["elapsed_ms"] or 0) - first for c in calls))


def _versions(db, tables, books):
    versions = {}
    if "report_versions" not in tables:
        return versions
    for book in books:
        for row in db.execute("SELECT number, snapshot FROM report_versions WHERE book=?", (book,)):
            snapshot = json.loads(row["snapshot"])
            report = Report(snapshot["title"], tuple(Section(**s) for s in snapshot["sections"]))
            versions[book, row["number"]] = (len(report.sections), len(report.render()))
    return versions


def _links(db, tables, book, operations):
    """Number reports locally to keep notebook IDs, titles and quotes out of exports."""
    if "report_versions" not in tables:
        return []
    join = "LEFT JOIN reports r ON r.id=v.book" if "reports" in tables else ""
    owner = "coalesce(r.owner,v.book)" if join else "v.book"
    rows = db.execute(f"""SELECT v.book,v.number,v.snapshot,v.operation,{owner}
                       FROM report_versions v {join}
                       WHERE (? IS NULL OR {owner}=?) ORDER BY v.rowid""", (book, book))
    groups, groups_data = {}, []
    for key, number, raw, operation, notebook in rows:
        index = groups.setdefault(key, len(groups) + 1)
        if operations is not None and (notebook, operation) not in operations:
            continue
        links = count_links(section["body"] for section in json.loads(raw)["sections"])
        groups_data.append((index, number, links.materials, links.quoted, links.messages))
    return sorted(groups_data)


def _materials(db, book, number):
    # Import preserves dates from the original chat. A later batch can therefore
    # predate version 1. Bound the materials by the chat prefix actually consumed.
    return db.execute("""WITH consumed AS (
        SELECT max(m.rowid) AS last_message FROM report_versions v JOIN json_each(v.triggers) t
        JOIN chat_messages m ON m.book=v.book AND m.ref=t.value WHERE v.book=? AND v.number<=?)
        SELECT coalesce(sum(length(s.body)),0) FROM chat_documents d JOIN sources s USING(book,name,version)
        JOIN chat_messages m ON m.book=d.book AND m.ref=d.message
        WHERE d.book=? AND m.rowid<=(SELECT last_message FROM consumed)""", (book, number, book)).fetchone()[0]


def metrics(db, *, book=None, stage=None, since=None, until=None):
    """Select whole traces by the first logged call, not partial calls at a period boundary."""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    grouped = defaultdict(list)
    for row in db.execute("""SELECT book,trace_id,span_id,parent_id,caller,stage,created,elapsed_ms,ttft_ms,
            started_ms,outcome,cost_rub,state_read FROM model_calls
            WHERE trace_id IS NOT NULL AND (? IS NULL OR book=?) ORDER BY rowid""", (book, book)):
        grouped[row["book"], row["trace_id"]].append(row)
    traces = {key: rows for key, rows in grouped.items()
              if (not stage or any(r["stage"] == stage for r in rows))
              and (not since or rows[0]["created"][:10] >= since)
              and (not until or rows[0]["created"][:10] <= until)}
    versions = _versions(db, tables, {k[0] for k in traces})
    runs, running = {}, set()
    if "editor_runs" in tables:
        for r in db.execute("SELECT book,trace_id,operation,version,steps,elapsed_ms,outcome FROM editor_runs ORDER BY rowid"):
            if (r["book"], r["trace_id"]) in traces:
                if r["outcome"] == "running":
                    running.add((r["book"], r["operation"]))
                else:
                    runs[r["book"], r["operation"]] = r

    chat_time, edit_time, costs, requests, memory = [], [], [], [], []
    missing = refusals = models = outline = 0
    operations, editor_calls, unfinished, editor_costs = {}, defaultdict(list), set(), []
    updated = {(r["book"], r["trace_id"]) for r in runs.values() if r["version"]}
    for key, calls in traces.items():
        unfinished.update(c["span_id"] for c in calls if c["caller"] == "editor"
                          and (key[0], c["parent_id"]) in running)
        calls = [c for c in calls if c["span_id"] not in unfinished]
        answers = [c for c in calls if c["caller"] == "chat"]
        if answers:
            chat_time.append(_timing(answers))
        if key in updated and answers:
            prices = [c["cost_rub"] for c in calls]
            if None in prices:
                missing += 1
            else:
                costs.append(sum(prices))
        for call in calls:
            models += 1
            refusals += call["outcome"] == "refusal"
            if call["caller"] == "editor":
                op = key[0], call["parent_id"]
                operations[call["span_id"]] = op
                editor_calls[op].append(call)

    for key, run in runs.items():
        calls = editor_calls[key]
        requests.append(len(calls))
        if calls:
            if all(c["cost_rub"] is not None for c in calls):
                editor_costs.append(sum(c["cost_rub"] for c in calls))
            state = json.loads(calls[0]["state_read"] or "{}")
            base = versions.get((key[0], state.get("repeat_base",state.get("version"))))
            outline += bool(base and len(state.get("sections", [])) < base[0])
            edit_time.append((_timing(calls)[0], run["elapsed_ms"]))
        version = versions.get((key[0], run["version"]))
        if version:
            memory.append((run["version"], version[1], _materials(db, key[0], run["version"]), len(calls)))

    total = errors = writes = rejected = opened = hits = 0
    later_write = set()
    if "tool_calls" in tables:
        for tool in db.execute("""SELECT book,trace_id,parent_id,name,outcome FROM tool_calls ORDER BY rowid DESC"""):
            if (tool["book"], tool["trace_id"]) not in traces or tool["parent_id"] in unfinished:
                continue
            total += 1
            errors += tool["outcome"] not in ("ok", "rejected")
            op = operations.get(tool["parent_id"])
            if tool["name"] in ("write_section", "delete_section", "set_title"):
                writes += 1
                rejected += tool["outcome"] == "rejected"
                if (tool["name"] != "set_title" and tool["outcome"] == "ok"
                        and op in runs and runs[op]["version"]):
                    later_write.add(op)
            if tool["name"] == "open_source" and tool["outcome"] == "ok":
                opened += 1
                hits += op in later_write
    attempted = {(r["book"], r["trace_id"]) for r in runs.values()}
    completed = {(r["book"], r["trace_id"]) for r in runs.values() if r["outcome"] in ("ok", "unchanged")}
    links = _links(db, tables, book, set(editor_calls) if stage or since or until else None)
    return dict(links=links, traces=len(traces), chat=chat_time, editor=edit_time, costs=costs, missing=missing,
                running=len(running), editor_costs=editor_costs,
                steps=[r["steps"] for r in runs.values()], requests=requests, memory=memory,
                rates={"Сбой обновления": (len(attempted - completed), len(attempted)),
                       "Отказы модели": (refusals, models),
                       "Ошибки инструментов": (errors, total), "Отклонённые правки": (rejected, writes),
                       "Правка раздела после открытия источника": (hits, opened),
                       "Оглавление вместо полного отчёта": (outline, len(runs))})


def _fmt(number):
    return "—" if number is None else f"{number:.2f}".replace(".", ",")


def markdown(data):
    lines = ["# Knit · Работа чата и редактора", "", f"Трейсов в выборке — {data['traces']}. "
             f"Незавершённых запусков редактора вне расчёта — {data['running']}.", "",
             "## Время ответа", "", "| Операция | Измерений | P50, мс | P95, мс |",
             "|---|---:|---:|---:|"]
    for key, name in (("chat", "Ассистент"), ("editor", "Редактор")):
        for index, label in enumerate(("до первого токена", "полностью")):
            values = [pair[index] for pair in data[key] if pair[index] is not None]
            lines.append(f"| {name} · {label} | {len(values)} | {_fmt(_percentile(values,50))} "
                         f"| {_fmt(_percentile(values,95))} |")
    lines += ["", "## Цена и объём работы", "", "| Показатель | N | Среднее | P95 | Сумма |",
              "|---|---:|---:|---:|---:|"]
    for key, name in (("costs", "Ответ с сохранённой правкой, ₽"), ("editor_costs", "Запуск редактора, ₽"),
                      ("steps", "Шаги за запуск редактора"),
                      ("requests", "Запросы к модели за запуск редактора")):
        values = data[key]
        lines.append(f"| {name} | {len(values)} | {_fmt(mean(values) if values else None)} "
                     f"| {_fmt(_percentile(values,95))} | {_fmt(sum(values) if values else None)} |")
    lines += ["", f"Ответов с неполной ценой вне расчёта — {data['missing']}.",
              "", "## Надёжность и использование памяти", "",
              "| Показатель | Событий | Всего | Доля |", "|---|---:|---:|---:|"]
    for label, (n, denominator) in data["rates"].items():
        rate = _fmt(100 * n / denominator) + " %" if denominator else "—"
        lines.append(f"| {label} | {n} | {denominator} | {rate} |")
    lines += ["", "## Рост отчёта", "", "| Версия | Знаков в отчёте | Знаков в материалах | Запросы |",
              "|---:|---:|---:|---:|"]
    lines += [f"| {v} | {report} | {materials} | {count} |" for v,report,materials,count in data["memory"]]
    lines += ["", "## Цитаты по версиям", "",
              "| Отчёт | Версия | Ссылки на материалы | С цитатой | Доля | На реплики |",
              "|---:|---:|---:|---:|---:|---:|"]
    for index, version, materials, quoted, messages in data["links"]:
        share = _fmt(100 * quoted / materials) + " %" if materials else "—"
        lines.append(f"| {index} | {version} | {materials} | {quoted} | {share} | {messages} |")
    lines += ["", "Считаем каждую ссылку с явно указанной цитатой. На странице старой версии "
              "могут дополнительно отображаться дословные выдержки из текста раздела."]
    lines += ["", "Процентили по ближайшему рангу. Прочерк означает отсутствие измерений.",
              "Для цены суммируются все вызовы одного трейса с ответом и сохранённой версией.",
              "Сбой обновления учитывается один раз на трейс, если все завершённые попытки редактора неудачны.",
              "После открытия источника учитывается последующая правка раздела в том же успешном запуске.",
              "Оглавление определяется по неполному набору видимых разделов на первом шаге.",
              "Учтены материалы до последней обработанной реплики по текущей привязке текста."]
    return "\n".join(lines) + "\n"


def main(args=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", default=os.getenv("KNIT_DB", "runs/knit.sqlite"))
    p.add_argument("--output", type=Path, default=Path("runs"))
    p.add_argument("--book")
    p.add_argument("--stage")
    p.add_argument("--since", type=date.fromisoformat)
    p.add_argument("--until", type=date.fromisoformat)
    opts = p.parse_args(args)
    with closing(journal(opts.db)) as db:
        data = metrics(db, book=opts.book, stage=opts.stage, since=opts.since and str(opts.since),
                       until=opts.until and str(opts.until))
    text = markdown(data)
    html = MarkdownIt("commonmark", {"html": False}).enable("table").render(text)
    opts.output.mkdir(exist_ok=True, parents=True)
    (opts.output/"dashboard.md").write_text(text, encoding="utf-8")
    (opts.output/"dashboard.html").write_text("""<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Knit · Работа чата и редактора</title>
<style>body{font:16px/1.5 system-ui;color:#22273b;max-width:950px;margin:auto;padding:2vw 4vw}
h1{color:#554bd8}h2{font-size:21px;margin-top:2em}table{width:100%;border-collapse:collapse}
th,td{text-align:right;font-variant-numeric:tabular-nums;padding:.55em;border-bottom:1px solid #dedde9}
th{background:#f3f2ff}th:first-child,td:first-child{text-align:left}tr:hover{background:#f4faf9}
p{color:#505768} @media(max-width:600px){table{font-size:13px;display:block;overflow:auto}}</style>
<body>""" + html + "</body></html>", encoding="utf-8")


if __name__ == "__main__":
    main()
