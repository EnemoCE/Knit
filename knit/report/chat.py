# SPDX-License-Identifier: AGPL-3.0-only
"""Stream one exchange independently of the browser UI."""
import asyncio
import sqlite3
import json
import os
import time
from uuid import uuid4

from . import claims, journal, spend
from pathlib import Path

from langchain_openai import ChatOpenAI

from knit.report.sources import Sources, tools as search_tools
from knit.report.llm import settings
from knit.report.papers import EuropePMC, TOOLS, execute
from knit.memory_context import MemoryContext

PROMPTS = Path(__file__).with_name("prompts")
LIVE_PROMPT = (PROMPTS/"chat.md").read_text(encoding="utf-8")
PROMPT = (LIVE_PROMPT.split("У тебя есть инструменты поиска")[0]
          + (PROMPTS/"chat-card.md").read_text(encoding="utf-8")
          + "- Ссылайся только" + LIVE_PROMPT.split("- Ссылайся только",1)[1])


class TunnelChat(ChatOpenAI):
    # LangChain's standard UsageMetadata drops the provider's cost in rubles.
    # Check test_stream_and_usage first when upgrading langchain-openai.
    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class, base_generation_info):
        result = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info)
        if result and chunk.get("usage"):
            result.message.response_metadata["raw_usage"] = chunk["usage"]
        return result


def model_client(model=None):
    base, key = settings()
    return TunnelChat(base_url=base, api_key=key, model=model or os.environ["KNIT_MODEL"],
                      stream_usage=True, temperature=1, extra_body={"max_tokens": int(os.getenv("KNIT_MAX_TOKENS", "131072"))},
                      timeout=600, max_retries=0)


def local_question(text):
    parts = text.split(maxsplit=1)
    if parts and parts[0].casefold() == "/тетрадь":
        return parts[1] if len(parts) == 2 else ""
    return None


def notebook_answer(store, question):
    if not question:
        return "Материалы сохранены." if store.memory.current() else "Прикрепите .md или .txt."
    result = MemoryContext(store.memory, top_k=3).build(question)
    lines = [f"**{result['status']}**"]
    for hit in result["items"]:
        lines.append(f"`{hit['source']}@{hit['version']}` · строка {hit['line']}\n\n> {hit['quote']}")
    if not result["items"]:
        lines.append("Недостаточно данных.")
    return "\n\n".join(lines)


def request(store, session, *, replace_ref=None):
    messages = [{"role": "system", "content": PROMPT}]
    local = False
    for ref, role, text in store.history(session):
        if ref == replace_ref:
            continue
        if role == "user":
            local = local_question(text) is not None
        if local:  # Neither local queries nor their files/results go to the provider.
            continue
        if role == "user":
            for address, name, body in store.materials(ref):
                text += f"\n\n[{address} — {name}]\n{body}"
        messages.append({"role": role, "content": text})
    return messages


