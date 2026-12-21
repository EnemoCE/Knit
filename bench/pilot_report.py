# SPDX-License-Identifier: AGPL-3.0-only
"""M1 artifacts. All reader letters in public files are in the canonical option order."""
import csv
import hashlib
import json
import re
from datetime import datetime, timezone
from statistics import mean

from .export import reader_text
from .limits import spent, unknown_reserve

# Keep the schema of knit_eval.report in PR 10 until its package lands in develop.
FIELDS = ("protocol", "dataset_sha256", "split", "case", "step", "method", "adapter_version",
          "repeat", "expected", "actual", "passed", "ms", "cost_usd", "trace_id")


def correct(row, q):
    return row["answers"][q["id"]] == q["answer"]


def measure(db, trace):
    return db.execute("""
        SELECT sum(elapsed_ms),sum(cost_rub),sum(input_tokens),sum(cached_tokens)
        FROM model_calls WHERE trace_id=?
    """, (trace,)).fetchone()


def curve(points):
    width, height = 750, 325
    right = max(100000, max(p[0] for p in points))
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 750 325">',
           '<title>М1. Доля правильных ответов и разброс повторов</title>',
           '<rect width="750" height="325" fill="#fafbff" rx="14"/>',
           '<g fill="#283654" font-family="sans-serif" font-size="13">',
           '<text x="24" y="28" font-size="16" font-weight="600">Верные ответы, %</text>']
    for tick in range(0, 101, 25):
        y = 257-2*tick
        out += [f'<path d="M60 {y}h655" stroke="#d7ddea"/>',
                f'<text x="49" y="{y+4}" text-anchor="end">{tick}</text>']
    for i in range(5):
        x = 60+655*i/4
        out.append(f'<text x="{x}" y="281" text-anchor="middle">{right*i/4000:.0f}</text>')
    out.append('<text x="387" y="308" text-anchor="middle">Контекст, тыс. токенов</text>')
    coords = [(60+655*n/right, 257-200*mean(v), 257-200*min(v), 257-200*max(v)) for n, v in points]
    out.append('<polyline fill="none" stroke="#5148d7" stroke-width="2.5" points="' +
               " ".join(f"{x:.2f},{y:.2f}" for x,y,_,_ in coords)+'"/>')
    for x, y, low, high in coords:
        out.append(f'<path d="M{x} {low}V{high}m-5 0h10M{x-5} {low}h10" stroke="#00957e" stroke-width="2"/>')
        out.append(f'<circle cx="{x}" cy="{y}" r="5" fill="#5148d7" stroke="white"/>')
    return "\n".join(out+["</g></svg>"])


def paper_links(dialog):
    """Reuse the numbered links from the original calibration's human transcript."""
    return dict(re.findall(r"^\*\*Открыта статья\*\* · \[\[(\d+)\]\]\((https://europepmc\.org/[^\s)]+)\)",
                           dialog, re.M))


def example(out, selected, controls, results, first, papers):
    # Prefer a case that actually changes as more context is supplied.
    def score(q):
        return bool(q["sources"]), len({r["answers"][q["id"]] for r in results})
    q = max(selected, key=score)
    reason = ("При всех размерах контекста читатель выбрал один и тот же вариант."
              if score(q)[1] == 1 else "Для примера выбран вопрос, на который читатель отвечал по-разному.")
    lines = ["# Один вопрос на разной длине диалога", "", reason, "",
             "## Из первой беседы", ""]
    for src in q["sources"]:
        text = first[src["ref"]]
        start = text.index(src["quote"])
        left, right = max(0,start-220), start+len(src["quote"])+220
        boundary = text.rfind("\n\n", left, start)
        if boundary >= 0:
            left = boundary + 2
        excerpt = ("…" if left and boundary < 0 else "")+text[left:right]+("…" if right<len(text) else "")
        lines.extend([f'**{src["ref"]}**', "", "> " + excerpt.replace("\n","\n> "), "",
                      "Дословная опора", "", "> " + src["quote"].replace("\n","\n> "), ""])
    if not q["sources"]:
        lines += ["В первой беседе нет подтверждающего фрагмента.", ""]
    lines += [f'## Вопрос {q["id"]}', "", q["question"], ""]
    lines.extend(f"- {k}. {v}" for k,v in q["options"].items())
    lines += ["", f'Ключ **{q["answer"]}**. Буквы восстановлены после перемешивания.', "",
              "| Контекст | Токенов | Повтор | Выбор | Зачёт |","|---|---:|---|---|---|"]
    for row in [*controls,*results]:
        answer = row["answers"][q["id"]]
        repeat = row["repeat"] or "отсев"
        passed = "да" if correct(row,q) else "нет"
        lines.append(f'| {row["method"]} | {row["context_tokens"]:,} | {repeat} | {answer} | {passed} |')
    lines += ["", "Оба ответа при отсеве исключены из итоговой точности. [Весь диалог](dialog.md)"]
    text = reader_text("\n".join(lines)+"\n", papers).replace("\n> \n", "\n>\n")
    (out/"example.md").write_text(text, encoding="utf-8")


