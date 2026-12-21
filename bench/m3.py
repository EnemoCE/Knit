# SPDX-License-Identifier: AGPL-3.0-only
"""M3. Screen and compare four contexts on three fixed synthetic conversations."""
import argparse
import asyncio
import csv
import hashlib
import json
import os
import random
import sqlite3
from collections import Counter
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from knit.report import spend
from knit.report.chat import model_client
from knit.report.store import Store
from .calibrate import tokenizer
from .limits import StopRun, spent, unknown_reserve
from .pilot_report import FIELDS, measure

OUT = Path("results/report/pilot/m3")
DB = Path("runs/m3/journal.sqlite")
SCENARIOS = {"accumulation": "Накопление", "reversal": "Переворот", "dispute": "Спор"}
METHODS = {"no-context": "", "full-chat": "chat", "append-notes": "notes", "report-only": "report"}


def validate(cases, screening=False):
    if len(cases) != 3 or {c["id"] for c in cases} != set(SCENARIOS):
        raise StopRun("Нужны три разных сценария М3")
    for case in cases:
        for field in (["chat"] if screening else ["chat", "notes", "report"]):
            if not case[field].strip():
                raise StopRun(f"{case['id']} · ещё нет {field}")
        items = case["questions"]
        if not items or len({q["id"] for q in items}) != len(items):
            raise StopRun("Нужны вопросы с уникальными идентификаторами")
        for q in items:
            if "options" in q or not q["question"].strip() or not q["answer"].strip():
                raise StopRun("Нужны открытые вопросы с эталонами")


async def evaluate(pilot, cases, select, screening=False):
    """Use distinct cache keys per case. Evaluate both blind trials before filtering."""
    validate(cases, screening)
    results = {}
    for case in cases:
        key, questions = case["id"], case["questions"]
        controls = [await pilot.read(f"{key}/no-context", "", questions, i) for i in (1, 2)]
        kept = select(questions, controls)
        results[key] = dict(controls=controls, kept=[q["id"] for q in kept], rows={})
    if not screening:
        for case in cases:
            key = case["id"]
            group = results[key]
            kept = [q for q in case["questions"] if q["id"] in group["kept"]]
            if not kept:
                continue
            for method, field in METHODS.items():
                group["rows"][method] = (await pilot.read(f"{key}/{method}", case[field], kept, 1)
                                         if field else group["controls"][0])
    return results


def encoded(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True)


def save_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")


def ratio(hits, n):
    return f"{hits}/{n} ({hits/n:.1%})" if n else "—"


def screen(cases, results):
    return {c["id"]: dict(kept=results[c["id"]]["kept"],
                          dropped=[q for q in c["questions"] if q["id"] not in results[c["id"]]["kept"]],
                          controls=results[c["id"]]["controls"]) for c in cases}


async def run(args):
    from .judge import JUDGE, OpenPilot, select
    from .m3_cases import cases

    os.environ["KNIT_STAGE"] = "pilot-m3"
    dataset = cases()
    validate(dataset, args.screen_only)
    if not Path("runs/tokenizer.json").exists():
        raise StopRun("Для М3 нужен локальный словарь MiMo из калибровки")
    remaining = args.max_rub
    if not args.screen_only:
        # Keep the same overall 100 + 80 budget even if the judge needs more
        # of it. Account for all paid work and outstanding requests in both DBs.
        path = Path("runs/m3_cases/journal.sqlite")
        if not path.is_file():
            raise StopRun("Нет журнала подготовки М3")
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as prep:
            remaining = min(remaining, Decimal(180)-spent(prep)-unknown_reserve(prep))
        if remaining <= 0:
            raise StopRun("Бюджет М3 исчерпан")
    with closing(Store(DB, "pilot-m3")) as store:
        client = model_client()
        pilot = OpenPilot(store, client, tokenizer(), remaining)
        results = await evaluate(pilot, dataset, select, args.screen_only)
        saved = screen(dataset, results)
        save_json(DB.parent / "screen.json", saved)
        if not args.screen_only:
            report(OUT, store.db, dataset, results, client.model_name, JUDGE)
        print(f"М3 · читатели и судья {spent(store.db):.2f} ₽, резерв {unknown_reserve(store.db):.2f} ₽")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-rub", type=Decimal, default=Decimal(80))
    parser.add_argument("--screen-only", action="store_true")
    args = parser.parse_args()
    if not args.max_rub.is_finite() or not 0 < args.max_rub <= (80 if args.screen_only else 180):
        parser.error("Лимит М3 до 180 ₽ с подготовкой, до 80 ₽ для отдельного отсева")
    try:
        asyncio.run(run(args))
    except (StopRun, spend.BudgetReached) as exc:
        raise SystemExit(str(exc)) from None


