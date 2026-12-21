# SPDX-License-Identifier: AGPL-3.0-only
"""Standalone M2×3. See docs/report/M2X3.md for the three separate budgeted stages."""
import argparse
import asyncio
import csv
import json
import os
from collections import Counter
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from knit.report import editor, report_size
from knit.report.chat import model_client
from knit.report.store import Store
from knit.report.versions import Versions
from .calibrate import tokenizer
from .contexts import transcript
from .judge import JUDGE, OpenPilot, select
from .limits import Budget, StopRun, spent, unknown_reserve
from .m1b import digest, encoded, examples, measured, ratio, save, validated
from .m2 import check_full_chat, readonly
from .readers import prompt
from .replay_editor import import_pair, pairs

BOOK = "publication-review-60"
PLAN = Path("eval/dialogs/agendas") / (BOOK+".json")
DIALOG = Path("runs/calibration") / BOOK
RUN = Path("runs/m2x3")
OUT = Path("results/report/pilot/m2x3")
TURNS, PACKETS, COUNT = 60, 3, 20
METHODS = ("full-chat", "report-only")


def source(folder):
    """Use exactly the final chat messages that also reach the editor."""
    manifest = json.loads((folder/"manifest.json").read_text())
    if (manifest.get("protocol") != "m2x3" or manifest["plan_exchanges"] != TURNS or manifest["model"] != "mimo-v2.6-pro"
            or manifest["agenda_sha"] != digest(PLAN.read_text(encoding="utf-8"))):
        raise StopRun("Нужна отдельная калибровка М2×3 с исходным планом")
    with readonly(folder/"journal.sqlite") as db:
        expected = [(n, BOOK, (n-1)//10+1, f"s{(n-1)//10+1}.{2*((n-1)%10)+1}",
                     f"s{(n-1)//10+1}.{2*((n-1)%10)+2}") for n in range(1,TURNS+1)]
        rows = pairs(db, TURNS)
        if rows != expected or db.execute("SELECT count(*) FROM exchanges").fetchone()[0] != TURNS:
            raise StopRun("Нужны шесть чатов по десять завершённых обменов")
        if not db.execute("""SELECT 1 FROM tool_calls t
                JOIN chat_papers p ON p.book=t.book AND 'd'||p.num=json_extract(t.output,'$.ref')
                JOIN exchanges e ON e.trace_id=t.trace_id
                WHERE t.book=? AND t.name='open_paper' AND (p.full=1 OR length(trim(p.abstract))>0)
                AND EXISTS (SELECT 1 FROM tool_calls s WHERE s.name='search_papers'
                    AND s.error IS NULL AND s.book=t.book AND s.rowid<t.rowid
                    AND json_array_length(s.output)>0) LIMIT 1""",(BOOK,)).fetchone():
            raise StopRun("В 60 обменах нет успешного поиска с открытием статьи или аннотации")
        messages = dict(db.execute("SELECT ref,text FROM chat_messages WHERE book=? ORDER BY session,num", (BOOK,)))
    if list(messages) != [ref for *_,q,a in expected for ref in (q,a)] or not all(t.strip() for t in messages.values()):
        raise StopRun("Не совпадают 120 адресов реплик")
    return messages


def batches(messages):
    items = list(messages.items())
    if len(items) != 2*TURNS:
        raise StopRun("Нужны 120 реплик")
    width = len(items)//PACKETS
    return [dict(items[i:i+width]) for i in range(0,len(items),width)]


def materials(folder):
    with readonly(folder/"journal.sqlite") as db:
        rows = db.execute("""SELECT num,paper_id,source,title,url,full,length(trim(abstract)) FROM chat_papers
                              WHERE book=? ORDER BY num""",(BOOK,))
        return [dict(ref=f"d{n}",id=key,source=provider or "europepmc",title=title,url=url,
                     access="full" if full else "abstract" if abstract else "metadata")
                for n,key,provider,title,url,full,abstract in rows]


