# SPDX-License-Identifier: AGPL-3.0-only
"""M1b. Open questions about the first session, screened twice without context."""
import argparse
import asyncio
import csv
import hashlib
import json
import os
import random
import re
import sqlite3
from collections import Counter
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from knit.report import spend
from knit.report.chat import model_client
from knit.report.store import Store
from .calibrate import tokenizer
from .contexts import article_text, load_dialog, transcript
from .judge import JUDGE, OpenPilot, select
from .open_questions import validate
from .pilot_report import FIELDS, measure
from .limits import StopRun, spent, unknown_reserve
from .readers import METHODS, Pilot, prompt

DIALOG = Path("runs/calibration/reward-long")
CACHE = Path("runs/pilot/m1/articles")
OUT = Path("results/report/pilot/m1b")
RUN = Path("runs/m1b")


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    tmp.replace(path)


async def examine(pilot, first, excluded=None):
    system = prompt("examiner").replace("{count}", "20").replace("{focus}", prompt("focus-m1"))
    if excluded is not None:
        system += ("\n\nНа эти вопросы ответили без текста, таких не делай.\n"
                   + json.dumps([q["question"] for q in excluded], ensure_ascii=False))
    messages = [dict(role="system", content=system), dict(role="user", content=transcript(first))]

    def twenty(data):
        if not isinstance(data["questions"], list) or len(data["questions"]) != 20:
            raise ValueError("count")
        return data["questions"]

    return await pilot.call("examiner", "exam/2" if excluded is not None else "exam/1", messages, system, twenty)


def validated(candidates, first):
    items, rejected, seen = [], [], set()
    for i, raw in enumerate(candidates, 1):
        qid = f"q{i}"
        try:
            q = validate(dict(raw, id=qid), first)
            phrase = " ".join(q["question"].casefold().split())
            if phrase in seen:
                raise ValueError("duplicate")
            seen.add(phrase)
            items.append(q)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            rejected.append(dict(id=qid, reason=str(exc)))
    return items, rejected


async def screen(pilot, first, candidates, trace, out):
    history = []
    for attempt in (1, 2):
        items, rejected = validated(candidates, first)
        controls = [await pilot.read(f"blind-{attempt}", "", items, i)
                    for i in (1, 2)] if items else []
        kept = select(items, controls) if items else []
        dropped = [q for q in items if q not in kept]
        history.append(dict(questions=items, rejected=rejected, trace_id=trace, controls=controls,
                            kept=[q["id"] for q in kept], dropped=dropped))
        save(out/"screen.json", history)
        print(f"Заход {attempt} · проверены {len(items)}/20, после отсева {len(kept)}")
        if len(kept) >= 10 or attempt == 2:
            break
        candidates, trace = await examine(pilot, first, dropped)
    if not kept:
        raise StopRun("После двух заходов вопросов не осталось")
    save(out/"questions.json", dict(questions=kept, trace_id=trace))
    return kept, history


