# SPDX-License-Identifier: AGPL-3.0-only
"""M3. Fixed, fictional review conversations for open-answer comparisons."""
import argparse
import asyncio
from contextlib import closing
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import time
from uuid import uuid4

from knit.report import editor, journal, llm, spend
from knit.report.chat import model_client
from knit.report.store import Store
from knit.report.versions import Versions
from .limits import INPUT_RATE, OUTPUT_RATE, OUTPUT, StopRun, spent, unknown_reserve
from .open_questions import validate

ROOT = Path(__file__).resolve().parents[1]
OUT = Path("runs/m3_cases")
DATA = ROOT / "eval/dialogs/m3"
NAMES = ("accumulation", "reversal", "dispute")
NOTES = (ROOT / "knit/report/prompts/notes.md").read_text(encoding="utf-8")


def cases(folder=OUT, *, data=DATA):
    result, ids = [], set()
    for name in NAMES:
        case = json.loads((data / (name + ".json")).read_text(encoding="utf-8"))
        if case["id"] != name or case["synthetic"] is not True:
            raise ValueError(name)
        messages = [(role, pair[role]) for pair in case["exchanges"] for role in ("user", "assistant")]
        sources = {f"s1.{i}": text for i, (_, text) in enumerate(messages, 1)}
        for question in case["questions"]:
            validate(question, sources)
            if question["id"] in ids:
                raise ValueError("duplicate id")
            ids.add(question["id"])
        case["sources"] = sources
        case["chat"] = "\n\n".join(f"[s1.{i} {'пользователь' if role == 'user' else 'ассистент'}]\n{text}"
                                    for i, (role, text) in enumerate(messages, 1))
        for field in ("notes", "report"):
            path = folder / name / (field + ".md")
            case[field] = path.read_text(encoding="utf-8") if path.exists() else ""
        result.append(case)
    return result


class Guarded:
    """One budget for all three notebooks, including simultaneous calls and resumes."""
    def __init__(self, client, db, maximum, *, ceiling=100):
        self.client, self.db = client, db
        self.model_name, self.temperature, self.extra_body = client.model_name, client.temperature, client.extra_body
        self.maximum = Decimal(str(maximum))
        self.held = Decimal(0)
        self.available = asyncio.Event()
        if not self.maximum.is_finite() or not 0 < self.maximum <= ceiling:
            raise ValueError(f"Лимит подготовки М3 не более {ceiling} ₽")
        if self.model_name != "mimo-v2.6-pro":
            raise ValueError("Тариф проверен только для mimo-v2.6-pro")

    async def astream(self, messages, **params):
        size = len(json.dumps([messages, params], ensure_ascii=False).encode())
        reserve = ((size+4096)*INPUT_RATE + int(self.extra_body.get("max_tokens", OUTPUT))*OUTPUT_RATE
                   + Decimal("0.10"))
        while self.held + spent(self.db) + unknown_reserve(self.db) + reserve > self.maximum:
            if not self.held:
                raise StopRun("Недостаточно бюджета М3 с учётом резерва.")
            self.available.clear()
            await self.available.wait()
        self.held += reserve
        try:
            async for chunk in self.client.astream(messages, **params):
                yield chunk
        finally:
            self.held -= reserve
            self.available.set()


async def append_notes(store, client, notes, pair, refs):
    messages = [dict(role="system", content=NOTES),
                dict(role="user", content=journal.pack(dict(notes=notes, exchange=pair)))]
    trace = hashlib.sha256(journal.pack([store.book, refs, messages, client.model_name]).encode()).hexdigest()
    cached = store.db.execute("SELECT response FROM model_calls WHERE trace_id=? AND outcome='ok'",
                              (trace,)).fetchone()
    if cached:
        return cached[0]
    if store.track_spend:
        spend.check()
    meta = journal.metadata(trace, messages, temperature=client.temperature,
                            max_tokens=client.extra_body["max_tokens"], started_ms=round(time.time()*1000))
    start = time.monotonic()
    text, usage, error, finish, first = "", {}, None, None, None
    try:
        async for part in client.astream(messages):
            usage.update(part.response_metadata.get("raw_usage") or {})
            finish = part.response_metadata.get("finish_reason") or finish
            if first is None and part.text:
                first = round((time.monotonic()-start)*1000)
            text += part.text
        if finish != "stop" or not text.strip():
            raise StopRun("Заметка не завершена")
        return text.strip()
    except (Exception, asyncio.CancelledError) as exc:
        error = type(exc).__name__
        raise
    finally:
        store.finish(1, refs[0], client.model_name, messages, text.strip(), usage,
                     round((time.monotonic()-start)*1000), error, caller="append-notes",
                     meta=meta, finish_reason=finish, ttft_ms=first, state_read=dict(sources=refs))


