# SPDX-License-Identifier: AGPL-3.0-only
"""Run or resume a single long research conversation with a fresh chat every ten turns."""
import argparse
import asyncio
import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
from tokenizers import Tokenizer

from knit.report import journal, spend
from knit.report.chat import PROMPT, answer, model_client
from knit.report.papers import EuropePMC
from knit.report.store import Store
from .limits import Budget, StopRun, spent, unknown_reserve, missing_reserve
from .preflight import quiet
from .export import export

SIMULATOR = Path("knit/report/prompts/simulator.md").read_text(encoding="utf-8")
TOKENIZER_SHA = "ff15eb925890d6b71b5160de4b846fbd13178438ab463b38ecc953e8cd1dcb3e"
TOKENIZER_URL = "https://huggingface.co/XiaomiMiMo/MiMo-V2.6-Pro-RL/resolve/main/tokenizer.json"


def tokenizer(path=Path("runs/tokenizer.json")):
    if not path.exists():
        r = httpx.get(TOKENIZER_URL, follow_redirects=True, timeout=90)
        r.raise_for_status()
        path.write_bytes(r.content)
    if hashlib.sha256(path.read_bytes()).hexdigest() != TOKENIZER_SHA:
        raise StopRun("Изменился словарь MiMo. Проверьте версию.")
    return Tokenizer.from_file(str(path))


def simulation(agenda, n, total, history):
    prompt = SIMULATOR.format(persona=agenda["persona"], topic=agenda["topic"],
                              agenda="\n".join(agenda["agenda"]), exchange=n, total=total,
                              instruction="")
    older = [text for _, role, text in history[:-6] if role == "user"]
    recent = [f"{role}: {text}" for _, role, text in history[-6:]]
    return [dict(role="system", content=prompt),
            dict(role="user", content="\n\n".join(older + recent) or "Начни исследование.")]


async def simulate(store, client, trace_id, session, ref, messages, budget):
    meta = journal.metadata(trace_id, messages, temperature=client.temperature,
                            max_tokens=client.extra_body["max_tokens"], started_ms=round(time.time()*1000))
    started = time.monotonic()
    text, usage, error, first, finish = "", {}, None, None, None
    try:
        spend.check()
        budget(messages, {})
        async for part in client.astream(messages):
            usage.update(part.response_metadata.get("raw_usage") or {})
            finish = part.response_metadata.get("finish_reason") or finish
            if part.text and first is None:
                first = round((time.monotonic() - started) * 1000)
            text += part.text
        if not text.strip() or finish != "stop":
            error = finish or "empty"
    except (StopRun, spend.BudgetReached):
        error, usage = "budget", {"cost": 0}
        raise
    except Exception as exc:
        error = type(exc).__name__
        raise StopRun(error) from None
    finally:
        elapsed = round((time.monotonic() - started)*1000)
        store.finish(session, ref, client.model_name, messages, text, usage, elapsed, error,
                     caller="simulator", meta=meta, finish_reason=finish, ttft_ms=first,
                     state_read={"prior_questions": int((session-1)*10 + len(store.history(session))/2),
                                 "recent_messages": min(6, (session-1)*20 + len(store.history(session)))})
    if error:
        raise StopRun(error)
    return text


def opened_abstract(db):
    """A failed full-text fetch counts only if the reader actually received the saved abstract."""
    return bool(db.execute("""SELECT 1 FROM tool_calls t
        JOIN chat_papers p ON p.book=t.book AND 'd'||p.num=json_extract(t.output,'$.ref')
        WHERE t.name='open_paper' AND t.outcome='partial'
        AND length(trim(p.abstract))>0 AND instr(json_extract(t.output,'$.text'),p.abstract)>0
        AND EXISTS (SELECT 1 FROM tool_calls s WHERE s.name='search_papers' AND s.error IS NULL
                    AND s.trace_id=t.trace_id AND s.book=t.book AND s.rowid<t.rowid) LIMIT 1""").fetchone())


def checks(folder, *, m2x3=False):
    probe = folder / "probe.json"
    total = Decimal(json.loads(probe.read_text())["cost_rub"]) if probe.exists() else Decimal(0)
    if not total.is_finite() or total < 0:
        raise StopRun("Проверьте цену пробы")
    for i in range(1, 2 if m2x3 else 4):
        path = folder / f"check-{i}.sqlite"
        if not path.exists():
            raise StopRun("Запустите bench.preflight")
        with closing(sqlite3.connect(path)) as db:
            expected = hashlib.sha256(PROMPT.encode()).hexdigest()
            if not db.execute("SELECT 1 FROM model_calls WHERE reply_ref IS NOT NULL AND prompt_sha=?",
                              (expected,)).fetchone():
                raise StopRun("Контрольный ответ получен с другим промптом. Повторите проверку.")
            found = db.execute("SELECT count(DISTINCT name) FROM tool_calls WHERE error IS NULL").fetchone()[0]
            if found < 2 and not (m2x3 and opened_abstract(db)):
                raise StopRun("Нет успешной проверки поиска и открытия статей")
            if not db.execute("SELECT 1 FROM chat_messages WHERE role='assistant'").fetchone():
                raise StopRun("Нет ответа в проверке поиска")
    reserve = Decimal(0)
    for path in folder.glob("check*.sqlite"):
        with closing(sqlite3.connect(path)) as db:
            total += spent(db)
            if db.execute("SELECT count(*) FROM model_calls WHERE cost_rub IS NULL").fetchone()[0]:
                reserve += unknown_reserve(db)
    return total, reserve


