# SPDX-License-Identifier: AGPL-3.0-only
"""Regenerate reader artifacts from the journal, including unfinished turns."""
import csv
import json
import re
from math import ceil
from statistics import mean

from .limits import CONTEXT, OUTPUT, unknown_reserve, missing_reserve


def rows(db, table, trace):
    cursor = db.execute(f"SELECT * FROM {table} WHERE trace_id=? ORDER BY started_ms,rowid", (trace,))
    return [dict(zip([c[0] for c in cursor.description], row)) for row in cursor]


def tool_lines(tool):
    args, output = json.loads(tool["input"]), json.loads(tool["output"])
    if isinstance(output, list):
        lines = [f"**Поиск** · {args['query']} · {len(output)} результатов"]
        lines += [f"- [{p['title']}]({p['url']}) · {p['year']} · {p['id']}" for p in output]
        return lines
    if "ref" not in output:
        query = args.get("query", args.get("id", ""))
        return [f"**Ошибка** · {tool['name']} · {query} · {tool['error']}"]
    access = "полный текст" if output["full"] else "аннотация"
    warning = f" · сбой загрузки полного текста ({tool['error']})" if tool["error"] else ""
    return [f"**Открыта статья** · {output['ref']} · [{output['title']}]({output['url']}) · {access}{warning}"]


def reader_text(text, papers):
    """Keep the original transcript in SQLite, link only the reader's copy."""
    def cite(match):
        number = match[1] or match[2]
        url = papers.get(number)
        return f"[[{number}]]({url})" if url else "[источник не найден]"

    parts = re.split(r"(https?://[^\s)]+)", text)
    for i in range(0, len(parts), 2):
        prose = re.sub(r"\bs(\d+)\.(\d+)\b", r"чат \1, реплика \2", parts[i])
        parts[i] = re.sub(r"\[d(\d+)\]|\bd(\d+)\b", cite, prose)
    return "".join(parts)


def markdown_message(text):
    # Keep headings within the exchange when navigating the Markdown outline.
    return re.sub(r"^(#{1,6}) ", lambda m: "#" * min(6, len(m[1])+3) + " ", text, flags=re.M)


INPUT = CONTEXT - OUTPUT


def active_ms(events):
    # Union of actual calls. Parallel tool requests overlap, process downtime is excluded.
    elapsed = end = 0
    for event in sorted(events, key=lambda x: x["started_ms"]):
        start = event["started_ms"]
        stop = start + event["elapsed_ms"]
        elapsed += max(0, stop-max(start, end))
        end = max(end, stop)
    return elapsed