async def prepare(folder, messages, out, client, tok, limit):
    """One edit at each session boundary. Never import later sessions before this edit."""
    with readonly(folder/"journal.sqlite") as src, closing(Store(out/"journal.sqlite",BOOK)) as store:
        editor.setup(store)
        budget = Budget(store.db,limit,tok)
        rows = pairs(src,TURNS)
        versions = Versions(store)
        for i in range(0,TURNS,10):
            refs = [ref for *_,q,a in rows[i:i+10] for ref in (q,a)]
            old = store.db.execute("""SELECT operation,outcome FROM editor_runs
                WHERE report_id=? AND triggers=? ORDER BY rowid DESC LIMIT 1""",(BOOK,json.dumps(refs))).fetchone()
            for _,_,session,q,a in rows[i:i+10]:
                import_pair(src,store,session,[q,a])
            if old and old[1] in ("ok","unchanged"):
                continue
            if store.db.execute("SELECT count(*) FROM chat_messages").fetchone()[0] != 2*(i+10):
                raise StopRun("Редактор видит более поздние сообщения")
            await editor.edit(store,client,refs,uuid4().hex,resume=old[0] if old else None,
                              before_request=budget,seconds=1800,network_retries=1)
            print(f"Учтено {i+10}/{TURNS} обменов, расход {spent(store.db):.2f} ₽",flush=True)
        version = versions.get()
        if not version:
            raise StopRun("Редактор не создал отчёт")
        (out/"report.md").write_text(version.report.render(store.source),encoding="utf-8")
    return verified(messages,out)


def verified(messages, out):
    with readonly(out/"journal.sqlite") as db, closing(Store(":memory:",BOOK)) as store:
        db.backup(store.db)
        raw = list(db.execute("SELECT ref,text FROM chat_messages WHERE book=? ORDER BY session,num",(BOOK,)))
        runs = [json.loads(r) for r, in db.execute("""SELECT triggers FROM editor_runs WHERE report_id=?
            AND outcome IN ('ok','unchanged') ORDER BY rowid""",(BOOK,))]
        if raw != list(messages.items()) or runs != [list(messages)[i:i+20] for i in range(0,120,20)]:
            raise StopRun("Редактор не прочитал все шесть чатов")
        version = Versions(store).get()
        text = (out/"report.md").read_text(encoding="utf-8")
        if not version or text != version.report.render(store.source):
            raise StopRun("Файл отчёта расходится с журналом")
        length = report_size.measure(version.report,sum(len(t) for t in messages.values()))
        return text,length


def clean(candidates, fragment, packet, seen):
    items, rejected = validated(candidates,fragment)
    def key(old):
        return "q"+str((packet-1)*COUNT+int(old[1:]))
    for row in rejected:
        row["id"] = key(row["id"])
    usable = []
    for q in items:
        q["id"] = key(q["id"])
        if " ".join(q["question"].casefold().split()) in seen:
            rejected.append(dict(id=q["id"],reason="duplicate"))
        else:
            usable.append(q)
    return usable,rejected


async def screen(pilot, messages, out):
    history, groups, seen = [], [], set()
    for packet, fragment in enumerate(batches(messages),1):
        excluded = []
        for attempt in (1,2):
            prefix = f"m2x3/{packet}/{attempt}"
            focus = (f"Речь об обменах {20*packet-19}–{20*packet}. Вопрос должен однозначно задавать период "
                     "или обсуждение даже при чтении всего диалога. Бери цитаты только из данного фрагмента.")
            if excluded:
                focus += "\nУже решены без текста, исключи эти вопросы:\n"+encoded(excluded)
            system = prompt("examiner").replace("{count}",str(COUNT)).replace("{focus}",focus)
            request = [dict(role="system",content=system),dict(role="user",content=transcript(fragment))]
            def twenty(data):
                if not isinstance(data["questions"],list) or len(data["questions"]) != COUNT:
                    raise ValueError("count")
                return data["questions"]
            candidates, trace = await pilot.call("examiner",prefix+"/exam",request,system,twenty)
            items,rejected = clean(candidates,fragment,packet,seen)
            controls = [await pilot.read(prefix+"/blind","",items,i) for i in (1,2)] if items else []
            kept = select(items,controls) if items else []
            dropped = [q for q in items if q not in kept]
            history.append(dict(packet=packet,attempt=attempt,questions=items,rejected=rejected,trace_id=trace,
                                controls=controls,kept=[q["id"] for q in kept],dropped=dropped))
            save(out/"screen.json",history)
            if len(kept) >= COUNT//2:
                break
            excluded = [q["question"] for q in dropped]
        if not kept:
            raise StopRun(f"Пакет {packet} остался без вопросов")
        seen.update(" ".join(q["question"].casefold().split()) for q in items)
        groups.append(kept)
    return groups


