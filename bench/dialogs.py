# SPDX-License-Identifier: AGPL-3.0-only
"""Play one scheduled scenario in an isolated T9-compatible journal, without an editor."""
import argparse
import asyncio
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import time
from uuid import uuid4

from knit.report import journal, spend
from knit.report.chat import PROMPT, answer, model_client
from knit.report.papers import CardPapers
from knit.report.store import Store

SIMULATOR = (Path(__file__).resolve().parents[1] / "knit/report/prompts/simulator.md").read_text(encoding="utf-8")


def validate(card):
    try:
        _validate(card)
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError("Не хватает обязательных полей карточки или неверен их тип") from exc


def _validate(card):
    if not re.fullmatch(r"[\w-]+", card["id"]) or not card["topic"].strip() or not card["persona"].strip():
        raise ValueError("Нужны идентификатор карточки, тема и персона")
    count = card["exchanges"]
    if count < 1 or [s["exchange"] for s in card["schedule"]] != list(range(1, count+1)):
        raise ValueError("Расписание должно охватывать все обмены по порядку")
    seen = set()
    for step in card["schedule"]:
        if not step["user"].strip():
            raise ValueError("Нужно указание для каждого обмена")
        for event in step.get("events", []):
            if "target" in event and event["target"] not in seen:
                raise ValueError("Событие ссылается на ещё не появившуюся работу")
            if "source" in event:
                key = event["source"]
                source = card["sources"].get(key)
                if not source or not source.get("cite") or not source.get("says"):
                    raise ValueError(f"Нет данных источника {key}")
                seen.add(key)
    for n in card["poll_after"]:
        if not 1 <= n <= count:
            raise ValueError("Точка опроса вне диалога")
        for probe in card["probes"]:
            if probe["answer_after"].get(str(n)) not in probe["options"]:
                raise ValueError(f"Нет ответа на вопрос {probe['id']} после обмена {n}")


def read_card(path):
    card = json.loads(Path(path).read_text(encoding="utf-8"))
    validate(card)
    return card


def _introduced(card, step):
    return {e["source"]: card["sources"][e["source"]] for e in step.get("events", []) if "source" in e}


def simulation(card, step, history):
    instruction = [step["user"]]
    sources = _introduced(card, step)
    if sources:
        instruction.append("Передай выводы своими словами. Сохрани фамилии, год и все числа цифрами. "
                           "Не пиши условные коды работ.")
        for key, source in sources.items():
            instruction.append(f"{key}: {source['cite']}. {source['says']}")
    prompt = SIMULATOR.format(persona=card["persona"], topic=card["topic"],
                              agenda="Следуй указанию на текущий обмен.", exchange=step["exchange"],
                              total=card["exchanges"], instruction="\n".join(instruction))
    # Same history window as T9. Neither the answer key nor future events are sent.
    older = [text for _, role, text in history[:-6] if role == "user"]
    recent = [f"{role}: {text}" for _, role, text in history[-6:]]
    return [dict(role="system", content=prompt),
            dict(role="user", content="\n\n".join(older + recent) or "Начни исследование.")]


def matches(text, sources):
    def numbers(value):
        return {n.replace(",", ".") for n in re.findall(r"(?<![\w.,])[-−]?\d+(?:[.,]\d+)?", value.replace("−", "-"))}
    words = set(re.findall(r"\w+", text.casefold()))
    present = numbers(text)
    for source in sources.values():
        names = set(re.findall(r"[^\W\d_]+", source["cite"].casefold())) - {"и", "др", "et", "al"}
        if not names <= words or not numbers(source["cite"] + " " + source["says"]) <= present:
            return False
    return True


async def _simulate(store, client, trace, session, ref, messages, sources, n):
    if store.track_spend:
        spend.check()
    meta = journal.metadata(trace, messages, temperature=client.temperature,
                            max_tokens=client.extra_body.get("max_tokens"), started_ms=round(time.time()*1000))
    start = time.monotonic()
    text, usage, finish, first, error = "", {}, None, None, None
    try:
        async for part in client.astream(messages):
            usage.update(part.response_metadata.get("raw_usage") or {})
            finish = part.response_metadata.get("finish_reason") or finish
            if part.text and first is None:
                first = round(1000 * (time.monotonic()-start))
            text += part.text
        if finish != "stop" or not text.strip():
            raise RuntimeError(f"Имитатор не закончил реплику {n}")
        if not matches(text, sources):
            error = "card_mismatch"
            return False
        if store.ask(session, text) != ref:
            raise RuntimeError("Нарушена последовательность обменов")
        return True
    except (Exception, asyncio.CancelledError) as exc:
        error = type(exc).__name__
        raise
    finally:
        store.finish(session, ref, client.model_name, messages, text, usage,
                     round(1000 * (time.monotonic()-start)), error, caller="simulator", meta=meta,
                     ttft_ms=first, finish_reason=finish, state_written={} if error else {"message": ref},
                     state_read={"exchange": n, "prior_questions": n-1, "recent_messages": min(6, 2*(n-1)),
                                 "sources": list(sources)})