def export(store, folder, tok, preflight, agenda):
    db = store.db
    def size(text):
        return len(tok.encode(text, add_special_tokens=False).ids)
    dialog = ["# " + agenda["topic"], "",
              "Калибровочный диалог двух моделей MiMo. Ответы и ссылки требуют научной проверки.", ""]
    papers = {str(n): url for n, url in db.execute(
        "SELECT num,url FROM chat_papers WHERE book=?", (store.book,))}
    local = provider = 0
    for reply, out, thinking in db.execute("""
        SELECT response,output_tokens,reasoning_tokens FROM model_calls
        WHERE caller='chat' AND reply_ref IS NOT NULL AND reasoning_tokens IS NOT NULL
    """):
        if out is not None and out > thinking:
            local += size(reply)
            provider += out - thinking
    ratio = provider / local if local else 1
    scale = ratio if abs(ratio-1) > .02 else 1
    all_text = all_materials = 0
    stats, total, context = [], 0, 0
    for n, session, ref, trace, start, done in db.execute("SELECT * FROM exchanges ORDER BY n"):
        if (n-1) % 10 == 0:
            context = 0
            dialog.extend([f"## Чат {session}", ""])
        calls = rows(db, "model_calls", trace)
        tools = rows(db, "tool_calls", trace)
        assistant = [c for c in calls if c["caller"] == "chat"]
        history = {r: t for r, _, t in store.history(session)}
        user = history.get(ref, "")
        reply_ref = next((c["reply_ref"] for c in assistant if c["reply_ref"]), "")
        final = assistant[-1] if assistant else {}
        reply = final.get("response", "") if reply_ref else ""
        dialog.extend([f"### Вопрос {n}", "", f"**{ref} · Пользователь**", "", user, ""])
        notes = []
        for call in assistant:
            if call["finish_reason"] == "tool_calls" and not call["error"]:
                note = json.loads(call["response"])["content"]
                if note:
                    notes.append(note)
                    dialog.extend(["**MiMo · по ходу поиска**", "", markdown_message(note), ""])
            for t in tools:
                if t["parent_id"] == call["span_id"]:
                    dialog.extend([*tool_lines(t), ""])
        dialog.extend([f"**{reply_ref} · MiMo**" if reply else "**Ответ не завершён**",
                       "", markdown_message(reply), "", "---", ""])
        reply = "".join(notes) + reply
        materials = [json.loads(t["output"]) for t in tools if t["name"] == "open_paper"]
        texts = [m["text"] for m in materials if "text" in m]
        user_tokens, reply_tokens = size(user), size(reply)
        material_tokens = sum(map(size, texts))
        context += user_tokens + reply_tokens
        all_text += user_tokens + reply_tokens
        all_materials += material_tokens
        cost = sum(c["cost_rub"] or 0 for c in calls)
        total += cost
        errors = [f"{c['kind']}/{c['outcome']}/{c['error']}" for c in calls + tools if c["error"]]
        first = next((c for c in assistant if c["reply_ref"] or
                      (c["finish_reason"] == "tool_calls" and not c["error"]
                       and json.loads(c["response"])["content"])), None)
        ttft = None
        if first and first["ttft_ms"] is not None:
            ttft = active_ms([c for c in assistant + tools if c["started_ms"] < first["started_ms"]])
            ttft += first["ttft_ms"]
        searches = [t for t in tools if t["name"] == "search_papers"]
        stats.append(dict(
            n=n, session=session, status="ok" if done else "incomplete", user_chars=len(user),
            user_tokens=user_tokens, answer_chars=len(reply), answer_tokens=reply_tokens,
            input_tokens=sum(c["input_tokens"] or 0 for c in assistant),
            cached_tokens=sum(c.get("cached_tokens") or 0 for c in assistant),
            peak_input=max((c["input_tokens"] or 0 for c in assistant), default=0),
            reasoning=sum(c["reasoning_tokens"] or 0 for c in assistant),
            searches=sum(not t["error"] for t in searches),
            failed_searches=sum(bool(t["error"]) for t in searches), opened=len(texts),
            full_texts=sum(bool(m.get("full")) for m in materials),
            material_chars=sum(map(len, texts)), material_tokens=material_tokens,
            ttft_ms=ttft, answer_ms=active_ms(assistant+tools) if done else None,
            exchange_ms=active_ms(calls+tools) if done else None,
            wall_ms=done-start if done else None,
            cost_rub=round(cost, 4), total_rub=round(total, 4), chat_tokens=context,
            context_percent=round(100*context/INPUT, 3),
            all_tokens=round(all_text*scale), all_percent=round(100*all_text*scale/INPUT, 3),
            with_docs=round((all_text+all_materials)*scale),
            with_docs_percent=round(100*(all_text+all_materials)*scale/INPUT, 3), errors=", ".join(errors),
            trace_id=trace))
    (folder/"dialog.md").write_text(reader_text("\n".join(dialog), papers), encoding="utf-8")
    if not stats:
        return
    with (folder/"stats.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=stats[0])
        writer.writeheader()
        writer.writerows(stats)
    complete = [s for s in stats if s["status"] == "ok"]
    manifest = json.loads((folder/"manifest.json").read_text())
    missing = missing_reserve(folder)
    reserve = float(manifest["reserve_rub"]) + float(unknown_reserve(db)) + sum(float(a) for a,_ in missing)
    lines = ["# Калибровка MiMo V2.6 Pro", "",
             f"Завершено обменов — {len(complete)}. Диалог стоил {total:.2f} ₽, с проверками — {float(preflight)+total:.2f} ₽.",
             "", f"Подтверждённая стоимость проверок — {float(preflight):.2f} ₽. "
             f"Отдельно зарезервировано {reserve:.2f} ₽ на запросы без цены. "
             "В расходы этот резерв не включён.",
             *(f"В том числе до {amount:.2f} ₽ за вызов без записи в журнале. {reason}"
               for amount, reason in missing),
             "", "## Контекст", "",
             f"[FAQ AITunnel](https://aitunnel.ru/faq/kakoj-kontekst-mimo-v2-6-pro) указывает окно {CONTEXT:,} токенов на вход и ответ вместе. "
             "[Карточка модели](https://aitunnel.ru/models/mimo-v2-6-pro) указывает 1 050 000. Для расчётов использовано меньшее значение. "
             f"При резерве {OUTPUT:,} на выход для входа остаётся {CONTEXT-OUTPUT:,}. "
             "Короткий пробный запрос с полным лимитом выхода принят. Предельный вход экспериментально не заполняли.", ""]
    if complete:
        count = len(complete)
        turns = mean(s["user_tokens"]+s["answer_tokens"] for s in complete)
        with_docs = turns + mean(s["material_tokens"] for s in complete)
        duration = sum(s["exchange_ms"] for s in complete)/1000
        lines += [
            f"Максимальный размер переписки в одном чате — {max(s['chat_tokens'] for s in complete)} токенов "
            f"({max(s['context_percent'] for s in complete):.2f}% доступного входа). "
            f"Пиковый вход одного запроса — {max(s['peak_input'] for s in complete)} токенов.",
            "", f"Во всех чатах вместе — {complete[-1]['all_tokens']:,} токенов реплик "
            f"({complete[-1]['all_percent']:.2f}%). С открытыми материалами — {complete[-1]['with_docs']:,} "
            f"({complete[-1]['with_docs_percent']:.2f}%). Доли ниже рассчитаны от {INPUT:,} доступных токенов.",
            "", f"Сверка финальных ответов по usage без рассуждений — {provider:,} токенов против "
            f"{local:,} по словарю. Отношение {ratio:.4f}. Коэффициент сквозных рядов {scale:.4f} "
            "(коррекция при расхождении свыше 2%).",
            "", f"Имитатор получил план на {manifest.get('plan_exchanges', 20)} обменов. "
            f"В файле сценария указано {agenda.get('exchanges', 40)}. Каждые 10 обменов у ассистента новый чат.",
            "", "### Когда закончится место", "",
            f"Для непройденных порогов дана линейная оценка по {count} завершённым обменам "
            "с постоянным средним приростом. Указан номер первого обмена на пороге.",
            "", "| Что читает модель | 10% | 50% | 100% |", "|---|---:|---:|---:|"]
        for key, label in (("all_tokens", "Переписка"), ("with_docs", "Переписка и материалы")):
            cells = []
            for part in (.1, .5, 1):
                hit = next((s["n"] for s in complete if s[key] >= part*INPUT), None)
                cells.append(str(hit) if hit else f"≈ {ceil(part*INPUT*count/max(1, complete[-1][key]))}")
            lines.append(f"| {label} | " + " | ".join(cells) + " |")
        lines += [
            "", f"В среднем в ответе {mean(s['answer_tokens'] for s in complete):.0f} токенов. "
            f"В паре реплик {turns:.0f}, с текстами открытых статей {with_docs:.0f}. "
            f"Поиск был в {sum(s['searches']>0 for s in complete)}/{count} ответов, в среднем {mean(s['searches'] for s in complete):.2f} запроса.",
            "", f"Открытий статей — {sum(s['opened'] for s in complete)}, "
            f"из них с полным текстом — {sum(s['full_texts'] for s in complete)}. "
            f"Обменов со сбоями — {sum(bool(s['errors']) for s in complete)}.",
            "", f"Завершённые обмены заняли {duration/60:.1f} мин. Среднее время с имитатором — {duration/count:.1f} с. "
            f"Средняя цена — {mean(s['cost_rub'] for s in complete):.2f} ₽.", ""]
        for target in (40, 100):
            lines.append(f"- {target} обменов при том же режиме — около {duration*target/count/60:.1f} мин "
                         f"и {mean(s['cost_rub'] for s in complete)*target:.2f} ₽. "
                         f"Реплики займут {turns*scale*target:,.0f} токенов ({100*turns*scale*target/INPUT:.1f}%), "
                         f"с материалами — {with_docs*scale*target:,.0f} ({100*with_docs*scale*target/INPUT:.1f}%).")
    inp, cached, hits, measured, calls = db.execute("""
        SELECT sum(input_tokens),sum(cached_tokens),sum(cached_tokens>0),
               count(cached_tokens),count(*) FROM model_calls WHERE error IS NOT 'budget'
    """).fetchone()
    lines += ["", "## Тариф и кэш", "",
              "По [тарифу MiMo](https://aitunnel.ru/models/mimo-v2-6-pro) за 1000 токенов платим в рублях.",
              "", "| Маршрут | Обычный вход | Повторный вход из кэша | Выход |",
              "|---|---:|---:|---:|", "| Xiaomi | 0,087 | 0,00072 | 0,174 |",
              "| DeepInfra | 0,0774 | 0,00065 | 0,1566 |", "",
              f"Поле cached_tokens пришло в {measured} из {calls} вызовов обеих ролей. "
              f"Повторный вход обнаружен в {hits or 0}. Из {inp or 0} токенов входа "
              f"провайдер отметил {cached or 0} как кэшированные ({100*(cached or 0)/(inp or 1):.1f}%). "
              "Цена по журналу взята из usage.cost. Попадание в кэш при следующем чтении не гарантировано.",
              "", "## Вход ассистента и объём для читателя", "",
              "| № | Чат | Вход ассистента, пик | Все реплики, ток. / % | С материалами, ток. / % |",
              "|---:|---:|---:|---:|---:|"]
    for s in stats:
        lines.append(("| {n} | {session} | {peak_input} | {all_tokens} / {all_percent}% | "
                      "{with_docs} / {with_docs_percent}% |").format(**s))
    lines += ["", "## Размеры и поиск", "",
              "| № | Чат | Вопрос, зн. / ток. | Ответ, зн. / ток. | Вход, сумма / пик | Рассуждения | Поиск, успех / сбой | Открыто / полных | Материалы, зн. / ток. | Чат, ток. / % входа |",
              "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for s in stats:
        lines.append(("| {n} | {session} | {user_chars} / {user_tokens} | {answer_chars} / {answer_tokens} | "
                      "{input_tokens} / {peak_input} | {reasoning} | {searches} / {failed_searches} | {opened} / {full_texts} | "
                      "{material_chars} / {material_tokens} | {chat_tokens} / {context_percent}% |").format(**s))
    lines += ["", "## Время и стоимость", "",
              "| № | До начала ответа, мс | Ответ с поиском, мс | Весь обмен, мс | ₽ | Всего, ₽ | Состояние | Сбои |",
              "|---:|---:|---:|---:|---:|---:|---|---|"]
    for s in stats:
        lines.append(("| {n} | {ttft_ms} | {answer_ms} | {exchange_ms} | {cost_rub:.2f} | {total_rub:.2f} | "
                      "{status} | {errors} |").format(**s).replace(" None ", " — "))
    lines += ["", "## Как читать числа", "",
              "Токены видимого текста оценены локальным [словарём MiMo V2.6 Pro RL](https://huggingface.co/XiaomiMiMo/MiMo-V2.6-Pro-RL/blob/main/tokenizer.json). "
              "Вход и рассуждения ассистента взяты из usage всех его шагов. Цена включает имитатора. "
              "Время обмена — сумма интервалов вызовов без простоев между перезапусками. Параллельные шаги учтены один раз. "
              "Календарное время есть в CSV в поле wall_ms. "
              "Время до первого токена видимого ответа отсчитывается от первого запроса ассистента и включает поиск. "
              "Размер чата включает только видимые реплики. Открытые статьи сохраняются отдельно и подаются на текущем ходу. "
              "В объёме материалов учитывается каждое успешное открытие, включая повторные. "
              "Новые чаты сохраняют тетрадь. Повторные запросы и служебные поля увеличивают суммарный вход."]
    (folder/"stats.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
