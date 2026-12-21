# SPDX-License-Identifier: AGPL-3.0-only
"""Rebuild report tables offline. Run python -m bench.publish --write to update README.md."""
import argparse
import csv
from collections import defaultdict
import json
from pathlib import Path
import re
from statistics import mean

from knit.report import spend

START = "<!-- knit:results:start -->"
END = "<!-- knit:results:end -->"
METHODS = {"session": "Первая сессия", "full-chat": "Весь чат", "articles": "Чат со статьями",
           "articles-2x": "Удвоенный контекст", "articles-4x": "До 800 тыс. токенов",
           "report-only": "Только отчёт", "append-notes": "Заметки", "no-context": "Без текста"}
CASES = {"reward-long": "", "accumulation": "Накопление", "reversal": "Пересмотр", "dispute": "Спор"}
PILOTS = {"m1b": "М1b · Длина контекста", "m2": "М2 · Отчёт и весь чат",
          "m3": "М3 · Три сценария", "m1": "М1 · Прежний формат с выбором ответа"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def fraction(n, total):
    return f"{n}/{total} ({100*n/total:.1f} %)".replace(".", ",") if total else "—"


def decimal(n):
    return f"{n:.2f}".replace(".", ",")


def core(path):
    if not path.is_file():
        return ["Сводки ядра пока нет.", ""]
    data = read(path)
    lines = ["| Система | Всего верно | Открытые | Отложенные | Цитаты | P95, мс |",
             "|---|---:|---:|---:|---:|---:|"]
    for key, name in (("baseline", "Простой поиск"), ("knit", "Knit")):
        row = data["methods"][key]
        lines.append(f"| {name} | {fraction(row['correct'],row['n'])} | {fraction(*row['splits']['dev'])} "
                     f"| {fraction(*row['splits']['check'])} | {fraction(*row['cited'])} "
                     f"| {decimal(row['p95_ms'])} |")
    lines += ["", f"Историй — {data['metadata']['cases']}, повторов — {data['metadata']['repeat']}. "
              "Качество ядра проверяется без модели. [Сводка](../kt4/summary.json) · [Примеры](../kt4/report.md)", ""]
    return lines


def grouped(folder):
    with (folder/"questions.csv").open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    by_key, seen = defaultdict(list), set()
    if not rows or len({r["dataset_sha256"] for r in rows}) != 1:
        raise ValueError(f"{folder.name} — пустая выборка или разные наборы")
    for row in rows:
        key = row["case"], row["method"]
        identity = key, row["step"], row["repeat"]
        if identity in seen or row["protocol"] != "report-"+folder.name:
            raise ValueError(f"{folder.name} — повтор блока или несовместимый протокол")
        seen.add(identity)
        actual = json.loads(row["actual"])
        correct = (actual["choice"] == json.loads(row["expected"])["choice"] if folder.name == "m1"
                   else actual["verdict"] == "correct")
        if int(row["passed"]) != correct:
            raise ValueError(f"{folder.name} — противоречие между оценкой и зачётом")
        by_key[key].append((row,actual))
    return by_key


def context_metrics(folder):
    """Match token counts to the measured trial, not to an approximate input length."""
    if folder.name == "m1":
        summary = folder/"summary.md"
        if not summary.is_file():
            return {}
        result = {}
        for line in summary.read_text(encoding="utf-8").splitlines():
            fields = [cell.strip() for cell in line.split("|")]
            if len(fields) == 10 and fields[1] in METHODS:
                result["reward-long",fields[1]] = (int(fields[2].replace(",","")),float(fields[7]))
        return result
    if not (folder/"answers.json").exists():
        return {}
    raw = read(folder/"answers.json")
    if folder.name == "m3":
        return {(case,method):(item["context_tokens"],None) for case,rows in raw.items()
                for method,item in rows.items()}
    return {("reward-long",item["method"]):(item["context_tokens"],item["cost_rub"]) for item in raw["results"]}


def pilot(folder):
    name = folder.name
    lines = [f"### {PILOTS[name]}", ""]
    if not (folder/"questions.csv").is_file():
        return lines+["Опубликованных ответов пока нет.", ""]
    groups = grouped(folder)
    metrics = context_metrics(folder)
    if name == "m1":
        lines += ["Варианты ответа подсказывали решение. Сравнивать эти оценки напрямую "
                  "с открытыми вопросами нельзя.", ""]
    else:
        if name == "m1b" and (folder/"screen.json").exists():
            last = read(folder/"screen.json")[-1]
            lines += [f"Отсев без текста исключил {fraction(len(last['dropped']),len(last['questions']))}. "
                      f"В выборке осталось {len(last['kept'])}.", ""]
        if name == "m2":
            lines += ["Ответы по чату и оценки судьи взяты из М1b. Это одна проверка на одном диалоге.", ""]
            if (folder/"summary.md").exists():
                summary = (folder/"summary.md").read_text(encoding="utf-8")
                if size := re.search(r"Размер по видимому тексту — [\d, ]+ знаков из [\d, ]+ \([\d, %]+\)\.", summary):
                    lines += [size[0],""]
        if name == "m3":
            lines += ["Контроль без текста участвовал в отборе вопросов. Его результат смещён отбором.", ""]
    lines += ["| Сценарий | Вход | Токенов | Верно | Частично | Согласие судьи | Секунд на запрос | Чтение, ₽ |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
    for (case, method), group in groups.items():
        n = len(group)
        passed = fraction(sum(int(row["passed"]) for row,_ in group),n)
        partial = agree = "—"
        if name != "m1":
            partial = fraction(sum(g["verdict"]=="partial" for _,g in group),n)
            agree = fraction(sum(g["agree"] for _,g in group),n)
        elapsed = {row["trace_id"]: float(row["ms"]) for row,_ in group}
        tokens, cost = metrics.get((case,method),("—",None))
        price = decimal(cost) if cost is not None else "—"
        lines.append(f"| {CASES[case] or 'Калибровка'} | {METHODS[method]} | {tokens} | {passed} | {partial} | "
                     f"{agree} | {decimal(mean(elapsed.values())/1000)} | {price} |")
    lines.append("")
    methods = {method for case,method in groups}
    needed = {"m1":5, "m1b":5, "m2":2, "m3":4}[name]
    if len(methods) < needed:
        lines += ["Опубликована часть измерений.", ""]
    if name == "m1":
        lines += ["В числителе и знаменателе учтены все повторы.", ""]
    review = folder/"review.csv"
    if review.exists():
        with review.open(encoding="utf-8",newline="") as file:
            sample = list(csv.reader(file))[1:]
        done = sum(bool(a.strip() and b.strip()) for *_,a,b in sample)
        lines += [f"Две ручные оценки внесены для {done} из {len(sample)} ответов. "
                  f"[Сверка](pilot/{name}/review.csv)", ""]
    links = {"summary.md":"Сводка", "questions.csv":"Ответы", "cases.md":"Примеры", "screen.json":"Отсев"}
    lines += [" · ".join(f"[{label}](pilot/{name}/{file})" for file,label in links.items()
                        if (folder/file).is_file()), ""]
    return lines


def money(folder, journals):
    if journals:
        if not all(path.is_file() for path in journals):
            raise ValueError("Не все указанные журналы доступны")
        data = spend.summarize(journals)
        lines = ["По указанным журналам, с учётом всех записанных вызовов.", "",
                 "| Этап | Вызовов | ₽ |", "|---|---:|---:|"]
        for stage, group in sorted(data["stages"].items()):
            safe = stage if re.fullmatch(r"[a-z0-9-]{1,32}",stage) else "Прочее"
            lines.append(f"| {safe} | {group['calls']} | {decimal(group['cost_rub'])} |")
        return lines+["", f"Списано {decimal(data['total_rub'])} ₽. "
                      f"Резерв по вызовам без цены — {decimal(data['reserve_rub'])} ₽.", ""]
    source = folder/"SPEND.md"
    if not source.exists():
        return ["Снимка расходов пока нет.", ""]
    rows = source.read_text(encoding="utf-8").splitlines()
    summary = next((r for r in rows if r.startswith("Снимок на ")), "")
    return [summary, "", *[row for row in rows if row.startswith("|")], "",
            "[Расходы и резерв](SPEND.md)", ""]


def build(folder, journals=()):
    lines = ["## Результаты по файлам прогонов", "",
             "Верным считается полный ответ. В открытых вопросах судья проверяет каждый ответ дважды. "
             "В зачёт идёт худшая оценка. Время считается по запросам читателя, каждый запрос учитывается один раз.", ""]
    if (folder/"SIZE.md").is_file():
        lines += ["[Размер отчётов до и после обновления](SIZE.md)", ""]
    for name in PILOTS:
        lines.extend(pilot(folder/"pilot"/name))
    lines += ["### Ядро и простой поиск", "", *core(folder.parent/"kt4/summary.json"),
              "### Расходы", "", *money(folder,journals)]
    return "\n".join(lines).strip()


def update(original, block):
    fresh = f"{START}\n\n{block}\n\n{END}"
    if START in original or END in original:
        if original.count(START)!=1 or original.count(END)!=1 or original.index(END)<original.index(START):
            raise ValueError("Повреждены границы автоматического раздела")
        return original.partition(START)[0]+fresh+original.partition(END)[2]
    title, _, rest = original.partition("\n")
    if not title.startswith("# "):
        raise ValueError("Не найден заголовок README")
    archive = ("\n<details>\n<summary>Архив исходного разбора. Статусы и числа относятся к дате снимка.</summary>"
               f"\n\n{rest.strip()}\n\n</details>\n") if rest.strip() else ""
    return title+"\n\n"+fresh+"\n"+archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=Path("results/report"))
    parser.add_argument("--journal", type=Path, action="append", default=[],
                        help="Для расходов вместо опубликованного SPEND.md. Можно указать несколько раз.")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--write",action="store_true")
    action.add_argument("--check",action="store_true")
    args = parser.parse_args()
    path = args.folder/"README.md"
    original = path.read_text(encoding="utf-8")
    page = update(original, build(args.folder, args.journal))
    if args.check:
        if page != original:
            raise SystemExit("Таблицы требуют обновления")
    elif args.write:
        temp = path.with_suffix(".tmp")
        temp.write_text(page, encoding="utf-8")
        temp.replace(path)
    else:
        print(page,end="")


if __name__ == "__main__":
    main()
