# SPDX-License-Identifier: AGPL-3.0-only
"""Stream one exchange independently of the browser UI."""
import asyncio
import os
import time
from pathlib import Path

from langchain_openai import ChatOpenAI

from knit.report.llm import _settings

PROMPT = Path(__file__).with_name("prompts").joinpath("chat.md").read_text(encoding="utf-8")


class TunnelChat(ChatOpenAI):
    # LangChain's standard UsageMetadata drops the provider's cost in rubles.
    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class, base_generation_info):
        result = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info)
        if result and chunk.get("usage"):
            result.message.response_metadata["raw_usage"] = chunk["usage"]
        return result


def model_client():
    base, key = _settings()
    return TunnelChat(base_url=base, api_key=key, model=os.environ["KNIT_MODEL"],
                      stream_usage=True, extra_body={"max_tokens": 8192},
                      timeout=120, max_retries=0)


def request(store, session):
    messages = [{"role": "system", "content": PROMPT}]
    for ref, role, text in store.history(session):
        if role == "user":
            for address, name, body in store.materials(ref):
                text += f"\n\n[{address} — {name}]\n{body}"
        messages.append({"role": role, "content": text})
    return messages


async def answer(store, session, user_ref, client, emit):
    messages = request(store, session)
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
        ref = store.finish(session, user_ref, model, messages, reply, usage, elapsed, error)
    return ref, error
