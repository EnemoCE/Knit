# SPDX-License-Identifier: AGPL-3.0-only
"""Regenerate reader artifacts from the journal, including unfinished turns."""
import csv
import json
import re
from math import ceil
from statistics import mean

from .limits import CONTEXT, OUTPUT, unknown_reserve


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


def markdown_message(text):
    # Keep headings within the exchange when navigating the Markdown outline.
    return re.sub(r"^(#{1,6}) ", lambda m: "#" * min(6, len(m[1])+3) + " ", text, flags=re.M)


def export(store, folder, tok, preflight):
    db = store.db
    def size(text):
        return len(tok.encode(text, add_special_tokens=False).ids)
    dialog = ["# Система вознаграждения у крысы", "",
              "Калибровочный диалог двух моделей MiMo. Ответы и ссылки требуют научной проверки.", ""]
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
        reply = history.get(reply_ref, "")
        dialog.extend([f"### Обмен {n}", "", f"**{ref} · Пользователь**", "", user, ""])
        if tools:
            dialog.extend([f"**Шаги поиска и чтения · {len(tools)}**", ""])
            for t in tools:
                dialog.extend([*tool_lines(t), ""])
        dialog.extend([f"**{reply_ref} · MiMo**" if reply else "**Ответ не завершён**",
                       "", markdown_message(reply), "", "---", ""])
        materials = [json.loads(t["output"]) for t in tools if t["name"] == "open_paper"]
        texts = [m["text"] for m in materials if "text" in m]
        user_tokens, reply_tokens = size(user), size(reply)
        context += user_tokens + reply_tokens
        cost = sum(c["cost_rub"] or 0 for c in calls)
        total += cost
        errors = [f"{c['kind']}/{c['outcome']}/{c['error']}" for c in calls + tools if c["error"]]
        final = assistant[-1] if assistant else {}
        chat_start = assistant[0]["started_ms"] if assistant else None
        ttft = final.get("ttft_ms")
        stats.append(dict(
            n=n, session=session, status="ok" if done else "incomplete", user_chars=len(user),
            user_tokens=user_tokens, answer_chars=len(reply), answer_tokens=reply_tokens,
            input_tokens=sum(c["input_tokens"] or 0 for c in assistant),
            cached_tokens=sum(c.get("cached_tokens") or 0 for c in assistant),
            peak_input=max((c["input_tokens"] or 0 for c in assistant), default=0),
            reasoning=sum(c["reasoning_tokens"] or 0 for c in assistant),
            searches=sum(t["name"] == "search_papers" for t in tools), opened=len(texts),
            full_texts=sum(bool(m.get("full")) for m in materials),
            material_chars=sum(map(len, texts)), material_tokens=sum(map(size, texts)),
            ttft_ms=final["started_ms"]-chat_start+ttft if ttft is not None and reply else None,
            answer_ms=done-chat_start if done and chat_start else None, exchange_ms=done-start if done else None,
            cost_rub=round(cost, 4), total_rub=round(total, 4), chat_tokens=context,
            context_percent=round(100*context/CONTEXT, 3), errors=", ".join(errors),
            trace_id=trace))
    (folder/"dialog.md").write_text("\n".join(dialog), encoding="utf-8")
    if not stats:
        return
    with (folder/"stats.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=stats[0])
        writer.writeheader()
        writer.writerows(stats)
    complete = [s for s in stats if s["status"] == "ok"]
    manifest = json.loads((folder/"manifest.json").read_text())
    reserve = float(manifest["reserve_rub"]) + float(unknown_reserve(db))
    lines = ["# Калибровка MiMo V2.6 Pro", "",
             f"Завершено обменов — {len(complete)}. Диалог стоил {total:.2f} ₽, с проверками — {float(preflight)+total:.2f} ₽.",
             "", f"Подтверждённая стоимость проверок — {float(preflight):.2f} ₽. "
             f"Отдельно зарезервировано {reserve:.2f} ₽ на запросы без цены. "
             "В расходы этот резерв не включён.",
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
            f"({max(s['context_percent'] for s in complete):.2f}% окна). Пиковый вход одного запроса — {max(s['peak_input'] for s in complete)} токенов.",
            f"При сохранении средней длины в непрерывном чате половина окна ожидается около обмена {ceil(CONTEXT/2/turns)}, "
            f"всё окно — около {ceil(CONTEXT/turns)}. Это линейная оценка. Каждые 10 обменов история здесь начинается заново.",
            "", f"Сумма видимых реплик всех чатов — {round(turns*count)} токенов. "
            f"Если склеить 40 похожих обменов для читателя, это около {40*turns:,.0f} токенов "
            f"({4000*turns/CONTEXT:.1f}% окна). С полным резервом выхода вход исчерпается около "
            f"обмена {ceil((CONTEXT-OUTPUT)/turns)} ещё до учёта системного промпта и результатов поиска.",
            "", f"В среднем в ответе {mean(s['answer_tokens'] for s in complete):.0f} токенов. "
            f"В паре реплик {turns:.0f}, с текстами открытых статей {with_docs:.0f}. "
            f"Поиск был в {sum(s['searches']>0 for s in complete)}/{count} ответов, в среднем {mean(s['searches'] for s in complete):.2f} запроса.",
            "", f"Открытий статей — {sum(s['opened'] for s in complete)}, "
            f"из них с полным текстом — {sum(s['full_texts'] for s in complete)}. "
            f"Обменов со сбоями — {sum(bool(s['errors']) for s in complete)}.",
            "", f"Завершённые обмены заняли {duration/60:.1f} мин. Среднее время с имитатором — {duration/count:.1f} с. "
            f"Средняя цена — {mean(s['cost_rub'] for s in complete):.2f} ₽.", ""]
        for target in (40, 100):
            lines.append(f"- При том же режиме {target} обменов займут около {duration*target/count/60:.1f} мин и обойдутся в {mean(s['cost_rub'] for s in complete)*target:.2f} ₽.")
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
              "", "## Размеры и поиск", "",
              "| № | Чат | Вопрос, зн. / ток. | Ответ, зн. / ток. | Вход, сумма / пик | Рассуждения | Поиск | Открыто / полных | Материалы, зн. / ток. | Чат, ток. / % окна |",
              "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for s in stats:
        lines.append(("| {n} | {session} | {user_chars} / {user_tokens} | {answer_chars} / {answer_tokens} | "
                      "{input_tokens} / {peak_input} | {reasoning} | {searches} | {opened} / {full_texts} | "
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
              "Время до первого токена видимого ответа отсчитывается от первого запроса ассистента и включает поиск. "
              "Размер чата включает только видимые реплики. Открытые статьи сохраняются отдельно и подаются на текущем ходу. "
              "В объёме материалов учитывается каждое успешное открытие, включая повторные. "
              "Новые чаты сохраняют тетрадь. Повторные запросы и служебные поля увеличивают суммарный вход."]
    (folder/"stats.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
