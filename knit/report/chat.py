# SPDX-License-Identifier: AGPL-3.0-only
"""Stream one exchange independently of the browser UI."""
import asyncio
import json
import os
import time
from uuid import uuid4

from . import journal, spend
from pathlib import Path

from langchain_openai import ChatOpenAI

from knit.report.llm import settings
from knit.report.papers import TOOLS, execute
from knit.search import answer as search

PROMPT = Path(__file__).with_name("prompts").joinpath("chat.md").read_text(encoding="utf-8")


class TunnelChat(ChatOpenAI):
    # LangChain's standard UsageMetadata drops the provider's cost in rubles.
    # Check test_stream_and_usage first when upgrading langchain-openai.
    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class, base_generation_info):
        result = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info)
        if result and chunk.get("usage"):
            result.message.response_metadata["raw_usage"] = chunk["usage"]
        return result


def model_client():
    base, key = settings()
    return TunnelChat(base_url=base, api_key=key, model=os.environ["KNIT_MODEL"],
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
    result = search(store.memory, question, mode="system")
    lines = [f"**{result['status']}**"]
    for hit in result["citations"]:
        lines.append(f"`{hit['source']}@{hit['version']}` · строка {hit['line']}\n\n> {hit['quote']}")
    if not result["citations"]:
        lines.append(result["answer"])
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
    opened = 0
    if guard:
        # Resume the same billed turn without replaying successful model or tool calls.
        last = store.db.execute("""
            SELECT request,error FROM model_calls WHERE trace_id=? AND caller='chat'
            ORDER BY rowid DESC LIMIT 1
        """, (trace_id,)).fetchone()
        if last and last[1]:
            messages = json.loads(last[0])
            for data, in store.db.execute("SELECT output FROM tool_calls WHERE trace_id=?", (trace_id,)):
                remaining = max(0, remaining-1)
                item = json.loads(data)
                if isinstance(item, dict) and item.get("ref"):
                    opened += 1
                    read["sources"].append(item["ref"])
    while True:
        params = {"tools": TOOLS} if papers is not None else {}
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
                error = "budget"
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
                               replace_ref=replace_ref, ttft_ms=first, finish_reason=finish, meta=info, state_read=read,
                               tools=params.get("tools"))
        if error or not calls:
            return ref, error
        functions = [dict(type="function", id=c["id"], function=dict(
            name=c["name"], arguments=json.dumps(c["args"], ensure_ascii=False))) for c in calls]
        messages.append(dict(role="assistant", content=reply, tool_calls=functions))
        results = await asyncio.gather(*(execute(store, papers, user_ref, c, show, info, model)
                                         for c in calls[:remaining]))
        messages.extend(results)
        for c in calls[remaining:]:
            messages.append(dict(role="tool", tool_call_id=c["id"], content="Лимит вызовов исчерпан"))
        remaining = max(0, remaining - len(calls))
        for msg in results:
            item = json.loads(msg["content"])
            if isinstance(item, dict) and item.get("ref"):
                read["sources"].append(item["ref"])
                opened += 1
        # The provider may emit pseudo-XML if the tool schema changes part-way.
        # Report remaining capacity explicitly in the tool results.
        if results:
            status = f"Осталось вызовов: {remaining}. Статей открыто: {opened}. "
            if not remaining:
                status += "Инструменты недоступны. Дай итоговый ответ по собранным данным."
            elif not opened:
                status += "Открой релевантные статьи через open_paper по точным id из результатов."
            results[-1]["content"] += "\n\n" + status
