# SPDX-License-Identifier: AGPL-3.0-only
"""M2. Reuse M1b's full-chat answers and evaluate only the saved reader report."""
import argparse
import asyncio
import json
import os
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from knit.report import spend, report_size
from knit.report.chat import model_client
from knit.report.store import Store
from knit.report.versions import Versions
from .calibrate import tokenizer
from .contexts import load_dialog, transcript
from .judge import JUDGE, OpenPilot, answers, combine, grades, select
from .limits import StopRun, spent, unknown_reserve
from .m1b import DIALOG, OUT as M1B, digest, encoded, export, measured
from .open_questions import validate
from .readers import METHODS, prompt

OUT = Path("results/report/pilot/m2")
REPORT = Path("runs/teaching/report-v2.md")
RUN = Path("runs/m2")


def readonly(path):
    return closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True))


def verified_report(dialog, path, messages, questions):
    """Compare the two saved chats and re-render the latest version in memory, without changing either DB."""
    sql = "SELECT ref,text FROM chat_messages WHERE book='reward-long' ORDER BY session,num"
    with readonly(dialog/"journal.sqlite") as db:
        raw = db.execute(sql).fetchall()
    with readonly(path.parent/"journal.sqlite") as src, closing(Store(":memory:", "reward-long")) as store:
        if src.execute(sql).fetchall() != raw or len(raw) != 40:
            raise StopRun("Отчёт собран из другого диалога")
        src.backup(store.db)
        versions = Versions(store)
        current = versions.get()
        if not current:
            raise StopRun("Нет сохранённого отчёта")
        triggers = dict.fromkeys(ref for version in versions.history() for ref in version.triggers)
        if list(triggers) != list(messages) or list(triggers) != [ref for ref, text in raw]:
            raise StopRun("Версии отчёта не покрывают обе сессии")
        length = report_size.measure(current.report,
                                     report_size.conversation(store.db, store.book, current.number))
        text = path.read_text(encoding="utf-8")
        if not text.strip() or current.report.render(store.source) != text:
            raise StopRun("Файл отчёта не совпадает с последней версией")
    if any(not messages[ref].endswith(body) for ref, body in raw):
        raise StopRun("Текст читателя не совпадает с журналом")
    n = sum(messages[ref] != body for ref, body in raw)
    sources = dict(raw)
    if any(item["quote"] not in sources[item["ref"]] for q in questions for item in q["sources"]):
        raise StopRun("У редактора не было одной из цитат экзаменатора")
    note = (f"Размер по видимому тексту — {length.report:,} знаков из {length.chat:,} ({length.share}). "
            f"Читатель получил Markdown версии {current.number}, включая её список литературы и выдержки из разговора. "
            "Чат, заметки и статьи отдельно к отчёту не добавлялись. В обоих журналах совпали 40 реплик. "
            f"В полном чате {n} ответов дополнительно содержат вступления перед вызовом поиска. "
            "Все опорные цитаты были в тексте у редактора.")
    return text, note


def check_full_chat(full, ids):
    """A partial export is usable only after both independent votes for every answer."""
    try:
        traces = full["judge_traces"]
        if (not isinstance(traces, list) or len(traces) != 2
                or not all(isinstance(t, str) and t.strip() for t in (full["trace"], *traces))
                or len({full["trace"], *traces}) != 3):
            raise ValueError
        answers(full, ids)
        for qid in ids:
            grade = full["grades"][qid]
            votes = grade["votes"]
            if not isinstance(votes, list) or len(votes) != 2:
                raise ValueError
            for vote in votes:
                grades({"grades": {qid: vote}}, {qid})
            if grade != combine(*votes):
                raise ValueError
    except (KeyError, TypeError, ValueError):
        raise StopRun("Проверьте ответы «Весь чат», две оценки каждого ответа и итоговый вердикт") from None


def baseline(folder, first, messages, *, allow_partial_m1b=False):
    def read(name):
        return json.loads((folder/name).read_text(encoding="utf-8"))

    history = read("screen.json")
    questions = [validate(q, first) for q in read("questions.json")["questions"]]
    final = history[-1]
    if not questions or questions != select(final["questions"], final["controls"]):
        raise StopRun("Список вопросов отличается от прошедшего отсев М1b")
    if allow_partial_m1b and not (folder/"answers.json").is_file():
        raise StopRun("В М1b ещё нет точки «Весь чат»")
    saved = read("answers.json")
    methods = [row["method"] for row in saved["results"]]
    if allow_partial_m1b:
        if methods != METHODS[:len(methods)] or "full-chat" not in methods:
            raise StopRun("Нужны последовательные точки М1b с начала, включая «Весь чат»")
    elif methods != METHODS:
        raise StopRun("М1b ещё не завершён")
    full = next(row for row in saved["results"] if row["method"] == "full-chat")
    sha = digest(transcript(messages))
    ids = {q["id"] for q in questions}
    if allow_partial_m1b:
        check_full_chat(full, ids)
    if (full["context_sha256"] != sha or full["repeat"] != 1
            or set(full["answers"]) != ids or set(full["grades"]) != ids
            or saved["dataset_sha256"] != digest(encoded([sha, questions]))
            or saved["reader"] != "mimo-v2.6-pro" or saved["judge"] != JUDGE
            or saved["prompts"] != {k:digest(prompt(k)) for k in ("reader", "judge")}):
        raise StopRun("Изменились вопросы, диалог, модели или промпты М1b")
    return history, questions, full


async def run(args):
    os.environ["KNIT_STAGE"] = "pilot-m2"
    first, messages, *_ = load_dialog(args.dialog)
    history, questions, full = baseline(args.m1b, first, messages,
                                        allow_partial_m1b=getattr(args, "allow_partial_m1b", False))
    text, note = verified_report(args.dialog, args.report, messages, questions)
    print(f"М2 · проверены чат, отчёт и {len(questions)} вопросов")
    if args.max_rub is None:
        return
    with closing(Store(RUN/"journal.sqlite", "pilot-m2")) as store:
        client = model_client()
        pilot = OpenPilot(store, client, tokenizer(), args.max_rub)
        row = await pilot.read("report-only", text, questions, 1)
        export(OUT, "m2", store.db, history, questions, [full, measured(row, text, store.db)],
               client.model_name, note)
        print(f"М2 завершён. Списано {spent(store.db):.2f} ₽, резерв {unknown_reserve(store.db):.2f} ₽.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dialog", type=Path, default=DIALOG)
    parser.add_argument("--report", type=Path, default=REPORT)
    parser.add_argument("--m1b", type=Path, default=M1B)
    parser.add_argument("--allow-partial-m1b", action="store_true",
                        help="Разрешить М2 после полной оценки точки «Весь чат», не дожидаясь точек со статьями")
    parser.add_argument("--max-rub", type=Decimal, help="Без лимита выполняется только проверка файлов")
    args = parser.parse_args()
    if args.max_rub is not None and (not args.max_rub.is_finite() or not 0 < args.max_rub <= 100):
        parser.error("Нужен положительный предел не выше 100 ₽")
    try:
        asyncio.run(run(args))
    except (StopRun, spend.BudgetReached) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
