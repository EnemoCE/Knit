# SPDX-License-Identifier: AGPL-3.0-only
"""M3×3. Without --live only check fixtures and print a budget estimate."""
import argparse
import asyncio
from contextlib import closing
from decimal import Decimal
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from knit.report import llm
from knit.report.chat import model_client
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions
from . import m3, m3_cases
from .calibrate import tokenizer
from .judge import OpenPilot, select
from .limits import INPUT_RATE, OUTPUT_RATE, JUDGE, JUDGE_INPUT, JUDGE_OUTPUT, StopRun, spent, unknown_reserve

DATA = m3_cases.ROOT / "eval/dialogs/m3x3"
PREFIX = Path(__file__).with_name("fixtures") / "m3-prefix.json"
PREP = Path("runs/m3x3_cases")
RUN = Path("runs/m3x3")
OUT = Path("results/report/pilot/m3x3")
LIMIT = Decimal(500)


def cases(folder=PREP):
    data = m3_cases.cases(folder, data=DATA)
    for case, original in zip(data, m3_cases.cases(m3.OUT)):
        questions = case["questions"]
        if (len(case["exchanges"]) != 9 or len(case["chat"]) != 3 * len(original["chat"])
                or len(questions) != 21 or case["exchanges"][:3] != original["exchanges"]
                or questions[:7] != original["questions"]
                or sum(q["kind"] == "absent" for q in questions) != 3
                or sum(bool(q["focus"]) for q in questions) != 9):
            raise StopRun(f"Проверьте расширенный набор {case['id']}")
    return data


def seed(data, folder=PREP):
    """Import only synthetic snapshots and notes. No paid call, billing row or trace is copied."""
    prefix = json.loads(PREFIX.read_text(encoding="utf-8"))
    for case in data:
        key = case["id"]
        saved = prefix[key]
        first = case["chat"].split("\n\n[s1.7 ", 1)[0]
        if (hashlib.sha256(first.encode()).hexdigest() != saved["sha256"]
                or len(saved["reports"]) != 3 or len(saved["notes"]) != 3):
            raise StopRun(f"Начало М3 изменилось в {key}")
        with closing(Store(folder / "journal.sqlite", key)) as store:
            if not store.sessions():
                store.new_session()
            versions = Versions(store)
            previous = store.history(1)
            if [(r,t) for r,_,t in previous] != list(case["sources"].items())[:len(previous)]:
                raise StopRun("Сценарий изменился с предыдущего запуска")
            for n, raw in enumerate(saved["reports"], 1):
                pair = case["exchanges"][n-1]
                if len(previous) < 2*n-1:
                    store.ask(1, pair["user"])
                if len(previous) < 2*n:
                    store.local_reply(1, pair["assistant"])
                before = versions.get()
                if not before or before.number < n:
                    known = {s.id for s in before.report.sections} if before else set()
                    sections = tuple(Section(s["title"], s["body"], s["id"] if s["id"] in known else "new")
                                     for s in raw["sections"])
                    versions.save(Report(raw["title"], sections), f"m3-prefix-{n}", "Перенос из М3",
                                  [f"s1.{2*n-1}", f"s1.{2*n}"], base=n-1)
                item = versions.get(n)
                expected = Report(raw["title"], tuple(Section(**s) for s in raw["sections"]))
                if item.report != expected or item.operation != f"m3-prefix-{n}":
                    raise StopRun(f"Снимок {key}, версия {n}, не совпал")
            for field, text in (("report", m3_cases.report_text(item)), ("notes", "\n\n".join(saved["notes"]))):
                original = m3_cases.ROOT / m3.OUT / f"{key}-{field}.md"
                if original.read_text(encoding="utf-8").strip() != text.strip():
                    raise StopRun(f"Материал {key}-{field} не совпадает с опубликованным М3")
    return prefix