def cached_contexts(dialog, cache):
    """Use exactly M1's cut points and cached texts, never fetch a missing article."""
    first, messages, papers, hits = load_dialog(dialog)
    full = transcript(messages)
    base = full+"".join(f"\n\n[{p['ref']}] {article_text(p['text'])}" for p in papers)
    raw = base
    for hit in hits:
        if not re.fullmatch(r"PMC[0-9]+", hit["pmcid"]):
            continue
        path = cache / (hit["pmcid"]+".txt")
        if path.is_file():
            raw += f"\n\n[{hit['id']}] {hit['title']} {hit['url']}\n" + article_text(path.read_text(encoding="utf-8"))
    contexts = {"session": transcript(first), "full-chat": full, "articles": base}
    journal = cache.parent/"journal.sqlite"
    if not journal.is_file():
        raise StopRun("Нужен журнал М1 рядом с каталогом статей")
    with closing(sqlite3.connect(journal.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        for method in METHODS:
            row = db.execute("SELECT request FROM model_calls WHERE user_ref=? AND outcome='ok' LIMIT 1",
                             (method+"/1",)).fetchone()
            if not row:
                raise StopRun(f"В журнале М1 нет точки {method}")
            previous = json.loads(row[0])[0]["content"]
            text = contexts.get(method, raw[:len(previous)])
            if previous != text or method not in contexts and len(text) <= len(next(reversed(contexts.values()))):
                raise StopRun(f"Контекст {method} не совпадает с М1. Проверьте кэш и диалог.")
            contexts[method] = text
    return contexts


NAMES = {"session": "Первая сессия", "full-chat": "Весь чат", "articles": "Чат и открытые статьи",
         "articles-2x": "С дополнительными статьями ×2", "articles-4x": "С дополнительными статьями до 800 тыс.",
         "report-only": "Только отчёт"}
ERRORS = {"stale": "Прежнее значение", "one_side": "Одна сторона спора",
          "abstained": "Отказ при наличии ответа", "invented": "Выдумка",
          "incomplete": "Неполный ответ", "other": "Другое"}
VERDICTS = {"correct": "верно", "partial": "частично", "incorrect": "неверно"}


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def encoded(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False)


def measured(row, context, db):
    ms, rub, tokens, cached = measure(db, row["trace"])
    return dict(row, context_sha256=digest(context), ms=ms, cost_rub=rub,
                input_tokens=tokens, cached_tokens=cached,
                judge_rub=sum(measure(db, trace)[1] for trace in row["judge_traces"]))


def csv_files(out, name, sha, questions, rows):
    review = []
    with (out/"questions.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            for q in questions:
                qid = q["id"]
                grade, answer = row["grades"][qid], row["answers"][qid]
                review.append([q["question"], q["answer"], answer, grade["verdict"], "", ""])
                writer.writerow(dict(protocol="report-"+name, dataset_sha256=sha, split="dev", case="reward-long",
                                     step=qid, method=row["method"], adapter_version="2", repeat=row["repeat"],
                                     expected=encoded({k:q[k] for k in ("answer", "key_points", "wrong_if")}),
                                     actual=encoded(dict(answer=answer, **grade)), passed=int(grade["verdict"]=="correct"),
                                     ms=row["ms"], cost_usd="", trace_id=row["trace"]))
    random.Random(19021).shuffle(review)
    with (out/"review.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["Вопрос", "Эталон", "Ответ", "Судья", "Оценка 1", "Оценка 2"])
        writer.writerows(review[:30])


def ratio(count, total):
    return f"{count}/{total} ({count/total:.1%})" if total else "—"


def examples(out, questions, rows):
    from knit.report.markup import reader_text
    lines = ["# Ответы по вопросам", ""]
    for q in questions:
        qid = q["id"]
        lines += [f"## {qid} · {q['question']}", "", f"**Эталон** — {q['answer']}", ""]
        for item in q["sources"]:
            lines += ["> "+item["quote"].replace("\n", "\n> "), ""]
        for row in rows:
            grade = row["grades"][qid]
            verdict = VERDICTS[grade["verdict"]]
            if not grade["agree"]:
                verdict += ", судья разошёлся в оценках"
            lines += [f"**{NAMES[row['method']]} · {verdict}**", "", row["answers"][qid], ""]
            if grade["missing"]:
                lines += ["Замечание судьи — "+grade["missing"], ""]
    (out/"cases.md").write_text(reader_text("\n".join(lines)), encoding="utf-8")
    if questions:
        # Pick an informative paired disagreement first, otherwise use the first item.
        sample = next((q for q in questions
                       if len({r["grades"][q["id"]]["verdict"] for r in rows}) > 1),
                      next((q for q in questions if q["sources"]),questions[0]))
        i = lines.index(f"## {sample['id']} · {sample['question']}")
        j = next((k for k in range(i+1,len(lines)) if lines[k].startswith("## ")),len(lines))
        (out/"example.md").write_text(reader_text("# Один пример\n\n"+"\n".join(lines[i:j])),encoding="utf-8")


def export(out, name, db, history, questions, rows, reader, note=""):
    out.mkdir(parents=True, exist_ok=True)
    full = next((r["context_sha256"] for r in rows if r["method"] == "full-chat"), "")
    sha = digest(encoded([full, questions]))
    save(out/"answers.json", dict(reader=reader, judge=JUDGE, dataset_sha256=sha, results=rows,
                                  prompts={k:digest(prompt(k)) for k in ("reader", "judge")}))
    csv_files(out, name, sha, questions, rows)
    examples(out, questions, rows)
    prefix = "../m1b/" if name == "m2" else ""
    lines = ["# М2 · Что сохранил отчёт" if name == "m2" else "# М1b · Открытые вопросы на длинном диалоге", "",
             "К одним и тем же вопросам меняли только текст перед читателем. На каждой длине один запрос "
             "со всеми вопросами. Судья дважды сверял ответы с эталоном в разном порядке, без диалога "
             "и отчёта. В зачёт идёт худшая оценка. Частичный ответ не засчитывается как верный.", "",
             f"Читатель и экзаменатор — {reader}. Судья — {JUDGE}.", ""]
    for n, attempt in enumerate(history, 1):
        drops = len(attempt["dropped"])
        items = len(attempt["questions"])
        lines += [f"Заход {n}. Проверку формата и цитат прошли {items} из 20. Без текста удалось ответить "
                  f"на {ratio(drops, items)}. Осталось {len(attempt['kept'])} вопросов.", ""]
        if drops*2 > items:
            lines += ["Больше половины вопросов решаются без текста. Калибровочный разговор может пересказывать "
                      "общеизвестное. Для следующей проверки нужны карточки с выдуманными работами и числами.", ""]
    absent = sum(q["kind"] == "absent" for q in questions)
    lines += [f"Отсев исключает вопрос при хотя бы одной положительной оценке двух слепых ответов. "
              f"Вопросы без ответа сохраняются всегда. В итоговой выборке их {absent} из {len(questions)}.", "",
              "| Контекст | Токенов | Верно | Частично | Согласие судьи | Секунд | Читатель, ₽ | Судья, ₽ | Кэш |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    grades = []
    for row in rows:
        values = list(row["grades"].values())
        grades.extend(values)
        counts = Counter(g["verdict"] for g in values)
        agreed = sum(g["agree"] for g in values)
        n = len(values)
        cache = f'{row["cached_tokens"]/row["input_tokens"]:.1%}' if row["cached_tokens"] is not None and row["input_tokens"] else "—"
        lines += [f"| {NAMES[row['method']]} | {row['context_tokens']:,} | {ratio(counts['correct'], n)} "
                  f"| {ratio(counts['partial'], n)} | {ratio(agreed, n)} | {row['ms']/1000:.1f} "
                  f"| {row['cost_rub']:.2f} | {row['judge_rub']:.2f} | {cache} |"]
    errors = Counter(g["error"] for g in grades if g["error"] != "none")
    lines += ["", f"Судья дал разные оценки для {ratio(sum(not g['agree'] for g in grades), len(grades))} ответов. "
              "Доли ошибок от всех ответов в таблице.", ""]
    lines += [f"- {label} — {ratio(errors[key], len(grades))}" for key, label in ERRORS.items()]
    if name == "m2":
        chat, report = rows
        paired = Counter((chat["grades"][q["id"]]["verdict"] == "correct",
                          report["grades"][q["id"]]["verdict"] == "correct") for q in questions)
        lines += ["", f"Верно по обоим текстам — {paired[True,True]}, только по чату — {paired[True,False]}, "
                  f"только по отчёту — {paired[False,True]}. Ни один не дал полного ответа на {paired[False,False]}.",
                  "", f"Контекст читателя с отчётом занимает {report['context_tokens']/chat['context_tokens']:.1%} от длины чата. "
                  "Строка для чата взята из М1b вместе с оценками и стоимостью. Повторных списаний за неё нет.",
                  "", note]
    else:
        lines += ["", "К чату последовательно добавлены открытые тексты и статьи из той же выдачи. "
                  "Все пять текстов сверены с первой пробой М1. Последняя добавочная статья может обрываться."]
    lines += ["", "Все результаты относятся к одному диалогу и одному ответу на каждую пару вопроса и контекста. "
              "Двух оценок судьи недостаточно для оценки разброса самого читателя. "
              "Время и доля кэша относятся к вызовам читателя, время в CSV общее для одной трассы.",
              "", f"Расход этой пробы — {spent(db):.2f} ₽. Резерв — {unknown_reserve(db):.2f} ₽.", "",
              f"[Диалог](../m1/dialog.md) · [Вопросы]({prefix}questions.json) · [Отсев]({prefix}screen.json) · "
              "[Пример](example.md) · [Ответы](cases.md) · [CSV](questions.csv) · [Ручная проверка](review.csv) · [Трассы](answers.json)", ""]
    (out/"summary.md").write_text("\n".join(lines), encoding="utf-8")


async def evaluate(args, store, client, tok, first, candidates, trace):
    pilot = OpenPilot(store, client, tok, args.max_rub)
    kept, history = await screen(pilot, first, candidates, trace, OUT)
    if args.screen_only:
        return
    results = []
    for method, context in cached_contexts(args.dialog, args.articles).items():
        row = await pilot.read(method, context, kept, 1)
        results.append(measured(row, context, store.db))
        export(OUT, "m1b", store.db, history, kept, results, client.model_name)
    print(f"М1b завершён. Списано {spent(store.db):.2f} ₽, резерв {unknown_reserve(store.db):.2f} ₽.")


async def run(args):
    os.environ["KNIT_STAGE"] = "pilot-m1b"
    first, *_ = load_dialog(args.dialog)
    client = model_client()
    tok = tokenizer()
    with closing(Store(RUN/"journal.sqlite", "pilot-m1b")) as store:
        pilot = Pilot(store, client, tok, args.max_rub)
        candidates, trace = await examine(pilot, first)
        save(RUN/"candidates.json", dict(questions=candidates, trace_id=trace))
        print(f"Экзаменатор подготовил {len(candidates)} вопросов. Списано {spent(store.db)} ₽.")
        if args.exam_only:
            return
        await evaluate(args, store, client, tok, first, candidates, trace)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dialog", type=Path, default=DIALOG)
    parser.add_argument("--articles", type=Path, default=CACHE)
    parser.add_argument("--screen-only", action="store_true")
    parser.add_argument("--max-rub", type=Decimal, required=True)
    parser.add_argument("--exam-only", action="store_true")
    args = parser.parse_args()
    if not args.max_rub.is_finite() or not 0 < args.max_rub <= 300:
        parser.error("Нужен положительный предел не выше 300 ₽")
    try:
        asyncio.run(run(args))
    except (StopRun, spend.BudgetReached) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