def costs(skip=()):
    """The three stages use separate journals but draw on one ceiling."""
    from .limits import missing_reserve
    total, reserve = Decimal(0), Decimal(0)
    for folder in (DIALOG, RUN/"editor", RUN):
        reserve += sum(r for r,_ in missing_reserve(folder))
    journals = [*DIALOG.parent.glob("check*.sqlite"), DIALOG/"journal.sqlite",
                RUN/"editor"/"journal.sqlite", RUN/"journal.sqlite"]
    for path in journals:
        if path.is_file() and path not in skip:
            with readonly(path) as db:
                total += spent(db)
                reserve += unknown_reserve(db)
    return total, reserve


def remaining(limit, skip=()):
    used, reserve = costs(skip)
    if not limit.is_finite() or not 0 < limit <= 1500 or used + reserve >= limit:
        raise StopRun("Проверьте суммарный предел М2×3, расходы и резерв")
    return limit - used - reserve


PROBES = (
    "abstract reporting discrepancies",
)


async def dialogue(limit):
    from . import calibrate, preflight
    agenda = json.loads(PLAN.read_text())
    if agenda["exchanges"] != TURNS or agenda["id"] != BOOK:
        raise StopRun("Нужен план М2×3 на 60 обменов")
    DIALOG.parent.mkdir(exist_ok=True,parents=True)
    os.environ["KNIT_MAX_TOKENS"] = "32768"
    for i, topic in enumerate(PROBES,1):
        question = (f"Проверь поиск по теме «{topic}». Сделай один запрос search_papers в Europe PMC по "
                    "этой английской фразе, открой одну из найденных публикаций через open_paper по точному id "
                    "из своей выдачи. Назови её заголовок и год. Больше ничего не нужно.")
        path = DIALOG.parent/f"check-{i}.sqlite"
        if path.exists():
            with readonly(path) as db:
                old = db.execute("SELECT text FROM chat_messages WHERE role='user' LIMIT 1").fetchone()
                if old and old[0] != question:
                    raise StopRun("Проверки М2×3 должны находиться в отдельной рабочей копии")
        async def probe():
            if remaining(limit, [path]) < 75:
                raise StopRun("Остаток меньше предела проверки источника")
            return await preflight.check(DIALOG.parent,i,question)
        if not await resume(probe):
            with readonly(path) as db:
                if not calibrate.opened_abstract(db):
                    raise StopRun(f"Проверка поиска и открытия статей №{i} не прошла")
            print("Полный текст недоступен. Проверена открытая аннотация.",flush=True)
        print(f"Проверка {i} из {len(PROBES)} завершена",flush=True)
    # calibrate.run itself accounts for the probes, dialog journal and its missing-call reserves.
    other = sum(sum(costs_for(path)) for path in (RUN/"journal.sqlite",RUN/"editor"/"journal.sqlite"))
    os.environ["KNIT_MAX_TOKENS"] = "131072"
    args = argparse.Namespace(plan=PLAN,exchanges=TURNS,max_rub=limit-other)
    await resume(lambda: calibrate.run(args,m2x3=True), progress=completed)


def completed():
    if not (DIALOG/"journal.sqlite").exists():
        return 0
    with readonly(DIALOG/"journal.sqlite") as db:
        return db.execute("SELECT count(*) FROM exchanges WHERE done_ms IS NOT NULL").fetchone()[0]