async def prepare(client, maximum, data, folder=PREP):
    prefix = seed(data, folder)
    with closing(Store(folder / "journal.sqlite", "m3x3")) as store:
        guarded = m3_cases.Guarded(client, store.db, maximum, ceiling=LIMIT)
        jobs = [m3_cases.replay(c, guarded, folder, reused_notes=prefix[c["id"]]["notes"]) for c in data]
        results = await asyncio.gather(*jobs, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result


class Reservations:
    """Hold the worst-case price of both attempts until Pilot.call has journaled usage."""
    def __init__(self, db, maximum):
        self.db = db
        self.maximum = maximum
        self.held = Decimal(0)
        self.changed = asyncio.Condition()

    def wrap(self, pilot):
        call = pilot.call
        model = pilot.client.model_name
        if model not in ("mimo-v2.6-pro", JUDGE):
            raise StopRun("Нет тарифа для этой модели")
        inp, out = (JUDGE_INPUT, JUDGE_OUTPUT) if model == JUDGE else (INPUT_RATE, OUTPUT_RATE)
        maximum = pilot.client.extra_body["max_tokens"]

        async def guarded(kind, key, messages, instruction, validate_output):
            size = len(json.dumps([messages, {}], ensure_ascii=False).encode())
            price = (size + 4096) * inp + maximum * out + Decimal("0.10")
            async with self.changed:
                while True:
                    available = self.maximum - spent(self.db) - unknown_reserve(self.db)
                    if self.held + 2*price <= available:
                        hold = 2*price
                        break
                    if not self.held:
                        # Only one request fits. The original preflight inside
                        # Pilot.call still checks every attempt, skipping hits.
                        hold = max(available, Decimal("0.01"))
                        break
                    await self.changed.wait()
                self.held += hold
            try:
                return await call(kind, key, messages, instruction, validate_output)
            finally:
                async with self.changed:
                    self.held -= hold
                    self.changed.notify_all()
        pilot.call = guarded


def readers(store, client, tok, maximum, judge=None):
    pilot = OpenPilot(store, client, tok, maximum, judge=judge)
    reservations = Reservations(store.db, maximum)
    reservations.wrap(pilot)
    reservations.wrap(pilot.judge)
    return pilot


class Batches:
    """Keep the M3 batch size, mixing early and late questions in each request."""
    def __init__(self, pilot, data):
        self.pilot = pilot
        self.group = {q["id"]: i % 3 for case in data for i,q in enumerate(case["questions"])}

    async def read(self, method, context, questions, repeat):
        merged = dict(method=method, repeat=repeat, trace_by_id={}, judge_traces_by_id={},
                      answers={}, grades={}, judge_traces=[])
        subsets = [[q for q in questions if self.group[q["id"]] == batch] for batch in range(3)]
        jobs = [self.pilot.read(f"{method}/batch-{i+1}", context, subset, repeat)
                for i,subset in enumerate(subsets) if subset]
        rows = await asyncio.gather(*jobs, return_exceptions=True)
        for subset, row in zip(filter(bool, subsets), rows):
            if isinstance(row, BaseException):
                raise row
            merged.setdefault("trace", row["trace"])
            merged["context_tokens"] = row["context_tokens"]
            merged["judge_traces"].extend(row["judge_traces"])
            for field in ("grades", "answers"):
                merged[field].update(row[field])
            for q in subset:
                merged["trace_by_id"][q["id"]] = row["trace"]
                merged["judge_traces_by_id"][q["id"]] = row["judge_traces"]
        return merged


def totals(folder):
    db = folder / "journal.sqlite"
    if not db.is_file():
        return Decimal(0), Decimal(0)
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        return spent(conn), unknown_reserve(conn)


def available(maximum, stage, prep=PREP, run=RUN):
    """Each step's guard counts its own history. Deduct only the other database here."""
    other = run if stage == "prepare" else prep
    remaining = maximum - sum(totals(other))
    if not maximum.is_finite() or maximum > LIMIT or remaining <= 0:
        raise StopRun("Лимит М3×3 исчерпан")
    return remaining


def export(out, db, data, results, reader, prep=PREP):
    m3.report(out, db, data, results, reader, JUDGE, title="М3×3", protocol="report-m3x3")
    a,b = totals(prep)
    c,d = spent(db),unknown_reserve(db)
    lines = ["", "## Итог по отобранным вопросам", "",
             "| Материал | Полностью верно | Частично | Остальные |",
             "|---|---:|---:|---:|"]
    for method, label in zip(m3.METHODS, ("Без контекста", "Весь чат", "Заметки", "Отчёт")):
        grades = [g["verdict"] for group in results.values()
                  for g in group["rows"].get(method, {}).get("grades", {}).values()]
        lines.append(f"| {label} | {m3.ratio(grades.count('correct'),len(grades))} | "
                     f"{grades.count('partial')} | {grades.count('incorrect')} |")
    lines += ["", "На каждый сценарий отведено три пакета до семи вопросов каждый. "
              "Из М3 перенесены первые три обмена каждого диалога, девять снимков и девять заметок. "
              "Начальные 21 вопрос совпадают с М3, поэтому это продолжение исходного теста. "
              "Все вопросы проверяются по полному девятишаговому материалу соответствующего метода. "
              "Сравнение с прежними результатами зависит и от состава пакетов.", "",
              f"Подготовка продолжений — {a:.2f} ₽, резерв {b:.6f} ₽. "
              f"Всего за М3×3 подтверждено {a+c:.2f} ₽, резерв {b+d:.6f} ₽, с резервом {a+b+c+d:.6f} ₽. "
              "Ранее оплаченные вызовы М3 не включены повторно.", ""]
    with (out/"summary.md").open("a", encoding="utf-8") as file:
        file.write("\n".join(lines))


async def run(args):
    data = cases()
    if not args.live:
        with TemporaryDirectory() as tmp:
            seed(data, Path(tmp))
        for case in data:
            print(case["id"], "· 9 обменов · 21 вопрос ·", len(case["chat"]), "знаков")
        print("Ориентир новых расходов по ценам М3 · 2 × 33,59 + 3 × 61,73 = 252,37 ₽ без резервов")
        return
    llm.load_env()
    os.environ["KNIT_STAGE"] = "pilot-m3x3"
    maximum = available(args.max_rub, args.stage)
    if args.stage == "prepare":
        os.environ["KNIT_MAX_TOKENS"] = "32768"
        client = model_client()
        client.extra_body["provider"] = {"order": ["xiaomi", "deepinfra"], "allow_fallbacks": False}
        await prepare(client, maximum, data)
    else:
        screening = args.stage == "screen"
        m3.validate(data, screening)
        if not Path("runs/tokenizer.json").is_file():
            raise StopRun("Нужен локальный словарь MiMo runs/tokenizer.json")
        os.environ["KNIT_MAX_TOKENS"] = "16384"
        with closing(Store(RUN/"journal.sqlite", "pilot-m3x3")) as store:
            client = model_client()
            pilot = Batches(readers(store, client, tokenizer(), maximum), data)
            results = await m3.evaluate(pilot, data, select, screening)
            m3.save_json(RUN/"screen.json", m3.screen(data, results))
            if not screening:
                export(OUT, store.db, data, results, client.model_name)
    print("С резервами М3×3",sum(totals(PREP))+sum(totals(RUN)),"₽")


def progress(prep=PREP, run=RUN):
    """Public metrics from the two synthetic journals, without prompts or credentials."""
    def count(folder, sql):
        db = folder / "journal.sqlite"
        if not db.is_file():
            return 0
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            return conn.execute(sql).fetchone()[0]
    prepared = count(prep, "SELECT count(DISTINCT book||triggers) FROM editor_runs WHERE outcome IN ('ok','unchanged')")
    notes = count(prep, "SELECT count(DISTINCT trace_id) FROM model_calls WHERE caller='append-notes' AND outcome='ok'")
    imported = count(prep, "SELECT count(*) FROM report_versions WHERE operation LIKE 'm3-prefix-%'")
    reads = count(run, "SELECT count(DISTINCT trace_id) FROM model_calls WHERE caller='reader' AND outcome='ok'")
    votes = count(run, "SELECT count(DISTINCT trace_id) FROM model_calls WHERE caller='judge' AND outcome='ok'")
    a,b = totals(prep)
    c,d = totals(run)
    return "\n".join(["# М3×3 · Ход проверки", "",
        "Три синтетических диалога, 27 обменов, 63 вопроса. Измерения после отсева зависят от числа прошедших вопросов.", "",
        f"- Из М3 перенесено без повторной оплаты — {imported}/9 пар отчёт и заметка.",
        f"- Новые обновления отчёта — {prepared}/18. Новые заметки — {notes}/18.",
        f"- Успешные чтения с отсевом — {reads}/45. Оценки DeepSeek — {votes}/90.", "",
        "| Этап | Подтверждено, ₽ | Резерв, ₽ | С резервом, ₽ |", "|---|---:|---:|---:|",
        f"| Подготовка | {a:.2f} | {b:.6f} | {a+b:.6f} |",
        f"| Чтения и судейство | {c:.2f} | {d:.6f} | {c+d:.6f} |",
        f"| Всего | {a+c:.2f} | {b+d:.6f} | {a+b+c+d:.6f} |", "",
        "Учтены завершённые попытки, включая запросы с неизвестной ценой. "
        "Работающие запросы дополнительно резервируются в памяти процесса.", ""])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("prepare","screen","compare"))
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--max-rub", type=Decimal)
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    if args.status:
        print(progress())
        return
    if args.live and (not args.stage or args.max_rub is None or not args.max_rub.is_finite() or not 0 < args.max_rub <= LIMIT):
        parser.error("--live требует --stage и общий предел --max-rub до 500 ₽")
    if not args.live:
        asyncio.run(run(args))
        return
    RUN.mkdir(parents=True, exist_ok=True)
    with (RUN / "run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        asyncio.run(run(args))


if __name__ == "__main__":
    main()
