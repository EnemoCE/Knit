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


def reservation(request_bytes, max_tokens):
    # Upper estimate at the calibration rates, with room for message formatting.
    return round((request_bytes+4096)*0.000087 + (max_tokens or 131072)*0.000174 + .10, 6)


def summarize(paths):
    stages, balances = {}, []
    unknown = unstarted = 0
    reserve = 0.0
    for path in sorted({p.resolve() for p in paths}):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            cols = {r[1] for r in db.execute("PRAGMA table_info(model_calls)")}
            if not cols:
                continue
            def col(name, default="NULL"):
                return name if name in cols else default
            price = col("cost_rub", col("cost"))
            fallback = ("'t9-calibration'" if "calibration" in path.parts else
                        f"CASE WHEN {col('caller')} IN ('chat','title','editor','search','facts') THEN 'chat' ELSE 'dev' END")
            stage = f"coalesce({col('stage')},{fallback})"
            sent = f"({col('error')} IS NOT 'budget' OR coalesce({price},0)>0)"
            if "balance_rub" in cols:
                balances.extend(db.execute(f"""
                    SELECT started_ms+elapsed_ms,balance_rub,coalesce({price},0)
                    FROM model_calls WHERE balance_rub IS NOT NULL AND started_ms IS NOT NULL
                """))
            for key, count, cost, inp, out, cached, measured, editor, dialog, search in db.execute(
                    f"SELECT {stage},count(*),sum({price}),sum({col('input_tokens')}),"
                    f"sum({col('output_tokens')}),sum({col('cached_tokens')}),"
                    f"sum(CASE WHEN {col('cached_tokens')} IS NOT NULL THEN {col('input_tokens')} END),"
                    f"sum(CASE WHEN {col('caller')} IN ('editor','facts') THEN {price} END),"
                    f"sum(CASE WHEN {col('caller')} IN ('chat','title','search') THEN {price} END),"
                    f"sum(CASE WHEN {col('caller')}='search' THEN {price} END) "
                    f"FROM model_calls WHERE {sent} GROUP BY 1"):
                group = stages.setdefault(key, dict(calls=0, cost_rub=0, editor_rub=0, search_rub=0, conversation_rub=0, input_tokens=0,
                                                     output_tokens=0, cached_tokens=0, measured_tokens=0))
                group["calls"] += count
                group["search_rub"] = round(group["search_rub"] + (search or 0),6)
                group["editor_rub"] = round(group["editor_rub"] + (editor or 0),6)
                group["conversation_rub"] = round(group["conversation_rub"] + (dialog or 0),6)
                group["cost_rub"] = round(group["cost_rub"] + (cost or 0), 6)
                group["input_tokens"] += inp or 0
                group["output_tokens"] += out or 0
                group["cached_tokens"] += cached or 0
                group["measured_tokens"] += measured or 0
                group["cache_fraction"] = (group["cached_tokens"]/group["measured_tokens"]
                                           if group["measured_tokens"] else None)
            for error, started, size, maximum in db.execute(f"""
                SELECT {col('error')}, {col('ttft_ms')} IS NOT NULL OR length({col('response')})>0,
                       length(CAST({col('request')} AS BLOB)),{col('max_tokens')}
                FROM model_calls WHERE {sent} AND {price} IS NULL
            """):
                if not started and error in ("AuthenticationError", "PermissionDeniedError", "ConnectionRefusedError",
                                             "APIConnectionError", "OpenAIConnectionError", "HTTP_401", "HTTP_403"):
                    unstarted += 1
                    continue
                unknown += 1
                reserve += reservation(size or 0, maximum)
    balances.sort()
    latest, balance, _ = balances[-1] if balances else (0, None, None)
    delta = None
    if len(balances) > 1:
        delta = round(balances[0][1] - balance - sum(r[2] for r in balances[1:]), 6)
    return dict(total_rub=round(sum(g["cost_rub"] for g in stages.values()), 6),
                stages=stages, unpriced=unknown, unstarted=unstarted, reserve_rub=round(reserve, 6),
                balance_rub=balance, balance_difference_rub=delta,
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
        if os.getenv("KNIT_AUTH") == "1":
            paths.update(configured.with_name(configured.name + ".accounts").glob("*.sqlite"))
        data = summarize(paths)
        with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False, encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(f.name, root / "spend.json")
    return data


class BudgetReached(RuntimeError):
    pass


class UserBudgetReached(BudgetReached):
    """Safe to display to the current account without exposing the server balance."""


def message(error):
    if os.getenv("KNIT_AUTH") == "1" and not isinstance(error, UserBudgetReached):
        return "Общий лимит недоступен. Обратитесь к администратору."
    return str(error)


def check_account():
    from . import accounts
    actor = accounts.owner()
    limit = accounts.budget.rubles(actor.budget_kopecks)
    if limit is None:
        return
    data = summarize([actor.path]) if actor.path.is_file() else {}
    used = Decimal(str(data.get("total_rub", 0))) + Decimal(str(data.get("reserve_rub", 0)))
    if used >= limit:
        raise UserBudgetReached(f"Лимит аккаунта исчерпан. С учётом резерва использовано {used:.2f} ₽ "
                                f"из {limit:.2f} ₽. Попросите администратора увеличить лимит.")


_warned = set()


def check():
    try:
        limit = Decimal(os.getenv("KNIT_BUDGET_RUB", "10000"))
    except ArithmeticError:
        raise BudgetReached("Проверьте KNIT_BUDGET_RUB, нужна сумма в рублях.") from None
    try:
        if os.getenv("KNIT_AUTH") == "1":
            check_account()
        data = refresh()
    except (sqlite3.Error, OSError) as exc:
        raise BudgetReached("Нельзя проверить расход. Проверьте журналы в runs и повторите запрос.") from exc
    total = Decimal(str(data["total_rub"])) + Decimal(str(data["reserve_rub"]))
    if not limit.is_finite() or total >= limit:
        balance = data["balance_rub"]
        last = f"{balance:.2f} ₽" if balance is not None else "нет данных"
        raise BudgetReached(f"Потрачено {data['total_rub']:.2f} ₽, резерв {data['reserve_rub']:.2f} ₽. "
                            f"Лимит {limit} ₽. Последний остаток — {last}. Повысьте KNIT_BUDGET_RUB "
                            "и повторите запуск для продолжения с места остановки.")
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
                editor=groups.get("editor", 0)+groups.get("facts",0), title=groups.get("title", 0),
                **({"search":groups["search"]} if groups.get("search") else {}))