async def resume(operation, progress=lambda:0):
    transient = {"timeout","APITimeoutError","OpenAIConnectionError","ReadTimeout","APIConnectionError","empty"}
    previous, failures = progress(), 0
    while True:
        try:
            return await operation()
        except RuntimeError as exc:
            if str(exc) not in transient:
                raise
            now = progress()
            failures = failures+1 if previous == now else 1
            previous = now
            if failures >= 3:
                raise
            print("Возобновляем с последнего запроса после сбоя связи.",flush=True)
            await asyncio.sleep(2**failures)


def costs_for(path):
    from .limits import missing_reserve
    missing = sum((amount for amount,_ in missing_reserve(path.parent)),Decimal(0))
    if not path.exists():
        return Decimal(0),missing
    with readonly(path) as db:
        return spent(db),unknown_reserve(db)+missing


def publish(out, groups, rows, sha, length, totals):
    from .pilot_report import FIELDS
    questions = [q for group in groups for q in group]
    merged, paired = [], Counter()
    saved, reserve = totals
    sources = materials(DIALOG)
    save(out/"sources.json",sources)
    providers = Counter(item["source"] for item in sources)
    lines = ["# М2×3 · Сравнение полного чата и отчёта", "",
             "Шесть чатов по десять обменов. Экзаменатор составляет по 20 вопросов на каждую пару чатов. "
             "Два независимых чтения без текста предшествуют сравнению. Вопрос удаляется, если хотя бы один "
             "из четырёх голосов признал ответ правильным, кроме вопросов об отсутствии сведений. "
             "При менее чем десяти оставшихся вопросах допускается одна замена пакета.", "",
             "MiMo v2.6 Pro получает один и тот же полный текст отдельно для каждого пакета. "
             "DeepSeek V4 Pro 0813 оценивает ответы в двух порядках без исходного текста. "
             "Учитывается худшая оценка. Частичный ответ не засчитывается.", "",
             f"Источники разговора — Europe PMC ({providers['europepmc']}) и OpenAlex ({providers['openalex']}). "
             "[Открытые материалы и полнота текста](sources.json).", "",
             "| Источник | Видимых знаков | Токенов на пакет | Верно | Частично | Согласие судьи |",
             "|---|---:|---:|---:|---:|---:|"]
    for method, name, size in zip(METHODS,("Весь чат","Только отчёт"),(length.chat,length.report)):
        part = [r for r in rows if r["method"] == method]
        if [r["packet"] for r in part] != list(range(1,PACKETS+1)):
            raise StopRun("Не все пакеты завершены")
        for group,row in zip(groups,part,strict=True):
            check_full_chat(row,{q["id"] for q in group})
        results = {field:{key:value for row in part for key,value in row[field].items()}
                   for field in ("answers","grades")}
        merged.append(dict(results,method=method))
        grades = results["grades"].values()
        n = len(grades)
        if n != len(questions):
            raise StopRun("Повторяющиеся адреса вопросов")
        scores = Counter(g["verdict"] for g in grades)
        lines.append(f"| {name} | {size} | {part[0]['context_tokens']} | {ratio(scores['correct'],n)} "
                     f"| {ratio(scores['partial'],n)} | {ratio(sum(g['agree'] for g in grades),n)} |")
    for q in questions:
        paired[tuple(row["grades"][q["id"]]["verdict"] == "correct" for row in merged)] += 1
    lines += ["",f"Отчёт занимает {length.share} видимого текста разговора. Из 60 кандидатов "
              f"последних заходов осталось {len(questions)} вопросов.",
              f"Верно по обоим текстам — {paired[True,True]}, только по чату — {paired[True,False]}, "
              f"только по отчёту — {paired[False,True]}, ни по одному — {paired[False,False]}.","",
              f"Расход всех этапов — {saved:.2f} ₽. Резерв — {reserve:.2f} ₽.", "",
              "[Диалог](dialog.md) · [Отчёт](report.md) · [Вопросы](questions.json) · [Отсев](screen.json) · "
              "[Пример](example.md) · [Ответы](cases.md) · [CSV](questions.csv) · [Трассы](answers.json)", ""]
    examples(out, questions, merged)
    with (out/"questions.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file,fieldnames=FIELDS,lineterminator="\n")
        writer.writeheader()
        for row in rows:
            for q in groups[row["packet"]-1]:
                key = q["id"]
                grade = row["grades"][key]
                writer.writerow(dict(protocol="report-m2x3",dataset_sha256=sha,split="dev",case=BOOK,step=key,
                                     method=row["method"],adapter_version="2",repeat=1,
                                     expected=encoded({k:q[k] for k in ("answer","key_points","wrong_if")}),
                                     actual=encoded(dict(answer=row["answers"][key],**grade)),
                                     passed=int(grade["verdict"]=="correct"),ms=row["ms"],cost_usd="",trace_id=row["trace"]))
    (out/"summary.md").write_text("\n".join(lines),encoding="utf-8")


async def evaluate(pilot,messages,report,length,out):
    groups = await screen(pilot,messages,out)
    questions = [q for group in groups for q in group]
    save(out/"questions.json",dict(questions=questions))
    contexts = {"full-chat":transcript(messages),"report-only":report}
    sha = digest(encoded([digest(ctx) for ctx in contexts.values()]+[questions]))
    rows = []
    for packet, group in enumerate(groups,1):
        for method, context in contexts.items():
            row = await pilot.read(f"m2x3/{packet}/{method}",context,group,1)
            row.update(method=method,packet=packet)
            rows.append(measured(row,context,pilot.store.db))
            save(out/"answers.json",dict(reader="mimo-v2.6-pro",judge=JUDGE,dataset_sha256=sha,results=rows,
                                        prompts={k:digest(prompt(k)) for k in ("examiner","reader","reader-blind","judge")}))
    (out/"dialog.md").write_text(contexts["full-chat"]+"\n",encoding="utf-8")
    (out/"report.md").write_text(report,encoding="utf-8")
    publish(out,groups,rows,sha,length,costs())


async def follow(limit):
    messages = source(DIALOG)
    tok = tokenizer()
    client = model_client()
    client.extra_body["provider"] = {"order":["xiaomi","deepinfra"],"allow_fallbacks":False}
    os.environ["KNIT_STAGE"] = "m2x3-editor"
    os.environ["KNIT_MAX_TOKENS"] = "32768"
    client.extra_body["max_tokens"] = 32768
    text,length = await prepare(DIALOG,messages,RUN/"editor",client,tok,
                                remaining(limit,[RUN/"editor"/"journal.sqlite"]))
    os.environ["KNIT_STAGE"] = "m2x3-evaluation"
    with closing(Store(RUN/"journal.sqlite",BOOK)) as store:
        pilot = OpenPilot(store,client,tok,remaining(limit,[RUN/"journal.sqlite"]))
        await evaluate(pilot,messages,text,length,OUT)


async def run(stage, limit):
    if stage == "dialog" or (stage == "all" and completed() != TURNS):
        await dialogue(limit)
    if stage != "dialog":
        await follow(limit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=["dialog","follow","all"])
    parser.add_argument("--max-rub",type=Decimal,required=True)
    args = parser.parse_args()
    from knit.report.llm import settings
    from fcntl import flock, LOCK_EX, LOCK_NB
    RUN.mkdir(parents=True,exist_ok=True)
    with (RUN/".lock").open("a") as lock:
        flock(lock,LOCK_EX|LOCK_NB if args.stage == "dialog" else LOCK_EX)
        remaining(args.max_rub)
        if settings()[0] != "https://api.aitunnel.ru/v1" or os.getenv("KNIT_MODEL") != "mimo-v2.6-pro":
            raise StopRun("Для М2×3 требуется MiMo v2.6 Pro через AITunnel")
        if not Path("runs/tokenizer.json").exists():
            raise StopRun("Требуется локальный словарь MiMo")
        tokenizer()
        os.environ["KNIT_STAGE"] = "m2x3-"+args.stage
        try:
            asyncio.run(run(args.stage,args.max_rub))
        finally:
            total,reserve = costs()
            print(f"М2×3 · списано {total:.2f} ₽, резерв {reserve:.2f} ₽",flush=True)


if __name__ == "__main__":
    main()
