# SPDX-License-Identifier: AGPL-3.0-only
"""Repeat the last editor update exactly once on an independent, budgeted copy."""
import argparse
import asyncio
from contextlib import closing
from decimal import Decimal
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from knit.report import editor, rebuild, spend, wishes
from knit.report.chat import model_client
from knit.report.render import page_html
from knit.report.store import Store
from knit.report.versions import Versions
from .calibrate import tokenizer
from .limits import Budget, StopRun, spent, unknown_reserve


def prepare(source, out):
    """Preserve messages, sources and reports without charging historical calls twice."""
    with closing(sqlite3.connect(source.resolve().as_uri()+"?mode=ro", uri=True)) as src:
        books = src.execute("SELECT DISTINCT book FROM report_versions").fetchall()
        if len(books) != 1:
            raise StopRun("Нужен снимок с одним отчётом")
        path = out/"journal.sqlite"
        if out.exists():
            raise StopRun("Каталог уже существует. Повторный запуск запрещён.")
        out.mkdir(parents=True, mode=0o700)
        with closing(sqlite3.connect(":memory:")) as copy:
            src.backup(copy)
            with copy:
                copy.execute("DELETE FROM model_calls")
                copy.execute("DELETE FROM tool_calls")
            with closing(sqlite3.connect(path)) as dest:
                copy.backup(dest)
    return path, books[0][0]


async def repeat(source, out, limit, client, tok):
    if not Decimal(0) < limit <= 100:
        raise StopRun("Нужен положительный лимит до 100 ₽")
    if client.model_name != "mimo-v2.6-pro":
        raise StopRun("Для этого прогона нужен MiMo Pro")
    os.environ["KNIT_STAGE"] = "report-size"
    path, book = prepare(source, out)
    with closing(Store(path, book)) as store:
        update = rebuild.target(store)
        if not update:
            raise StopRun("Нет обновления для повтора")
        latest, base, refs = update
        budget = Budget(store.db, limit, tok)
        client.extra_body["provider"] = {"order": ["xiaomi", "deepinfra"], "allow_fallbacks": False}

        def check(messages, params):
            budget(messages, params)
            print(f"Расход перед запросом — {spent(store.db):.2f} ₽", flush=True)

        try:
            version = await editor.edit(store, client, refs, f"repeat:{base}:{latest}:{uuid4().hex}",
                                        repeat_base=base, wishes=wishes.combined(store),
                                        before_request=check, network_retries=0, seconds=1800)
        finally:
            print(f"Списано {spent(store.db):.2f} ₽, резерв {unknown_reserve(store.db):.2f} ₽.", flush=True)
        target = out/f"report-v{version.number}.md"
        target.write_text(version.report.render(store.source), encoding="utf-8")
        html = page_html(version, Versions(store).history(), store.source)
        target.with_suffix(".html").write_text(html, encoding="utf-8")
        print(target)
        return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--max-rub", type=Decimal, required=True)
    args = parser.parse_args()
    if not args.max_rub.is_finite() or not 0 < args.max_rub <= 100:
        parser.error("Нужен положительный лимит до 100 ₽")
    if Path("runs").resolve() not in args.out.resolve().parents:
        parser.error("Укажите новый каталог в runs")
    if not Path("runs/tokenizer.json").exists():
        parser.error("Требуется словарь MiMo из калибровки")
    try:
        asyncio.run(repeat(args.source, args.out, args.max_rub, model_client(), tokenizer()))
    except (StopRun, spend.BudgetReached, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
