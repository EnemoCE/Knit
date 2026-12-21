# SPDX-License-Identifier: AGPL-3.0-only
"""arXiv Atom search with HTML full text where available."""
import asyncio
import re
import time
from xml.etree import ElementTree

import httpx

from ..papers import QueryError, failure, summary
from .pages import check_remote, fetch, read_page

_lock = asyncio.Lock()
_last = 0


class Arxiv:
    name = "arxiv"

    def __init__(self):
        self.hits = {}

    async def search(self, query, limit=10):
        global _last
        check_remote()
        limit = min(50, max(1, int(limit)))
        endpoint = httpx.URL("https://export.arxiv.org/api/query",
                             params=dict(search_query=query, max_results=limit))
        # arXiv asks applications to serialize API requests and space them out.
        async with _lock:
            await asyncio.sleep(max(0, _last + 3 - time.monotonic()))
            _last = time.monotonic()
            _, response = await fetch(str(endpoint), "arxiv.org")
        hits = []
        for entry in ElementTree.fromstring(response.content).findall("{*}entry")[:limit]:
            key = entry.findtext("{*}id", "").split("/abs/")[-1]
            if not re.fullmatch(r"(?:\d{4}\.\d{4,5}|[A-Za-z.-]+/\d{7})(?:v\d+)?", key):
                continue
            title = " ".join(entry.findtext("{*}title", "").split())
            authors = ", ".join(a.text for a in entry.findall("{*}author/{*}name") if a.text)
            identifier = "arxiv:" + key
            paper = dict(id=identifier, source=self.name, title=title, authors=authors,
                         year=entry.findtext("{*}published", "")[:4], journal="arXiv",
                         doi=entry.findtext("{*}doi", ""), url="https://arxiv.org/abs/" + key,
                         abstract=" ".join(entry.findtext("{*}summary", "").split()), full=False)
            self.hits[identifier] = paper
            hits.append(summary(paper))
        return hits

    async def open(self, id):
        check_remote()
        paper = self.hits[id].copy()
        try:
            page = await read_page(paper["url"].replace("/abs/", "/html/"), "arxiv.org")
            if "/html/" not in page["url"]:
                raise QueryError("Нет HTML-версии.")
            paper.update(body=page["body"], full=True)
        except (httpx.HTTPError, QueryError, OSError) as exc:
            paper["warning"] = failure(exc)
        return paper
