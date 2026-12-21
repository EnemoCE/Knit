# SPDX-License-Identifier: AGPL-3.0-only
"""Optional bounded fact extraction after publication. Never writes the report."""
import asyncio
import json
from pathlib import Path
import re
import time
from uuid import uuid4

from knit.research import Book
from . import journal, ledger
from .editor import step
from .markup import _opening, escape_source
from .versions import Versions

PROMPTS = Path(__file__).with_name("prompts")
TOOLS = json.loads((PROMPTS / "facts-tools.json").read_text(encoding="utf-8"))


def _claims(report):
    for section in report.sections:
        for tag in re.finditer(r"<src\b", section.body):
            start, refs, quote = _opening(section.body, tag.end())
            block = section.body[start:section.body.index("</src>", start)].strip()
            for ref in refs:
                if ref.startswith("d"):
                    yield (block, ref, quote)


def blocks(store, version):
    """Unquoted article links do not authorize forwarding a whole paper."""
    previous = Versions(store).get(version.number-1) if version.number > 1 else None
    seen = set(_claims(previous.report)) if previous else set()
    for claim in _claims(version.report):
        if claim in seen:
            continue
        seen.add(claim)
        block, ref, quote = claim
        text = store.source(ref)[0]
        if not quote:
            if len(text.splitlines()) == 1 and len(text) <= 2000:
                quote = text
            elif block in text:
                quote = block
            else:
                continue
        try:
            _, _, index = ledger.locate(store, ref, quote)
        except ValueError:
            continue
        yield dict(block=block, ref=ref, quote=quote, paragraph=text.splitlines()[index-1])


def _tool(store, call, allowed, counts, ref, model, parent):
    start = time.monotonic()
    name, args = call["name"], call["args"]
    error = None
    info = dict(parent, started_ms=round(time.time()*1000), span_id=uuid4().hex,
                parent_id=parent["span_id"])
    try:
        if name == "find_facts":
            result = ledger.facts(store, args["subject"])
        elif name == "record_fact":
            pair = (args["ref"], args["quote"])
            if pair not in allowed:
                raise ValueError("Возьмите адрес и цитату из одного предложенного блока.")
            if counts.get(pair, 0) >= 3 * allowed[pair]:
                raise ValueError("На один блок можно записать не более трёх фактов.")
            result = ledger.record(store, **args)
            counts[pair] = counts.get(pair, 0) + 1
        else:
            raise ValueError("Неизвестный инструмент.")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        error = str(exc) if isinstance(exc, ValueError) else "Проверьте поля вызова."
        result = dict(error=error)
    output = journal.pack(result)
    with store.db:
        journal.insert(store.db, "tool_calls", book=store.book, user_ref=ref, name=name,
                       input=journal.pack(args), output=output, model=model, kind="tool",
                       elapsed_ms=round((time.monotonic()-start)*1000), cost_rub=0,
                       error=error, outcome="rejected" if error else "ok", tool_call_id=call["id"],
                       state_read=journal.pack(dict(source=args.get("ref"), subject=args.get("subject"))),
                       state_written=journal.pack(dict(fact=result.get("id"))), **info)
    return dict(role="tool", tool_call_id=call["id"], content=output), result


async def run(store, client, version, *, enabled=False, steps=8, seconds=180):
    if not enabled or not version:
        return dict(outcome="disabled", cost_rub=0)
    key = f"facts-v{version.number}"
    old = store.db.execute("""SELECT output FROM tool_calls WHERE book=? AND name='facts_run'
        AND tool_call_id=? AND outcome='ok'""", (store.book, key)).fetchone()
    if old:
        return json.loads(old[0])
    started = time.monotonic()
    parent = store.db.execute("""SELECT trace_id,span_id FROM model_calls
        WHERE book=? AND caller='editor' AND parent_id=? ORDER BY rowid DESC LIMIT 1""",
        (store.book, version.operation)).fetchone()
    trace, origin = parent or (uuid4().hex, version.operation)
    ref = next((r for r in version.triggers if r.startswith("s")), None)
    messages = [dict(role="system", content=(PROMPTS / "facts.md").read_text(encoding="utf-8"))]
    meta = journal.metadata(trace, messages, temperature=client.temperature,
                            max_tokens=(client.extra_body or {}).get("max_tokens"),
                            started_ms=round(time.time()*1000), parent_id=origin)
    before, rejected, recorded, counts = [], [], set(), {}
    status, summary, count, error = "ok", "", 0, None
    try:
        before = ledger.notices(store)
        selected = list(blocks(store, version))
        if selected:
            if ref is None:
                ref = store.db.execute("SELECT message FROM chat_documents WHERE book=? AND num=?",
                                       (store.book, selected[0]["ref"][1:])).fetchone()[0]
            subjects = Book(store.memory).subjects()
            messages.append(dict(role="user", content=escape_source(journal.pack(
                dict(subjects=subjects, blocks=selected)))))
            allowed = {}
            for entry in selected:
                pair = entry["ref"], entry["quote"]
                allowed[pair] = allowed.get(pair, 0) + 1
            state = dict(version=version.number, sources=sorted({b["ref"] for b in selected}))
            async with asyncio.timeout(seconds):
                for count in range(1, steps+1):
                    info = dict(meta, started_ms=round(time.time()*1000), parent_id=meta["span_id"],
                                span_id=uuid4().hex)
                    text, calls, model = await step(store, client, messages, info, state, ref,
                                                   tools=TOOLS, caller="facts")
                    if not calls:
                        summary = text
                        break
                    messages.append(dict(role="assistant", content=text, tool_calls=[
                        dict(type="function", id=c["id"], function=dict(
                            name=c["name"], arguments=journal.pack(c["args"]))) for c in calls]))
                    for call in calls:
                        reply, result = _tool(store, call, allowed, counts, ref, model, info)
                        messages.append(reply)
                        if "error" in result:
                            rejected.append(result["error"])
                        elif "id" in result:
                            recorded.add(result["id"])
                else:
                    status = error = "budget"
    except TimeoutError:
        status = error = "timeout"
    except asyncio.CancelledError:
        status = error = "cancelled"
        raise
    except Exception as exc:
        error = type(exc).__name__
        status = "error"
    finally:
        cost = store.db.execute("""SELECT coalesce(sum(cost_rub),0) FROM model_calls
            WHERE book=? AND caller='facts' AND parent_id=?""", (store.book, meta["span_id"])).fetchone()[0]
        result = dict(outcome=status, steps=count, cost_rub=cost, recorded=sorted(recorded),
                      rejected=rejected, summary=summary, error=error)
        with store.db:
            journal.insert(store.db, "tool_calls", book=store.book, user_ref=ref, name="facts_run",
                           input=journal.pack(dict(version=version.number)), output=journal.pack(result),
                           model=client.model_name, kind="facts", elapsed_ms=round((time.monotonic()-started)*1000),
                           cost_rub=cost, error=error, outcome=status, tool_call_id=key,
                           state_read=journal.pack(dict(before=before)),
                           state_written=journal.pack(dict(facts=sorted(recorded))), **meta)
    return result