def _example(case, group, q):
    lines = [f"## {SCENARIOS[case['id']]} · {q['id']}", "", q["question"], "",
             "**Эталон**", "", q["answer"], ""]
    for src in q["sources"]:
        lines += ["**Из диалога**", "", "> " + case["sources"][src["ref"]].replace("\n", "\n> "), "",
                  "**Дословное основание**", "", "> " + src["quote"].replace("\n", "\n> "), ""]
    if not q["sources"]:
        lines += ["Проверяется отсутствие ответа в диалоге.", ""]
    for method, row in group["rows"].items():
        grade = row["grades"][q["id"]]
        verdict = grade["verdict"]
        votes = " и ".join(v["verdict"] for v in grade["votes"])
        lines += [f"### {method} · {verdict}", "", row["answers"][q["id"]], "",
                  f"Две оценки — {votes}. Вид ошибки — {grade['error']}.", ""]
        if grade.get("missing"):
            lines += [grade["missing"], ""]
    return lines


def _write_rows(out, examples, digest, protocol):
    review = []
    with (out/"questions.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for case, method, q, row, ms in examples:
            grade = row["grades"][q["id"]]
            answer = row["answers"][q["id"]]
            review.append([q["question"], q["answer"], answer, grade["verdict"], "", ""])
            writer.writerow(dict(protocol=protocol, dataset_sha256=digest, split="dev", case=case,
                                 step=q["id"], method=method, adapter_version="2", repeat=row["repeat"],
                                 expected=encoded({k:q[k] for k in ("answer", "key_points", "wrong_if")}),
                                 actual=encoded(dict(answer=answer, **grade)), passed=int(grade["verdict"] == "correct"),
                                 ms=ms, cost_usd="", trace_id=row["trace"]))
    random.Random(19021).shuffle(review)
    with (out/"review.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["Вопрос", "Эталон", "Ответ", "Судья", "Оценка 1", "Оценка 2"])
        writer.writerows(review[:30])


def report(out, db, cases, results, reader, judge, *, protocol="report-m3", title="М3"):
    out.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(encoded(cases).encode()).hexdigest()
    save_json(out/"questions.json", {c["id"]:c["questions"] for c in cases})
    save_json(out/"screen.json", screen(cases, results))
    save_json(out/"answers.json", {key:g["rows"] for key,g in results.items()})
    lines = [f"# {title} · Что сохраняют три способа чтения", "",
             "Три синтетических диалога, по одному на тип сценария. Вопросы заложены до проверки. "
             "По одному измерению на метод после отсева. В основной показатель входят только полные ответы.", "",
             f"Читатель — {reader}. Судья — {judge}. Для каждого ответа взята худшая из двух оценок. "
             "Оценки людей пока отсутствуют, поэтому выводы предварительные.", "",
             "## Отсев", "", "Из вопросов с ответом исключены те, где хотя бы один из двух слепых ответов "
             "получил хотя бы одну полную оценку. Вопросы об отсутствии ответа сохранены.", "",
             "| Сценарий | Исключено | Осталось | Без контекста, попытка 1 | Попытка 2 |",
             "|---|---:|---:|---:|---:|"]
    table = ["| Сценарий | Метод | Верно | Частично | Ключевые вопросы | Контекст, токены | Вход, токены | Секунды | ₽ |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    scores, examples, review_cases, votes = {}, [], [], []
    total = retained = 0
    for case in cases:
        key = case["id"]
        group, name = results[key], SCENARIOS[key]
        for field in ("chat", "notes", "report"):
            (out/f"{key}-{field}.md").write_text(case[field].strip()+"\n", encoding="utf-8")
        selected = [q for q in case["questions"] if q["id"] in group["kept"]]
        total += len(case["questions"])
        retained += len(selected)
        controls = []
        for trial in group["controls"]:
            grades = list(trial["grades"].values())
            votes += grades
            controls.append(ratio(sum(g["verdict"] == "correct" for g in grades), len(grades)))
        n = len(case["questions"])
        lines.append(f"| {name} | {ratio(n-len(selected), n)} | {len(selected)} | {controls[0]} | {controls[1]} |")
        for method, row in group["rows"].items():
            traces = row.get("trace_by_id", {})
            calls = {trace:measure(db,trace) for trace in dict.fromkeys(traces.values() or [row["trace"]])}
            ms, cost, inp = [sum(call[i] or 0 for call in calls.values()) for i in range(3)]
            labels, focus = Counter(), []
            for q in selected:
                g = row["grades"][q["id"]]
                if method != "no-context":
                    votes.append(g)
                labels[g["verdict"]] += 1
                if q.get("focus"):
                    focus.append(g["verdict"] == "correct")
                trace = traces.get(q["id"], row["trace"])
                examples.append((key, method, q, dict(row, trace=trace), calls[trace][0]))
            scores[key, method] = (sum(focus), len(focus))
            table.append(f"| {name} | {method} | {ratio(labels['correct'],len(selected))} | "
                         f"{ratio(labels['partial'],len(selected))} | {ratio(*scores[key,method])} | "
                         f"{row['context_tokens']} | {inp or '—'} | {ms/1000:.1f} | {cost:.2f} |")
        for q in selected:
            errors = [m for m,r in group["rows"].items() if r["grades"][q["id"]]["verdict"] != "correct"]
            review_cases.append((sum(m != "no-context" for m in errors), case, group, q))
    _write_rows(out, examples, digest, protocol)
    lines += ["", f"Сохранено {ratio(retained,total)}. Оба слепых результата выше даны по всем вопросам.", "",
              "## Сравнение на отобранных вопросах", "", *table, "",
              "Строка no-context повторно использует первый слепой ответ и смещена самим отбором. "
              "Цена, время и вход суммированы по запросам читателя, размер контекста дан на один запрос. "
              "Для слепого читателя взяты запросы до отсева. "
              "Другие методы получают соответственно весь диалог, заметки без правок и готовый отчёт.", "",
              "## Проверки по сценариям", "",
              f"- Большинство вопросов прошло фильтр — {'да' if 2*retained>total else 'нет'}."]
    for key, label in (("accumulation","Ранние сведения удержаны"),
                       ("reversal","После переворота отчёт точнее заметок"),
                       ("dispute","В споре сохранены обе позиции")):
        hits, count = scores.get((key,"report-only"), (0,0))
        notes, _ = scores.get((key,"append-notes"), (0,0))
        passed = hits > notes if key == "reversal" else hits == count
        status = ("да" if passed else "нет") if count else "нет отобранных вопросов"
        lines.append(f"- {label} — {status}. Отчёт {hits}/{count}, заметки {notes}/{count}.")
    lines += ["", "Критерии применены только к ключевым вопросам сценария. "
              "Для накопления и спора нужен полный результат, для переворота — преимущество над заметками.", "",
              "## Судья и ошибки", "",
              f"Оценки совпали в {ratio(sum(g['agree'] for g in votes),len(votes))} случаев, включая отсев. "
              "Доли ошибок ниже посчитаны от числа ответов метода на отобранных вопросах.", ""]
    for method in METHODS:
        counts = Counter(row["grades"][q["id"]]["error"] for _,m,q,row,_ in examples if m == method)
        if counts:
            text = ", ".join(f"{e} {ratio(n,sum(counts.values()))}" for e,n in sorted(counts.items()) if e != "none")
            lines.append(f"- {method} — {text or 'без ошибок'}.")
    cases_md = ["# Ответы для разбора", ""]
    review_cases.sort(key=lambda item:-item[0])
    for errors, case, group, q in review_cases:
        if errors:
            cases_md += _example(case, group, q)
    if len(cases_md) == 2:
        cases_md += ["Среди ответов по чату, заметкам и отчёту ошибок не обнаружено.", ""]
    if review_cases:
        example = ["# Один вопрос и четыре ответа", ""] + _example(*review_cases[0][1:])
    else:
        example = ["# Ни один вопрос не прошёл отсев", ""]
    (out/"example.md").write_text("\n".join(example), encoding="utf-8")
    (out/"cases.md").write_text("\n".join(cases_md), encoding="utf-8")
    lines += ["", f"Чтение, отсев и судейство — {spent(db):.2f} ₽. Резерв — {unknown_reserve(db):.2f} ₽. "
              "Создание отчётов и заметок сюда не входит. В CSV время общее для строк с одинаковым идентификатором вызова.",
              "", "[Пример](example.md) · [Ошибки](cases.md) · [Вопросы](questions.json) · [Отсев](screen.json) · "
              "[Ответы](answers.json) · [CSV](questions.csv) · [Ручная проверка](review.csv)", ""]
    for key, name in SCENARIOS.items():
        lines.append(f"- {name} · [диалог]({key}-chat.md) · [заметки]({key}-notes.md) · [отчёт]({key}-report.md)")
    lines += ["", f"SHA-256 набора `{digest}`.", ""]
    (out/"summary.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