def export(store, folder, card, invalid=None):
    lines = ["# " + card["topic"], "Учебный диалог. Работы и результаты в карточке вымышлены."]
    if invalid:
        lines.append(f"**Диалог непригоден. Не воспроизведено событие обмена {invalid}.**")
    for n, session, ref, trace, _, done in store.db.execute("SELECT * FROM exchanges ORDER BY n"):
        if not done and invalid:
            continue
        lines.append(f"## Обмен {n}" + ("" if done else " · ответ не завершён"))
        for address, role, text in store.source(ref)[1]:
            if role == "assistant":
                for name, args, output, error in store.db.execute("""
                    SELECT name,input,output,error FROM tool_calls WHERE trace_id=? ORDER BY rowid
                """, (trace,)):
                    params, result = json.loads(args), json.loads(output)
                    if name == "search_papers":
                        found = error or ", ".join(p["title"] for p in result) or "нет результатов"
                        lines.append(f"- Поиск «{params.get('query', '')}» — {found}")
                    else:
                        lines.append(f"- Открытие {params.get('id', '')} — {error or result['title']}")
            title = "Пользователь" if role == "user" else "Ассистент"
            lines.append(f"### {title} · {address}\n\n{text}")
    (folder / "dialog.md").write_text("\n\n".join(lines)+"\n", encoding="utf-8")


async def _quiet(token):
    pass


async def run(card, folder, *, simulator, assistant):
    """Resume completed exchanges, or return False after three failed attempts at one event."""
    validate(card)
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path, manifest = folder / "journal.sqlite", folder / "manifest.json"
    hashes = [hashlib.sha256(text.encode()).hexdigest() for text in
              (json.dumps(card, sort_keys=True), SIMULATOR, PROMPT)]
    meta = dict(card_sha=hashes[0], simulator_sha=hashes[1], prompt_sha=hashes[2],
                simulator=simulator.model_name, model=assistant.model_name)
    if manifest.exists() or path.exists():
        if not manifest.exists() or json.loads(manifest.read_text(encoding="utf-8")) != meta:
            raise ValueError("Карточка, модель или промпт изменились. Нужна отдельная папка.")
    else:
        manifest.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    with closing(Store(path, card["id"])) as store:
        db = store.db
        db.execute("""CREATE TABLE IF NOT EXISTS exchanges(
            n INTEGER PRIMARY KEY, session INTEGER, ref TEXT, trace_id TEXT UNIQUE,
            started_ms INTEGER, done_ms INTEGER)""")
        for step in card["schedule"]:
            n = step["exchange"]
            session, offset = divmod(n-1, 10)
            session += 1
            if session not in store.sessions():
                store.new_session()
            ref = f"s{session}.{2*offset+1}"
            with db:
                db.execute("INSERT OR IGNORE INTO exchanges VALUES (?,?,?,?,?,NULL)",
                           (n, session, ref, uuid4().hex, round(time.time()*1000)))
            trace, done = db.execute("SELECT trace_id,done_ms FROM exchanges WHERE n=?", (n,)).fetchone()
            if done:
                continue
            if len(store.history(session)) == 2*offset:
                history = [msg for i in range(1, session+1) for msg in store.history(i)]
                messages = simulation(card, step, history)
                failures, = db.execute("""SELECT count(*) FROM model_calls
                    WHERE trace_id=? AND caller='simulator' AND error='card_mismatch'""", (trace,)).fetchone()
                for _ in range(failures, 3):
                    if await _simulate(store, simulator, trace, session, ref, messages, _introduced(card, step), n):
                        break
                else:
                    export(store, folder, card, invalid=n)
                    return False
            if store.history(session)[-1][1] == "user":
                try:
                    _, error = await answer(store, session, ref, assistant, _quiet,
                                            papers=CardPapers(card, n), trace_id=trace)
                    if error:
                        raise RuntimeError(f"Обмен {n} не завершён ({error})")
                except (Exception, asyncio.CancelledError):
                    export(store, folder, card)
                    raise
            with db:
                db.execute("UPDATE exchanges SET done_ms=? WHERE n=?", (round(time.time()*1000), n))
            export(store, folder, card)
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("card", type=Path)
    args = parser.parse_args()
    card = read_card(args.card)
    os.environ["KNIT_STAGE"] = "t6-dialog"
    client = model_client()
    if not asyncio.run(run(card, Path("runs/pilot") / card["id"], simulator=client, assistant=client)):
        parser.error("Диалог непригоден, см. dialog.md")


if __name__ == "__main__":
    main()