def card(data, chat):
    """Only monetary values and public category names go to the spending dialog."""
    categories = {}
    labels = {"t9-calibration": "Калибровка", "readers": "Проверка ответов", "reader": "Проверка ответов",
              "pilot-m1": "Длинный контекст", "pilot-m2": "Сохранение фактов",
              "pilot-m3": "Исправления", "dev": "Пробные запуски"}
    reports = conversations = search = 0
    for stage, group in data["stages"].items():
        amount = group["cost_rub"]
        if stage in ("dev", "chat", "editor"):
            reports += group["editor_rub"]
            search += group.get("search_rub",0)
            conversations += group["conversation_rub"]
            amount = round(amount - group["editor_rub"] - group["conversation_rub"],6)
        if amount > 0:
            label = labels.get(stage, "Другие проверки")
            categories[label] = round(categories.get(label,0) + amount,6)
    try:
        limit = float(os.getenv("KNIT_BUDGET_RUB","10000"))
    except ValueError:
        limit = 0
    return dict(total=data["total_rub"], balance=data["balance_rub"], extra=data["reserve_rub"],
                conversations=round(conversations,6), search=round(search,6), reports=round(reports,6),
                tests=round(sum(categories.values()),6), stages=categories, chat=chat,
                limit=limit if 0 < limit <= 2*data["total_rub"] else None)


def report(data):
    lines = ["# Расходы Knit", "", f"Снимок на {data['updated_at']}. По журналам этой копии — {data['total_rub']:.2f} ₽.",
             "", f"Резерв по вызовам без цены ({data['unpriced']}) — {data['reserve_rub']:.2f} ₽. "
             f"Без начала ответа и без резерва — {data['unstarted']}.", ""]
    if data["balance_rub"] is not None:
        lines += [f"Остаток по ответу провайдера на {data['balance_at']} — {data['balance_rub']:.2f} ₽.", ""]
    if data["balance_difference_rub"] is not None:
        lines += [f"Изменение остатка сверх списаний в ответах с балансом — {data['balance_difference_rub']:.2f} ₽. "
                  "Справочно за интервал от первого до последнего известного остатка. "
                  "Пополнения и другие клиенты влияют на разницу. Резерв автоматически не корректируется.", ""]
    lines += ["| Этап | Вызовы | Вход | Выход | Кэш / измеренный вход | ₽ |", "|---|---:|---:|---:|---:|---:|"]
    for key, g in sorted(data["stages"].items()):
        cache = (f"{g['cached_tokens']} / {g['measured_tokens']} ({g['cache_fraction']:.1%})"
                 if g["cache_fraction"] is not None else "нет данных")
        lines.append(f"| {key} | {g['calls']} | {g['input_tokens']} | {g['output_tokens']} | {cache} | {g['cost_rub']:.2f} |")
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