async def run(args, *, m2x3=False):
    agenda = json.loads(args.plan.read_text(encoding="utf-8"))
    folder = Path("runs/calibration") / agenda["id"]
    folder.mkdir(parents=True, exist_ok=True)
    os.environ["KNIT_STAGE"] = "t9-calibration"
    client = model_client()
    # Restrict routing to providers within the price ceiling used by Budget.
    client.extra_body["provider"] = {"order": ["xiaomi", "deepinfra"], "allow_fallbacks": False}
    preflight, reserve = checks(folder.parent, m2x3=m2x3)
    tok = tokenizer()
    with closing(Store(folder / "journal.sqlite", agenda["id"])) as store:
        db = store.db
        # The editor and offline exporter can read while the chat logs a paid call.
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("""CREATE TABLE IF NOT EXISTS exchanges(
            n INTEGER PRIMARY KEY, session INTEGER, ref TEXT, trace_id TEXT UNIQUE,
            started_ms INTEGER, done_ms INTEGER)""")
        missing = sum(amount for amount, _ in missing_reserve(folder))
        if args.max_rub <= preflight + reserve + missing:
            raise StopRun("Цена проверок и резерв исчерпали лимит прогона")
        budget = Budget(db, args.max_rub - preflight - reserve - missing, tok)
        meta = dict(agenda_sha=hashlib.sha256(args.plan.read_bytes()).hexdigest(),
                    model=client.model_name, route=client.extra_body["provider"],
                    prompt_sha=hashlib.sha256(PROMPT.encode()).hexdigest(),
                    simulator_sha=hashlib.sha256(SIMULATOR.encode()).hexdigest(),
                    tokenizer_sha=TOKENIZER_SHA, preflight_rub=str(preflight), reserve_rub=str(reserve))
        if m2x3:
            meta["protocol"] = "m2x3"
            meta["preflight_required"] = 1
            meta["preflight_journals"] = sorted(p.name for p in folder.parent.glob("check*.sqlite"))
        manifest = folder / "manifest.json"
        if not manifest.exists() or "plan_exchanges" in json.loads(manifest.read_text()):
            meta["plan_exchanges"] = agenda["exchanges"]
        if manifest.exists() and json.loads(manifest.read_text()) != meta:
            raise StopRun("Параметры изменились, проверьте manifest.json")
        manifest.write_text(json.dumps(meta, indent=2))
        if m2x3:
            from .m2x3_papers import Papers
            papers = Papers(folder)
        else:
            papers = EuropePMC()
        for n in range(1, args.exchanges+1):
            session = (n-1)//10 + 1
            if session not in store.sessions():
                store.new_session()
            row = db.execute("SELECT trace_id,done_ms FROM exchanges WHERE n=?", (n,)).fetchone()
            if row and row[1]:
                continue
            trace = row[0] if row else uuid4().hex
            ref = f"s{session}.{2*((n-1)%10)+1}"
            with db:
                db.execute("INSERT OR IGNORE INTO exchanges VALUES (?,?,?,?,?,NULL)",
                           (n, session, ref, trace, round(time.time()*1000)))
            try:
                recent = store.history(session)
                if len(recent) == 2*((n-1)%10):
                    history = [msg for i in range(1, session+1) for msg in store.history(i)]
                    messages = simulation(agenda, n, meta.get("plan_exchanges", 20), history)
                    text = await simulate(store, client, trace, session, ref, messages, budget)
                    store.ask(session, text)
                    with db:
                        db.execute("UPDATE model_calls SET state_written=? WHERE trace_id=? "
                                   "AND caller='simulator' AND outcome='ok'",
                                   (journal.pack({"message": ref}), trace))
                if store.history(session)[-1][1] == "user":
                    _, error = await answer(store, session, ref, client, quiet, papers=papers,
                                            guard=budget, trace_id=trace)
                    if error:
                        raise StopRun(error)
                with db:
                    db.execute("UPDATE exchanges SET done_ms=? WHERE n=?", (round(time.time()*1000), n))
                print(f"{n}/{args.exchanges}, {spent(db)} ₽ + {preflight} ₽ checks", flush=True)
            finally:
                export(store, folder, tok, preflight, agenda)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("plan", type=Path, nargs="?", default=Path("eval/dialogs/agendas/reward-long.json"))
    parser.add_argument("--max-rub", type=Decimal, default=Decimal(300))
    parser.add_argument("--exchanges", type=int, default=20)
    parser.add_argument("--export-only", action="store_true", help="Пересобрать файлы без вызовов модели")
    args = parser.parse_args()
    if args.export_only:
        agenda = json.loads(args.plan.read_text(encoding="utf-8"))
        key = agenda["id"]
        folder = Path("runs/calibration") / key
        meta = json.loads((folder/"manifest.json").read_text())
        if not (folder/"journal.sqlite").is_file() or not Path("runs/tokenizer.json").exists():
            parser.error("Нужны локальные журнал и словарь")
        with closing(Store(folder/"journal.sqlite", key)) as store:
            store.db.execute("BEGIN")
            export(store, folder, tokenizer(), Decimal(meta["preflight_rub"]), agenda)
        return
    if not args.max_rub.is_finite() or args.max_rub <= 0 or args.exchanges < 1:
        parser.error("Проверьте бюджет и число обменов")
    for attempt in range(3):
        try:
            asyncio.run(run(args))
            return
        except (StopRun, spend.BudgetReached) as exc:
            if attempt < 2 and str(exc) in {"timeout", "APITimeoutError", "ReadTimeout", "empty",
                                          "APIConnectionError", "OpenAIConnectionError"}:
                time.sleep(2**(attempt+1))
                continue
            data = spend.refresh()
            raise SystemExit(f"{exc}. Подтверждено в этой копии {data['total_rub']:.2f} ₽. "
                             f"Последний остаток — {data['balance_rub']} ₽. "
                             "Повторите команду для продолжения с места остановки.") from None


if __name__ == "__main__":
    main()
