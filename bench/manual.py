# SPDX-License-Identifier: AGPL-3.0-only
"""Offline M4/M5 review packets. Read published, open-question JSON only."""
import argparse
import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path
import re

PILOT = Path("results/report/pilot")
LIMITS = {"m1b":20, "m2x3":60, "m3":21, "m3x3":63}
NAMES = {"m1b":"М1b", "m2":"М2", "m2x3":"М2×3", "m3":"М3", "m3x3":"М3×3"}
PAIRS = 30
RANK = ("incorrect", "partial", "correct")


def digest(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def shown(text):
    # Hide notebook addresses but preserve D1/D2 receptor nomenclature.
    text = re.sub(r"\bs\d+\.\d+\b", "реплика", text)
    text = re.sub(r"\s*\(d\d+\)", "", text)
    return re.sub(r"\bd\d+\b", "источник", text).strip()


def write_csv(path, rows):
    def safe(text):
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text
    with path.open("w",encoding="utf-8-sig",newline="") as stream:
        writer = csv.writer(stream,lineterminator="\n")
        for row in rows:
            writer.writerow(map(safe,row))


def ratio(n,total):
    return f"{n}/{total} ({100*n/total:.1f} %)".replace(".",",") if total else "—"


def dataset(folder, name, inputs):
    def load(filename):
        path = folder / name / (filename+".json")
        raw = path.read_bytes()
        inputs[str(path.relative_to(folder))] = hashlib.sha256(raw).hexdigest()
        return json.loads(raw)

    answers = load("answers")
    if name.startswith("m3"):
        questions, controls = load("questions"), load("screen")
        if set(questions) != set(controls) or set(answers) != set(questions):
            raise ValueError(f"{name} · не совпадают сценарии")
        for case, items in questions.items():
            yield case,items,controls[case],list(answers[case].values())
    else:
        if name == "m2":
            items = json.loads((folder/"m1b/questions.json").read_bytes())["questions"]
            yield "1",items,{},answers["results"]
            return
        final = {r.get("packet",1):r for r in load("screen")}
        kept = {q["id"]:q for q in load("questions")["questions"]}
        if kept != {q["id"]:q for attempt in final.values() for q in attempt["questions"]
                    if q["id"] in attempt["kept"]}:
            raise ValueError(f"{name} · вопросы после отсева не совпали")
        if any(row.get("packet",1) not in final for row in answers["results"]):
            raise ValueError(f"{name} · неизвестный пакет")
        for packet, attempt in final.items():
            yield str(packet),attempt["questions"],attempt,[
                row for row in answers["results"] if row.get("packet",1)==packet]


def votes(row, qid):
    grade = row["grades"][qid]
    marks = [v["verdict"] for v in grade["votes"]]
    traces = row.get("judge_traces_by_id",{}).get(qid) or row["judge_traces"]
    if (len(marks)!=2 or len(traces)!=2 or len(set(traces))!=2
            or grade["verdict"] != min(marks,key=RANK.index)
            or grade["agree"] != (marks[0]==marks[1])):
        raise ValueError("Нужны два согласованных с журналом голоса судьи")
    return dict(votes=marks,judge_traces=traces,trace=row.get("trace_by_id",{}).get(qid) or row["trace"],
                method=row["method"],verdict=grade["verdict"])


def collect(folder):
    inputs, questions, pairs, counts, totals = {}, {}, {}, {}, {}
    samples = defaultdict(dict)
    for name in NAMES:
        if not (folder/name).is_dir():
            continue
        n = kept = rejected = 0
        for case,items,screen,rows in dataset(folder,name,inputs):
            lookup = {q["id"]:q for q in items}
            ids = set(screen.get("kept",lookup))
            if len(lookup)!=len(items) or not ids<=set(lookup):
                raise ValueError("Неоднозначные идентификаторы вопросов")
            n += len(items)
            kept += len(ids)
            rejected += len(screen.get("rejected",[]))
            for qid, q in lookup.items():
                if "options" in q or not q["question"].strip() or not q["answer"].strip():
                    raise ValueError("Для проверки нужны открытые вопросы")
                key = digest(" ".join(q["question"].casefold().split()))
                item = questions.setdefault(key,dict(question=q,origin=[]))
                if item["question"]["answer"] != q["answer"]:
                    raise ValueError("Для одного вопроса указаны разные эталоны")
                item["origin"].append(dict(dataset=name,case=case,id=qid,kept=qid in ids))
            methods = {}
            for blind, batch in ((True,screen.get("controls",[])), (False,rows)):
                for row in batch:
                    method = row["method"].split("/")[-1]
                    if not blind and method=="no-context":
                        if row!=screen["controls"][0]:
                            raise ValueError("Контрольный ответ изменился")
                        continue
                    if not blind:
                        if method in methods:
                            raise ValueError("Повтор метода в одном пакете")
                        methods[method] = row
                    expected = set(lookup) if blind else ids
                    if set(row["answers"])!=expected or set(row["grades"])!=expected:
                        raise ValueError(f"{name} · неполный пакет ответов")
                    for qid in expected:
                        data = votes(row,qid)
                        marks = data["votes"]
                        key = (*data["judge_traces"],qid)
                        record = (tuple(marks),row["answers"][qid])
                        if totals.setdefault(key,record)!=record:
                            raise ValueError("Противоречие между повторно использованными голосами")
                        samples[name,blind][key] = marks[0]==marks[1]
            if "report-only" not in methods or "full-chat" not in methods:
                continue
            rows2 = [methods[m] for m in ("full-chat","report-only")]
            for qid in ids:
                key = digest(" ".join(lookup[qid]["question"].casefold().split()))
                texts = [shown(r["answers"][qid]) for r in rows2]
                if len({" ".join(x.split()) for x in texts})==2:
                    pairs.setdefault(key,dict(dataset=name,case=case,id=qid,
                                              methods=[votes(r,qid) for r in rows2],texts=texts))
        if n+rejected>LIMITS.get(name,20):
            raise ValueError(f"{name} · превышен лимит вопросов, проверьте состав выгрузки")
        counts[name] = (n,kept,rejected)
    if not questions:
        raise ValueError("Нет опубликованных вопросов")
    table = []
    for (name,blind), records in samples.items():
        table.append((NAMES[name],"Отсев" if blind else "С контекстом",sum(records.values()),len(records)))
    table.append(("Все серии","Без повторного счёта",sum(a==b for (a,b),_ in totals.values()),len(totals)))
    return inputs,questions,pairs,counts,table


def sample(pairs):
    """Draw without consulting model grades. Alternate long and short chats."""
    groups = defaultdict(list)
    for k in sorted(pairs,key=lambda k:digest("pair",k)):
        groups[pairs[k]["dataset"][:2]].append(k)
    chosen = []
    for i in range(max(map(len,groups.values()),default=0)):
        chosen.extend(g[i] for g in groups.values() if len(g)>i)
    return chosen[:PAIRS]


def save_json(path, data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2,sort_keys=True)+"\n",encoding="utf-8")


