# SPDX-License-Identifier: AGPL-3.0-only
"""M1. Screen with two separate calls, then test the same keys on increasing context."""
import argparse
import asyncio
import hashlib
import json
import os
import re
import time
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from knit.report import journal, spend
from knit.report.chat import model_client
from knit.report.store import Store
from .calibrate import tokenizer
from .contexts import contexts, load_dialog, transcript, size
from .limits import Budget, StopRun, spent, unknown_reserve
from .questions import prepare, validate, decode_answers

PROMPTS = Path(__file__).resolve().parents[1] / "knit/report/prompts"
OUT = Path("results/report/pilot/m1")
RUN = Path("runs/pilot/m1")
METHODS = ["session", "full-chat", "articles", "articles-200k", "articles-400k"]


def prompt(name):
    return (PROMPTS / (name+".md")).read_text(encoding="utf-8").strip()


def parse(raw):
    cleaned = re.sub(r"^\x60{3}(?:json)?\s*|\s*\x60{3}$", "", raw.strip())
    return json.loads(cleaned)


class Pilot:
    def __init__(self, store, client, tok, limit):
        self.store, self.client, self.tok = store, client, tok
        self.budget = Budget(store.db, limit, tok)
        self.client.extra_body["provider"] = {"order": ["xiaomi", "deepinfra"], "allow_fallbacks": False}

    async def call(self, kind, key, messages, instruction, validate_output):
        encoded = journal.pack([self.client.model_name, self.client.temperature, messages])
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        trace = hashlib.sha256((key+digest).encode()).hexdigest()
        existing = self.store.db.execute("""
            SELECT response FROM model_calls WHERE trace_id=? AND outcome='ok' ORDER BY rowid DESC LIMIT 1
        """, (trace,)).fetchone()
        if existing:
            return validate_output(parse(existing[0])), trace
        for attempt in range(2):
            spend.check()
            self.budget(messages, {})
            print(f"{key} · попытка {attempt+1} · списано {spent(self.store.db)} ₽", flush=True)
            meta = journal.metadata(trace, messages, temperature=self.client.temperature,
                                    max_tokens=self.client.extra_body["max_tokens"],
                                    started_ms=round(time.time()*1000))
            meta["prompt_sha"] = hashlib.sha256(instruction.encode()).hexdigest()
            started = time.monotonic()
            text, usage, error, first, finish = "", {}, None, None, None
            try:
                async for part in self.client.astream(messages):
                    usage.update(part.response_metadata.get("raw_usage") or {})
                    finish = part.response_metadata.get("finish_reason") or finish
                    if part.text and first is None:
                        first = round(1000*(time.monotonic()-started))
                    text += part.text
                if finish != "stop" or not text:
                    error = finish or "empty"
                else:
                    value = validate_output(parse(text))
            except (KeyboardInterrupt, asyncio.CancelledError):
                error = "cancelled"
                raise
            except Exception as exc:
                error = type(exc).__name__
            finally:
                elapsed = round(1000*(time.monotonic()-started))
                self.store.finish(None, key, self.client.model_name, messages, text, usage, elapsed, error,
                                  caller=kind, meta=meta, finish_reason=finish, ttft_ms=first,
                                  state_read={"task": key, "request_sha": digest})
            if not error:
                return value, trace
            if attempt == 0:
                await asyncio.sleep(2)
        raise StopRun(f"{key} не завершён ({error})")

    async def examine(self, first, path):
        focus = ("Часть вопросов посвяти выводам, которые позднее уточнили в пределах этого фрагмента. "
                 "В качестве источников используй только адреса реплик из фрагмента.")
        system = prompt("examiner").replace("{count}", "20").replace("{focus}", focus)
        messages = [dict(role="system", content=system), dict(role="user", content=transcript(first))]
        def require_twenty(data):
            if len(data["questions"]) != 20:
                raise ValueError("count")
            return data["questions"]
        candidates, trace = await self.call("examiner", "exam", messages, system, require_twenty)
        accepted, discarded = [], []
        for i, q in enumerate(candidates, 1):
            try:
                accepted.append(validate(dict(q, id=f"q{i}"), first))
            except (ValueError, KeyError, TypeError, AttributeError):
                discarded.append(f"q{i}")
        if not accepted:
            raise StopRun("Нет вопросов с проверенными цитатами")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(questions=accepted, rejected=discarded, trace_id=trace),
                                  ensure_ascii=False, indent=2)+"\n", encoding="utf-8")

    async def read(self, method, context, questions, repeat):
        shown, mapping = prepare(questions, repeat)
        instruction = prompt("reader" if context else "reader-blind")
        messages = [dict(role="user", content=context)] if context else []
        messages.append(dict(role="user", content=instruction+"\n\n"+shown))
        answers, trace = await self.call("reader", f"{method}/{repeat}", messages, instruction,
                                         lambda data: decode_answers(data, mapping))
        return dict(method=method, repeat=repeat, trace=trace, answers=answers,
                    context_tokens=size(self.tok, context))


async def run(args):
    from .pilot_report import report
    os.environ["KNIT_STAGE"] = "pilot-m1"
    first, *_ = load_dialog(args.dialog)
    client = model_client()
    tok = tokenizer()
    OUT.mkdir(parents=True, exist_ok=True)
    with closing(Store(RUN/"journal.sqlite", "pilot-m1")) as store:
        pilot = Pilot(store, client, tok, args.max_rub)
        if not args.questions.exists():
            await pilot.examine(first, args.questions)
        dataset = json.loads(args.questions.read_text(encoding="utf-8"))
        items = dataset["questions"]
        for q in items:
            validate(dict(q, options={k:v for k,v in q["options"].items() if k != "E"}), first)
        controls = [await pilot.read("blind", "", items, 0),
                    await pilot.read("screen", transcript(first), items, 0)]
        selected = [q for q in items if controls[0]["answers"][q["id"]] != q["answer"]
                    and controls[1]["answers"][q["id"]] == q["answer"]]
        if not selected:
            raise StopRun("После отсева вопросов не осталось")
        results = []
        async for method, text in contexts(args.dialog, tok, RUN/"articles"):
            if method not in args.methods:
                continue
            for repeat in range(1, args.repeats+1):
                results.append(await pilot.read(method, text, selected, repeat))
                report(OUT, store.db, args.dialog, dataset, selected, controls, results)
            if set(args.methods) <= {r["method"] for r in results}:
                break
        print(f"М1 завершён. Списано {spent(store.db)} ₽, резерв {unknown_reserve(store.db):.2f} ₽.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dialog", type=Path, required=True)
    parser.add_argument("--questions", type=Path, default=OUT/"questions.json")
    parser.add_argument("--methods", nargs="+", choices=METHODS, default=METHODS)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--max-rub", type=Decimal, default=Decimal(300))
    args = parser.parse_args()
    if args.repeats < 1 or not args.max_rub.is_finite() or not 0 < args.max_rub <= 300:
        parser.error("Нужны положительное число повторов и предел не выше 300 ₽")
    try:
        asyncio.run(run(args))
    except (StopRun, spend.BudgetReached) as exc:
        data = spend.refresh()
        raise SystemExit(f"{exc}. Подтверждено в этой копии {data['total_rub']} ₽. "
                         f"Остаток по последнему ответу — {data['balance_rub']} ₽. "
                         "Повторите команду для продолжения.") from None


if __name__ == "__main__":
    main()
