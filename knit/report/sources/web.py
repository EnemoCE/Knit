# SPDX-License-Identifier: AGPL-3.0-only
"""Only structured provider citations become eligible for page downloads."""
import asyncio
import hashlib
import os
from pathlib import Path
import re
import time

import httpx

from .. import journal, llm, spend
from ..papers import QueryError, failure, summary
from .pages import check_remote, read_page, target

PROMPT = (Path(__file__).parents[1] / "prompts/web.md").read_text(encoding="utf-8")


def domain_name(value):
    try:
        name = value.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise QueryError("Некорректный домен.") from None
    if len(name) > 253 or not re.fullmatch(
            r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]", name):
        raise QueryError("Укажите домен сайта без схемы и пути.")
    target("https://" + name)
    return name


class Web:
    def __init__(self, model=None, record=None, domain=None):
        self.model, self.record = model, record
        self.domain = domain_name(domain) if domain is not None else None
        self.name = self.domain or "web"
        self.hits = {}

    async def search(self, query, limit=10, *, record=None):
        check_remote()
        base, key = llm.settings()
        limit = min(10, max(1, int(limit)))
        params = dict(engine="exa", max_uses=1, max_results=limit, max_total_results=limit)
        if self.domain:
            params["allowed_domains"] = [self.domain]
        tools = [{"type": "aitunnel:web_search", "parameters": params}]
        messages = [dict(role="system", content=PROMPT), dict(role="user", content=query)]
        model = self.model or os.environ["KNIT_MODEL"]
        spend.check()
        started = time.monotonic()
        event = dict(source=self.name, query=query, model=model, tools=tools, messages=messages,
                     started_ms=round(time.time()*1000), usage={}, response="", error=None)
        try:
            async with asyncio.timeout(120), httpx.AsyncClient(timeout=120, trust_env=False) as client:
                response = await client.post(base + "/chat/completions",
                                             headers={"Authorization": "Bearer " + key},
                                             json=dict(model=model, messages=messages, tools=tools))
                response.raise_for_status()
                result = response.json()
            event.update(usage=result.get("usage") or {}, model=result.get("model") or model)
            message = result["choices"][0]["message"]
            event["response"] = journal.pack(message)
            hits = {}
            for annotation in message.get("annotations") or []:
                citation = annotation.get("url_citation") or {}
                url = citation.get("url")
                try:
                    host = target(url, self.domain).host
                except QueryError:
                    continue
                key_id = self.name + ":" + hashlib.sha256(url.encode()).hexdigest()[:20]
                hits[key_id] = dict(id=key_id, url=url, source=self.name, journal=host,
                                    title=citation.get("title") or url, authors="", year="", doi="",
                                    abstract=citation.get("content") or "", full=False)
                if len(hits) >= limit:
                    break
            self.hits.update(hits)
            return [summary(hit) for hit in hits.values()]
        except (Exception, asyncio.CancelledError) as exc:
            event["error"] = failure(exc)
            raise
        finally:
            event["elapsed_ms"] = round((time.monotonic()-started)*1000)
            callback = record or self.record
            if callback:
                callback(event)

    async def open(self, id):
        check_remote()
        hit = self.hits[id]
        return {**hit, **await read_page(hit["url"], self.domain)}