def export(folder=PILOT,out=None):
    inputs,questions,pairs,counts,table = collect(folder)
    selected = sample(pairs)
    out = out or folder
    m4,m5 = out/"m4",out/"m5"
    for path in (m4,m5):
        path.mkdir(parents=True,exist_ok=True)
    links4,links5 = [],[]
    code4,code5 = {},{}
    for person in (1,2):
        before = [["Код","Вопрос","Возможный ответ без текста","Можно угадать без текста?","Комментарий"]]
        check = [["Код","Вопрос","Предложенный эталон","Цитаты из разговора",
                  "Эталон верен?","Вопрос однозначен?","Комментарий"]]
        compare = [["Код","Вопрос","Эталон","Обязательные пункты","Ответ A","Ответ B",
                    "Оценка A","Оценка B","Что точнее?","Комментарий"]]
        for k in sorted(questions,key=lambda k:digest("question",person,k)):
            code = "Q"+digest(person,k)[:10]
            record = questions[k]
            q = record["question"]
            title = shown(q["question"])
            quotes = "\n\n".join(shown(item["quote"]) for item in q["sources"])
            before.append([code,title,"","",""])
            check.append([code,title,shown(q["answer"]),quotes,"","",""])
            code4[code] = dict(reviewer=person,origin=record["origin"],question_id=k,
                               source_refs=[s["ref"] for s in q["sources"]])
        for k in sorted(selected,key=lambda k:digest("order",person,k)):
            pair = pairs[k]
            q = questions[k]["question"]
            code = "P"+digest(person,k)[:10]
            # Independent item order, complementary A/B assignment across people.
            first = (int(digest("side",k)[0],16)+person)%2
            texts,methods = pair["texts"],pair["methods"]
            compare.append([code,shown(q["question"]),shown(q["answer"]),
                            "\n".join(map(shown,q["key_points"])),texts[first],texts[1-first],"","","",""])
            code5[code] = dict(reviewer=person,question_id=k,dataset=pair["dataset"],case=pair["case"],
                               id=pair["id"],A=methods[first],B=methods[1-first])
        write_csv(m4/f"questions-{person}.csv",before)
        write_csv(m4/f"check-{person}.csv",check)
        write_csv(m5/f"pairs-{person}.csv",compare)
        links4.append(f"- Проверяющий {person} · [вопросы](questions-{person}.csv) · [сверка](check-{person}.csv)")
        links5.append(f"- Проверяющий {person} · [пары](pairs-{person}.csv)")
    if len(code4)!=len(questions)*2 or len(code5)!=len(selected)*2:
        raise ValueError("Повтор кода в формах")
    save_json(m4/"key.json",dict(inputs=inputs,items=code4))
    save_json(m5/"key.json",dict(inputs=inputs,items=code5))
    summaries(m4,m5,links4,links5,counts,table,len(questions),pairs,selected)
    return len(questions),len(selected)