def report_text(version):
    # Reader gets the authored report only. Even citation q attributes can leak source text.
    import re
    parts = ["# " + version.report.title]
    for section in version.report.sections:
        body = re.sub(r'<src\b(?:[^">]|"[^"]*")*>|</src>', "", section.body)
        parts.append(f"## {section.title}\n{body.strip()}")
    return "\n\n".join(parts)+"\n"


async def replay(case, client, folder, *, reused_notes=()):
    name = case["id"]
    out = folder / name
    out.mkdir(parents=True, exist_ok=True)
    with closing(Store(folder / "journal.sqlite", name)) as s:
        if not s.sessions():
            s.new_session()
        editor.setup(s)
        versions = Versions(s)
        previous = s.history(1)
        if [(r,t) for r,_,t in previous] != list(case["sources"].items())[:len(previous)]:
            raise StopRun("Сценарий изменился с предыдущего запуска")
        notes = []
        for n, pair in enumerate(case["exchanges"], 1):
            refs = [f"s1.{2*n-1}", f"s1.{2*n}"]
            if len(previous) < 2*n-1:
                s.ask(1, pair["user"])
            if len(previous) < 2*n:
                s.local_reply(1, pair["assistant"])
            old = s.db.execute("""SELECT operation,outcome,version FROM editor_runs WHERE book=? AND triggers=?
                               ORDER BY rowid DESC LIMIT 1""", (name, journal.pack(refs))).fetchone()
            if n <= len(reused_notes):
                version = versions.get(n)
            elif not old or old[1] not in ("ok", "unchanged"):
                if len(previous) > 2*n:
                    raise StopRun("Редактор не должен видеть будущие обмены")
                await editor.edit(s, client, refs, uuid4().hex, seconds=1800, resume=old[0] if old else None)
                version = versions.get()
            else:
                version = versions.get(old[2]) if old[1] == "ok" else versions.get()
            if version:
                (out/f"report-{n}.md").write_text(report_text(version), encoding="utf-8")
            notes.append(reused_notes[n-1] if n <= len(reused_notes)
                         else await append_notes(s, client, notes, pair, refs))
            (out/f"notes-{n}.md").write_text("\n\n".join(notes)+"\n", encoding="utf-8")
            print(f"{name} · {n} · общий расход {spent(s.db):.3f} ₽", flush=True)
        if not version:
            raise StopRun("Редактор не создал ни одной версии")
        (out/"report.md").write_text(report_text(version), encoding="utf-8")
        (out/"notes.md").write_text("\n\n".join(notes)+"\n", encoding="utf-8")


async def generate(client, maximum, folder=OUT):
    with closing(Store(folder/"journal.sqlite", "m3")) as store:
        guarded = Guarded(client, store.db, maximum)
        results = await asyncio.gather(*(replay(c, guarded, folder) for c in cases(folder)),
                                       return_exceptions=True)
        print(f"М3 · расход {spent(store.db):.3f} ₽ · резерв {unknown_reserve(store.db):.3f} ₽")
        for result in results:
            if isinstance(result, BaseException):
                raise result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--max-rub", type=Decimal, default=Decimal(100))
    args = parser.parse_args()
    if not args.live:
        for case in cases():
            print(case["id"], len(case["exchanges"]), len(case["questions"]))
        return
    llm.load_env()
    os.environ["KNIT_STAGE"] = "pilot-m3"
    client = model_client()
    client.extra_body["provider"] = {"order": ["xiaomi", "deepinfra"], "allow_fallbacks": False}
    asyncio.run(generate(client, args.max_rub))


if __name__ == "__main__":
    main()
