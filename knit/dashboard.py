# SPDX-License-Identifier: AGPL-3.0-only
"""Задача 15 «Дашборд»: статический HTML-отчёт по JSONL-трассам.

CLI: ``python -m knit.dashboard PATH`` читает JSONL-трассы (формат
``knit.traces``: trace_id, status, elapsed_ms, usage) и печатает
статический HTML в stdout: количество запросов, ошибки по статусам,
перцентили p50/p95 времени, суммарный usage при наличии и таблицу
trace_id. Все пользовательские данные экранируются html.escape,
отсутствие данных показывается явно. Только стандартная библиотека.
"""
import argparse
import json
import sys
from html import escape
from math import ceil
from pathlib import Path

# Статусы, не считающиеся ошибками; всё остальное — ошибка.
_OK_STATUSES = frozenset({"found", "insufficient_evidence", "candidates"})
_NO_STATUS = "(без статуса)"
_NO_TRACE_ID = "(без trace_id)"


def _is_number(value):
    """True if value is a real number (bool is not one here)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def read_records(path):
    """Read JSONL traces from ``path``; blank lines are skipped.

    A line that is not JSON, or is JSON but not an object, raises
    ValueError carrying the line number — the dashboard reports broken
    input explicitly instead of silently dropping data.
    """
    records = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"строка {number}: не JSON ({exc.msg})") from exc
            if not isinstance(record, dict):
                raise ValueError(f"строка {number}: ожидается JSON-объект")
            records.append(record)
    return records


def latencies(records):
    """Sorted list of numeric elapsed_ms values; bools are not numbers."""
    return sorted(float(record["elapsed_ms"]) for record in records
                  if _is_number(record.get("elapsed_ms")))


def percentile(values, q):
    """Nearest-rank percentile of a sorted sequence; None when empty."""
    if not values:
        return None
    index = max(0, ceil(q * len(values)) - 1)
    return values[index]


def error_counts(records):
    """Count records whose status is not among the successful ones."""
    counts = {}
    for record in records:
        status = record.get("status")
        if status in _OK_STATUSES:
            continue
        key = (status if isinstance(status, str) and status.strip()
               else _NO_STATUS)
        counts[key] = counts.get(key, 0) + 1
    return counts


def usage_totals(records):
    """Sum numeric usage fields over records; {} when no usage exists."""
    totals = {}
    for record in records:
        usage = record.get("usage")
        if isinstance(usage, dict) and usage:
            samples = [usage]
        else:
            events = record.get("events")
            if not isinstance(events, list):
                continue
            samples = [e.get("usage") for e in events if isinstance(e, dict)]
        for sample in samples:
            if isinstance(sample, dict):
                for key, value in sample.items():
                    if _is_number(value):
                        totals[key] = totals.get(key, 0) + value
    return totals


def _fmt(value):
    """Show an integer without decimals, a float with one decimal."""
    if value is None:
        return "нет данных"
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.1f}"


def render_html(records, source=""):
    """Build the static HTML page; every datum is escaped."""
    errors = error_counts(records)
    times = latencies(records)
    usage = usage_totals(records)
    parts = [
        "<!DOCTYPE html>",
        '<html lang="ru">',
        '<head><meta charset="utf-8">',
        "<title>Дашборд трасс</title></head>",
        "<body>",
        "<h1>Дашборд трасс</h1>",
    ]
    if source:
        parts.append(f"<p>Источник: <code>{escape(str(source))}</code></p>")
    parts.append("<h2>Запросы</h2>")
    parts.append(f"<p>Всего запросов: {len(records)}</p>")
    parts.append("<h2>Ошибки по статусам</h2>")
    if errors:
        parts.append("<table><thead><tr><th>статус</th>"
                     "<th>количество</th></tr></thead><tbody>")
        for status in sorted(errors):
            parts.append(f"<tr><td>{escape(str(status))}</td>"
                         f"<td>{errors[status]}</td></tr>")
        parts.append("</tbody></table>")
    else:
        parts.append("<p>Ошибок нет</p>")
    parts.append("<h2>Время отклика</h2>")
    if times:
        parts.append(f"<p>p50: {_fmt(percentile(times, 0.50))} мс, "
                     f"p95: {_fmt(percentile(times, 0.95))} мс "
                     f"(измерений: {len(times)})</p>")
    else:
        parts.append("<p>Время отклика: нет данных</p>")
    parts.append("<h2>Usage</h2>")
    if usage:
        parts.append("<table><thead><tr><th>поле</th>"
                     "<th>сумма</th></tr></thead><tbody>")
        for key in sorted(usage):
            parts.append(f"<tr><td>{escape(str(key))}</td>"
                         f"<td>{_fmt(usage[key])}</td></tr>")
        parts.append("</tbody></table>")
    else:
        parts.append("<p>usage: нет данных</p>")
    parts.append("<h2>trace_id</h2>")
    if records:
        parts.append("<table><thead><tr><th>#</th>"
                     "<th>trace_id</th></tr></thead><tbody>")
        for index, record in enumerate(records, 1):
            trace_id = record.get("trace_id")
            if not isinstance(trace_id, str) or not trace_id.strip():
                trace_id = _NO_TRACE_ID
            parts.append(f"<tr><td>{index}</td>"
                         f"<td>{escape(str(trace_id))}</td></tr>")
        parts.append("</tbody></table>")
    else:
        parts.append("<p>трасс нет</p>")
    parts.append("</body>")
    parts.append("</html>")
    return "".join(part + "\n" for part in parts)


def main(argv=None):
    """CLI entry point: python -m knit.dashboard PATH."""
    parser = argparse.ArgumentParser(
        prog="python -m knit.dashboard",
        description="Статический HTML-дашборд по JSONL-трассам.")
    parser.add_argument("path", type=Path, help="путь к JSONL-файлу трасс")
    args = parser.parse_args(argv)
    try:
        records = read_records(args.path)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    sys.stdout.write(render_html(records, source=str(args.path)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
