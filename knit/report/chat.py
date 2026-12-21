# SPDX-License-Identifier: AGPL-3.0-only
"""Stream one exchange independently of the browser UI."""
import asyncio
import os
import time
from pathlib import Path

from langchain_openai import ChatOpenAI

from knit.report.llm import settings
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
                      stream_usage=True, extra_body={"max_tokens": 8192},
                      timeout=120, max_retries=0)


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


async def answer(store, session, user_ref, client, emit, *, replace_ref=None):
    messages = request(store, session, replace_ref=replace_ref)
    model = client.model_name
    started = time.monotonic()
    reply, usage, error, finish = "", {}, None, None
    try:
        async for part in client.astream(messages):
            meta = part.response_metadata
            usage.update(meta.get("raw_usage") or {})
            model = meta.get("model_name") or model
            finish = meta.get("finish_reason") or finish
            if part.text:
                reply += part.text
                await emit(part.text)
        if not reply.strip() or finish in ("length", "content_filter"):
            error = finish or "empty"
    except asyncio.CancelledError:
        error = "cancelled"
        raise
    except Exception as exc:
        # Provider exception text can contain credentials and request data.
        error = type(exc).__name__
    finally:
        elapsed = round((time.monotonic() - started) * 1000)
        ref = store.finish(session, user_ref, model, messages, reply, usage, elapsed, error,
                           replace_ref=replace_ref)
    return ref, error