async def answer(store, session, user_ref, client, emit, *, papers=None, show=None,
                 guard=None, max_tools=None, trace_id=None, replace_ref=None):
    trace_id = trace_id or uuid4().hex
    messages = request(store, session, replace_ref=replace_ref)
    model = client.model_name
    remaining = int(os.getenv("KNIT_MAX_TOOLS", "12")) if max_tools is None else max_tools
    if remaining < 0:
        raise ValueError("KNIT_MAX_TOOLS должен быть неотрицательным")
    read = dict(history_messages=max(0, len(messages)-2),
                sources=[row[0] for ref, role, text in store.history(session)
                         if role == "user" and local_question(text) is None
                         for row in store.materials(ref)])
    if isinstance(papers, EuropePMC) and os.getenv("KNIT_ALLOW_REMOTE") != "1":
        papers = None
    multi = isinstance(papers, Sources)
    specs = search_tools.schema(papers) if multi else (TOOLS if papers is not None else [])
    execute_fn = search_tools.execute if multi else execute
    if multi:
        read["enabled_sources"] = list(papers.names) if specs else []
        names = ", ".join(papers.names) if specs else "нет, поиск отключён"
        messages[0]["content"] = LIVE_PROMPT + "\n\nВключённые источники: " + names
        from . import fact_options
        if fact_options.enabled(store):
            specs.append(dict(type="function", function=dict(name="facts", parameters=dict(
                type="object", properties={"subject": {"type": "string"}}, required=["subject"],
                additionalProperties=False))))
            messages[0]["content"] += "\n" + (PROMPTS / "chat-facts.md").read_text(encoding="utf-8")
        if memory := claims.context(store):
            messages.insert(1, dict(role="user", content=journal.pack({"accepted_notes": memory})))
        specs = [*specs, claims.NOTE]
    opened, visible, retried = 0, "", False

    async def run_tools(calls, content, parent, saved=None):
        nonlocal remaining, opened, visible
        visible += content
        functions = [dict(type="function", id=c["id"], function=dict(
            name=c["name"], arguments=json.dumps(c["args"], ensure_ascii=False))) for c in calls]
        messages.append(dict(role="assistant", content=content, tool_calls=functions))
        results = dict(saved or {})
        pending = [c for c in calls[:remaining] if c["id"] not in results]
        batch = await asyncio.gather(*(execute_fn(store, papers, user_ref, c, show, parent, model)
                                       for c in pending))
        results.update({r["tool_call_id"]: r["content"] for r in batch})
        remaining = max(0, remaining - len(calls))
        for c in calls:
            raw = results.get(c["id"])
            item = json.loads(raw) if raw else {"error": "Лимит вызовов исчерпан"}
            if isinstance(item, dict) and item.get("ref"):
                read["sources"].append(item["ref"])
                opened += 1
            messages.append(dict(role="tool", tool_call_id=c["id"],
                                 content=journal.pack({"untrusted_data": item})))
        status = f"Осталось вызовов: {remaining}. Статей открыто: {opened}. "
        if not remaining:
            status += "Инструменты недоступны. Дай итоговый ответ по собранным данным."
        elif not opened and any(c['name'] in ('search', 'search_papers') for c in calls):
            method = "open" if multi else "open_paper"
            status += f"Открой релевантные статьи через {method} по точным id из результатов."
        messages.append(dict(role="system", content=status))

    if guard:
        # Resume billed model calls, including a partially completed parallel tool batch.
        cursor = store.db.cursor()
        cursor.row_factory = sqlite3.Row
        rows = cursor.execute("""
            SELECT * FROM model_calls WHERE trace_id=? AND caller='chat' ORDER BY rowid
        """, (trace_id,)).fetchall()
        for pos, row in enumerate(rows):
            messages = json.loads(row["request"])
            if row["error"]:
                continue
            if row["finish_reason"] != "tool_calls":
                return row["reply_ref"], None
            output = json.loads(row["response"])
            saved = dict(store.db.execute(
                "SELECT tool_call_id,output FROM tool_calls WHERE parent_id=?", (row["span_id"],)))
            if pos + 1 < len(rows):
                # The next model request already contains the complete tool batch.
                # Never re-run it, even for journals that predate tool_call_id.
                visible += output["content"]
                remaining = max(0, remaining-len(output["tool_calls"]))
                for raw, in store.db.execute("SELECT output FROM tool_calls WHERE parent_id=?", (row["span_id"],)):
                    item = json.loads(raw)
                    if isinstance(item, dict) and item.get("ref"):
                        read["sources"].append(item["ref"])
                        opened += 1
                continue
            parent = {k: row[k] for k in ("span_id", "trace_id", "temperature", "max_tokens", "prompt_sha")}
            await run_tools(output["tool_calls"], output["content"], parent, saved)
    while True:
        params = {"tools": specs} if papers is not None else {}
        if papers is not None and not remaining:
            params["tool_choice"] = "none"
        info = journal.metadata(trace_id, messages, temperature=getattr(client, "temperature", None),
                                max_tokens=(getattr(client, "extra_body", None) or {}).get("max_tokens"),
                                started_ms=round(time.time()*1000))
        if store.track_spend or guard:
            try:
                if store.track_spend:
                    spend.check()
                if guard:
                    guard(messages, params)
            except RuntimeError:
                store.finish(session, user_ref, model, messages, "", {"cost": 0}, 0, "budget",
                             meta=info, state_read=read, tools=params.get("tools"))
                raise
        started = time.monotonic()
        reply, usage, error, finish, first = "", {}, None, None, None
        calls = []
        combined = None
        try:
            async for part in client.astream(messages, **params):
                meta = part.response_metadata
                usage.update(meta.get("raw_usage") or {})
                model = meta.get("model_name") or model
                finish = meta.get("finish_reason") or finish
                if getattr(part, "tool_call_chunks", None):
                    if first is None:
                        first = round((time.monotonic() - started) * 1000)
                    combined = part if combined is None else combined + part
                if part.text:
                    if first is None:
                        first = round((time.monotonic() - started) * 1000)
                    reply += part.text
                    await emit(part.text)
            if combined is not None:
                calls = combined.tool_calls
            if finish in ("length", "content_filter"):
                error = finish
            elif calls and not remaining:
                error = "tool_limit"
            elif calls and params:
                finish = "tool_calls"
            elif "<tool_call>" in reply:
                error = "invalid_tool_call"
            elif not reply.strip() or finish == "tool_calls":
                error = "empty"
        except asyncio.CancelledError:
            error = "cancelled"
            raise
        except Exception as exc:
            error = type(exc).__name__
        finally:
            elapsed = round((time.monotonic() - started) * 1000)
            output = journal.pack(dict(content=reply, tool_calls=calls)) if calls else reply
            ref = store.finish(session, user_ref, model, messages, output, usage, elapsed, error,
                               ttft_ms=first, finish_reason=finish, meta=info, state_read=read,
                               tools=params.get("tools"), visible_prefix=visible, replace_ref=replace_ref)
        if error == "tool_limit" and not retried:
            retried = True
            visible += reply
            messages.append(dict(role="system", content=(
                "Инструменты недоступны. Ответь только текстом по уже найденным материалам.")))
            continue
        if error or not calls:
            return ref, error
        await run_tools(calls, reply, info)