def report(out, db, folder, dataset, selected, controls, results, first):
    dialog = (folder/"dialog.md").read_bytes()
    papers = paper_links(dialog.decode("utf-8"))
    example(out, selected, controls, results, first, papers)
    out.joinpath("dialog.md").write_bytes(dialog)
    encoded = json.dumps(dataset["questions"], sort_keys=True, ensure_ascii=False).encode()
    digest = hashlib.sha256(dialog+b"\n"+encoded).hexdigest()
    keys = [q["id"] for q in selected]
    screen = dict(kept=keys, answers=[c["answers"] for c in controls],
                  traces=[c["trace"] for c in controls])
    (out/"screen.json").write_text(json.dumps(screen, indent=2)+"\n")
    cases = ["# Ошибки читателя", "", "Буквы приведены к порядку в questions.json.", ""]
    grouped = {}
    with (out/"questions.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        for row in results:
            method, n, trace = row["method"], row["repeat"], row["trace"]
            ms, cost, inp, cached = measure(db, trace)
            accuracy = sum(correct(row, q) for q in selected)/len(selected)
            grouped.setdefault((row["context_tokens"], method), []).append((accuracy, ms, cost, inp, cached))
            for q in selected:
                answer = row["answers"][q["id"]]
                writer.writerow(dict(protocol="report-m1", dataset_sha256=digest, split="dev", case="reward-long",
                                     step=q["id"], method=method, adapter_version="1", repeat=n,
                                     expected=json.dumps({"choice": q["answer"]}), actual=json.dumps({"choice": answer}),
                                     passed=int(correct(row, q)), ms=ms, cost_usd="", trace_id=trace))
                if correct(row, q):
                    continue
                cases.extend([f"## {method} · повтор {n} · {q['id']}", "", q["question"], ""])
                cases.extend(f"- {k}. {v}" for k,v in q["options"].items())
                cases += ["", f"Ключ **{q['answer']}**. Выбор **{answer}**.",
                          f"Контекст — {row['context_tokens']:,} токенов. Трасса \x60{trace}\x60.", ""]
                if not q["sources"]:
                    cases.extend(["Вопрос проверяет отсутствие ответа в первой сессии.", ""])
                for src in q["sources"]:
                    cases.extend([f"В первой сессии в начале входа, {src['ref']}", "",
                                  "> " + src["quote"].replace("\n", "\n> "), ""])
    if len(cases) == 4:
        cases += ["В выполненных повторах читатель ответил верно на все отобранные вопросы.", ""]
    (out/"cases.md").write_text(reader_text("\n".join(cases), papers), encoding="utf-8")
    points, lines = [], []
    for (tokens, method), vals in sorted(grouped.items()):
        rates, times, costs, inputs, cached = zip(*vals)
        points.append((tokens, rates))
        coverage = f"{sum(cached)/sum(inputs):.1%}" if None not in cached and sum(inputs) else "нет данных"
        reps = " · ".join(f"{r:.1%}" for r in rates)
        lines.append(f"| {method} | {tokens:,} | {reps} | {mean(rates):.1%} | "
                     f"{max(rates)-min(rates):.1%} | {mean(times)/1000:.1f} | {sum(costs):.2f} | {coverage} |")
    (out/"curve.svg").write_text(curve(points), encoding="utf-8")
    changes = []
    for (n1,v1), (n2,v2) in zip(points, points[1:]):
        if mean(v1)-mean(v2) > max(max(v1)-min(v1), max(v2)-min(v2))+1e-10:
            changes.append(f"{n1:,} → {n2:,}")
    finding = ("Снижение больше разброса повторов на переходах " + ", ".join(changes) + "."
               if changes else "Падения средней точности больше разброса повторов на соседних точках не обнаружено.")
    meta = db.execute("SELECT DISTINCT model,prompt_sha FROM model_calls ORDER BY 1,2").fetchall()
    summary = ["# М1 · Длинный контекст", "", finding, "",
               "Проверка на одном диалоге. Это наблюдение для выбора следующей длины, без вывода о значимости.",
               "", "![Кривая точности](curve.svg)", "",
               f"После сверки цитат осталось {len(dataset['questions'])} из 20 вопросов. "
               f"Слепой читатель ошибся, а читатель первой сессии ответил верно на {len(keys)} из них. "
               "Дальше использованы только эти вопросы. Два запуска отсева в точность не входят.", "",
               "| Метод | Токены контекста | По повторам | Среднее | Размах | Секунд на запрос | Всего ₽ | Кэш |",
               "|---|---:|---|---:|---:|---:|---:|---:|", *lines, "",
               "На графике точки обозначают средние, отрезки — минимум и максимум. "
               "Проверяем, превышает ли падение среднего больший из двух соседних размахов. "
               "Один вызов на все вопросы повтора. В CSV время общее для строк с одинаковой трассой. "
               "Цена в долларах неизвестна. Доли кэша рассчитаны по всем входным токенам.", "",
               "session содержит первую сессию, full-chat — все реплики. В articles после реплик идут "
               "открытые материалы, включая повторные открытия. Далее добавлены статьи из той же выдачи. "
               "Следующие размеры вдвое и вчетверо больше базы, до 800 000 токенов без повторяющихся точек. Последняя добавочная статья может быть обрезана.", "",
               f"Всего с экзаменатором и отсевом — {spent(db):.2f} ₽. Резерв — {unknown_reserve(db):.2f} ₽.", "",
               "[Пример](example.md) · [Диалог](dialog.md) · [Вопросы](questions.json) · [Отсев](screen.json) · "
               "[По ответам](questions.csv) · [Ошибки](cases.md)", "",
               f"Дата UTC — {datetime.now(timezone.utc).date()}. SHA-256 набора \x60{digest}\x60.", "",
               "Модель и SHA-256 инструкций", "", *[f"- {m} · \x60{h}\x60" for m,h in meta]]
    (out/"summary.md").write_text("\n".join(summary)+"\n", encoding="utf-8")
