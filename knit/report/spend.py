# SPDX-License-Identifier: AGPL-3.0-only
"""Rebuild spend totals from the journals in this working copy."""
import argparse
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path


def summarize(paths):
    stages = {}
    latest, balance, unknown = 0, None, 0
    for path in sorted({p.resolve() for p in paths}):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            cols = {r[1] for r in db.execute("PRAGMA table_info(model_calls)")}
            if "cost_rub" not in cols:
                continue
            fallback = "'t9-calibration'" if "calibration" in path.parts else "'dev'"
            stage = f"coalesce(stage,{fallback})" if "stage" in cols else fallback
            if "balance_rub" in cols:
                row = db.execute("SELECT started_ms+elapsed_ms,balance_rub FROM model_calls "
                                 "WHERE balance_rub IS NOT NULL ORDER BY 1 DESC LIMIT 1").fetchone()
                if row and row[0] > latest:
                    latest, balance = row
            for key, count, cost, inp, out, missing in db.execute(
                    f"SELECT {stage},count(*),sum(cost_rub),sum(input_tokens),sum(output_tokens),"
                    "count(*)-count(cost_rub) FROM model_calls WHERE error IS NOT 'budget' GROUP BY 1"):
                group = stages.setdefault(key, dict(calls=0, cost_rub=0, input_tokens=0, output_tokens=0))
                group["calls"] += count
                group["cost_rub"] = round(group["cost_rub"] + (cost or 0), 6)
                group["input_tokens"] += inp or 0
                group["output_tokens"] += out or 0
                unknown += missing
    return dict(total_rub=round(sum(g["cost_rub"] for g in stages.values()), 6),
                stages=stages, unpriced=unknown, balance_rub=balance,
                balance_at=datetime.fromtimestamp(latest/1000, timezone.utc).isoformat() if latest else None,
                updated_at=datetime.now(timezone.utc).isoformat())


def refresh(root=None):
    root = Path(root or "runs").resolve()
    root.mkdir(exist_ok=True, parents=True)
    # A short SQLite write lock serializes rebuilds, including across processes.
    # This file holds no accounting data. Only model_calls is authoritative.
    with closing(sqlite3.connect(root / ".spend.lock", timeout=30)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        paths = {p.resolve() for p in root.rglob("*.sqlite") if p.is_file()}
        configured = Path(os.environ.get("KNIT_DB", "runs/knit.sqlite"))
        if configured.is_file():
            paths.add(configured.resolve())
        data = summarize(paths)
        with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False, encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(f.name, root / "spend.json")
    return data


class BudgetReached(RuntimeError):
    pass


_warned = set()


def check():
    try:
        limit = Decimal(os.getenv("KNIT_BUDGET_RUB", "10000"))
    except ArithmeticError:
        raise BudgetReached("Проверьте KNIT_BUDGET_RUB, нужна сумма в рублях.") from None
    total = Decimal(str(refresh()["total_rub"]))
    if not limit.is_finite() or total >= limit:
        raise BudgetReached(f"Потрачено {total} ₽. Лимит {limit} ₽. Для продолжения повысьте KNIT_BUDGET_RUB.")
    for threshold in (80, 50):
        if 100 * total >= threshold * limit:
            if (limit, threshold) not in _warned:
                print(f"Бюджет Knit использован на {total/limit:.0%} ({total} из {limit} ₽)", file=sys.stderr)
                _warned.add((limit, threshold))
            break


def chat_costs(store, session):
    groups = dict(store.db.execute("""
        SELECT caller,coalesce(sum(cost_rub),0) FROM model_calls
        WHERE book=? AND user_ref GLOB ? GROUP BY caller
    """, (store.book, f"s{session}.*")))
    return dict(chat=sum(groups.values()), assistant=groups.get("chat", 0),
                editor=groups.get("editor", 0), title=groups.get("title", 0))


async def show_settings(store, session=None):
    import chainlit as cl
    from chainlit.input_widget import TextInput

    data = refresh()
    amounts = chat_costs(store, session)
    fields = [("chat", "Этот чат", amounts["chat"]),
              ("assistant", "Ответы ассистента", amounts["assistant"]),
              ("editor", "Правка отчёта", amounts["editor"])]
    if amounts["title"]:
        fields.append(("title", "Название чата", amounts["title"]))
    fields.extend([("total", "Всего в этой копии Knit", data["total_rub"]),
                   ("balance", "Остаток по последнему ответу провайдера", data["balance_rub"])])
    await cl.ChatSettings([
        TextInput(id="spend_" + key, label=label, disabled=True,
                  initial=f"{amount:.2f} ₽" if amount is not None else "Нет данных")
        for key, label, amount in fields
    ]).send()


def report(data):
    lines = ["# Расходы Knit", "", f"Снимок на {data['updated_at']}. По журналам этой копии — {data['total_rub']:.2f} ₽. "
             f"Вызовов без цены — {data['unpriced']}.", ""]
    if data["balance_rub"] is not None:
        lines += [f"Остаток по ответу провайдера на {data['balance_at']} — {data['balance_rub']:.2f} ₽.", ""]
    lines += ["| Этап | Вызовы | Вход | Выход | ₽ |", "|---|---:|---:|---:|---:|"]
    for key, g in sorted(data["stages"].items()):
        lines.append(f"| {key} | {g['calls']} | {g['input_tokens']} | {g['output_tokens']} | {g['cost_rub']:.2f} |")
    return "\n".join(lines)+"\n"


if __name__ == "__main__":
    from .llm import load_env
    load_env()
    parser = argparse.ArgumentParser()
    parser.add_argument("--md", type=Path)
    target = parser.parse_args().md
    text = report(refresh())
    print(text)
    if target:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