def summaries(m4,m5,links4,links5,counts,table,n,pairs,selected):
    lines = ["# М4 · Проверка вопросов", "",
             f"Для каждого из двух проверяющих подготовлено **{n} вопросов**. Оценки людей пока отсутствуют.", "",
             *links4, "",
             "1. Сохраните свою копию файла вопросов. Запишите возможный ответ без текста и укажите, "
             "можно ли догадаться о нём без диалога. Сохраните оценки до открытия сверки.",
             "2. Откройте сверку. Проверьте эталон по цитатам, затем однозначность вопроса. "
             "Используйте «да», «нет» или «недостаточно данных». Цитата может быть неполной. "
             "Без исходного разговора нельзя подтвердить, что ответа в нём нет.",
             "3. Оценивайте независимо. До сдачи не открывайте ключ, таблицы с оценками и форму второго человека.", "",
             "Годный вопрос имеет верный эталон, однозначен и не решается догадкой. Цель — минимум 75 % годных. "
             "Пропуски и неопределённые ответы нужно считать отдельно. После сдачи форм можно посчитать "
             "согласие людей и каппу Коэна по каждому признаку.", "",
             "## Состав", "",
             "| Серия | Проверены до отсева | Прошли отсев | Отбракованы до чтения |",
             "|---|---:|---:|---:|"]
    lines += [f"| {NAMES[name]} | {checked} | {kept} | {rejected} |"
              for name,(checked,kept,rejected) in counts.items() if name!="m2"]
    lines += ["", "Взяты все опубликованные вопросы последней попытки каждого пакета, включая решённые "
              "без текста. Отбракованные до чтения не включены, поскольку их полный текст недоступен. "
              "Одинаковые вопросы учитываются один раз. М1b ограничен 20 кандидатами, М2 использует те же вопросы. "
              "В расширении М2×3 до 60 кандидатов. В М3 до 21 вопроса, в М3×3 до 63 с учётом исходных.",
              "", "Показаны только опубликованные серии. Формы скрывают источники оценок, методы и результаты "
              "отсева. Служебные адреса в тексте скрыты. "
              "Предложенный эталон виден только на этапе сверки.", "",
              "[Ключ для организатора](key.json) сопоставляет коды, исходные номера и результаты отсева. "
              "Сохраните ключ вместе с копиями форм. [Проверка ответов](../m5/summary.md).",""]
    (m4/"summary.md").write_text("\n".join(lines),encoding="utf-8")
    lines = ["# М5 · Проверка ответов", "",
             f"У каждого проверяющего **{len(selected)} пар из {PAIRS} запланированных**. "
             "Оценки людей пока отсутствуют.", "", *links5, "",
             "Сохраните свою копию формы. Работайте независимо. До сдачи не открывайте ключ и результаты "
             "другого человека. Для каждого ответа выберите «верно», «частично» или «неверно». "
             "Верный ответ содержит все обязательные пункты. Частичный содержит часть и не противоречит эталону. "
             "Противоречие или отсутствие обязательных пунктов означает неверный ответ. Если в эталоне ответа нет, "
             "верно только признание его отсутствия. В последней оценке выберите A, B или «равны».",
             "", "## Состав пар", "",
             "| Серия | С чем сравнивают весь чат | Пар |", "|---|---|---:|"]
    for name in NAMES:
        count = sum(pairs[k]["dataset"]==name for k in selected)
        if count:
            lines.append(f"| {NAMES[name]} | Отчёт | {count} |")
    lines += ["", f"Число вопросов с различающимися ответами по чату и отчёту — {len(pairs)}. "
              "Дословно совпадающие ответы исключены. На каждый вопрос приходится максимум одна пара. "
              "Если один вопрос встречается в исходной и расширенной серии, берётся первая подходящая пара. "
              "При отборе чередуются М2 и М3, включая их расширения. Сортировка по хешу вопроса "
              "не учитывает вердикты. Порядок строк разный, ответы A и B у второго человека переставлены. "
              "По этой выборке нельзя оценить общую долю выигрышей отчёта.", "",
              "## Согласие двух оценок судьи", "",
              "| Серия | Этап | Одинаковые вердикты | Расхождения |", "|---|---|---:|---:|"]
    lines += [f"| {label} | {stage} | {ratio(matches,total)} | {total-matches} |"
              for label,stage,matches,total in table]
    lines += ["", "В расчёт вошли все опубликованные ответы финальных пакетов. Повторно использованные "
              "голоса в общем итоге учтены один раз. М2 повторно использует ответы М1b по всему чату. "
              "В М3 первая попытка без контекста уже входит в отсев. "
              "Совпадение означает один и тот же вердикт DeepSeek Pro по одному ответу при прямом и обратном "
              "порядке вопросов в пакете. Это не проверяет влияние перестановки A и B. "
              "Парного прогона судьи в двух порядках нет. Оценки двух разных людей также не позволяют отделить "
              "эффект порядка от различий между проверяющими.", "",
              "[Ключ для организатора](key.json) содержит методы и оба голоса по каждому ответу. "
              "Для сравнения с людьми используется худший из двух вердиктов по рубрике пилота.", "",
              "## Как воспроизвести обе проверки", "",
              "Запустите из корня репозитория `python -m bench.manual --out runs/review`. "
              "Входы — опубликованные JSON в `results/report/pilot`. "
              "Список файлов и контрольные суммы записаны в ключах. Сохраняйте заполненные формы отдельно. "
              "Экспорт пересоздаёт пустые бланки. Модель и журналы не требуются.", "",
              "[Проверка вопросов](../m4/summary.md)", ""]
    (m5/"summary.md").write_text("\n".join(lines),encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot",type=Path,default=PILOT)
    parser.add_argument("--out",type=Path)
    args = parser.parse_args()
    n,pairs = export(args.pilot,args.out)
    print(f"М4 · {n} вопросов, М5 · {pairs} пар")
