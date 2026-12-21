# SPDX-License-Identifier: AGPL-3.0-only
"""Search providers and their per-exchange allowlist of found IDs and URLs."""
import asyncio
from collections.abc import Mapping
from itertools import zip_longest

from ..papers import QueryError
from .arxiv import Arxiv
from .europepmc import EuropePMC
from .openalex import OpenAlex
from .pages import check_remote, read_page
from .web import Web

FREE = {provider.name: provider for provider in (Arxiv, OpenAlex, EuropePMC)}


class Sources:
    def __init__(self, enabled=tuple(FREE), model=None, record=None):
        self.providers = {}
        self.urls = {}
        self.ids = {}
        if isinstance(enabled, Mapping):
            enabled = [key for key, selected in enabled.items() if selected is True]
        for name in enabled:
            provider = FREE[name]() if name in FREE else Web(model, record, None if name == "web" else name)
            self.providers[provider.name] = provider
        self.names = tuple(self.providers)

    async def search(self, query, source="any", limit=10, *, record=None):
        check_remote()
        names = self.names if source == "any" else (source,)
        if not names or (source != "any" and source not in self.providers):
            raise QueryError("Источник выключен или неизвестен.")
        if not isinstance(query, str) or not query.strip():
            raise QueryError("Пустой поисковый запрос.")
        limit = min(50, max(1, int(limit)))

        async def run(name):
            provider = self.providers[name]
            options = {"record": record} if isinstance(provider, Web) else {}
            return await provider.search(query, limit, **options)

        batches = await asyncio.gather(*(run(name) for name in names), return_exceptions=True)
        results = [b for b in batches if isinstance(b, list)]
        if not any(results):
            for batch in batches:
                if isinstance(batch, BaseException):
                    raise batch
        # Interleave, so the first database cannot displace the rest.
        hits = [h for row in zip_longest(*results) for h in row if h][:limit]
        for hit in hits:
            self.ids[hit["id"]] = self.providers[hit["source"]]
            self.urls[hit["url"]] = hit
        return hits

    async def open(self, id):
        check_remote()
        if id not in self.ids:
            raise QueryError("Используйте идентификатор из результатов поиска.")
        return await self.ids[id].open(id)

    async def open_page(self, url):
        check_remote()
        if url not in self.urls:
            raise QueryError("Открывать можно только адреса из результатов поиска.")
        hit = self.urls[url]
        provider = self.ids[hit["id"]]
        if isinstance(provider, Web):
            return await provider.open(hit["id"])
        # A landing page and the full article are different materials.
        page = await read_page(url)
        return dict(page, id="page:" + hit["id"], source=hit["source"],
                    authors="", year="", doi="", abstract="")
