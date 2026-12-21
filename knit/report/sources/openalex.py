# SPDX-License-Identifier: AGPL-3.0-only
"""OpenAlex metadata, abstracts in original order and open access links."""
import httpx

from ..papers import QueryError, summary
from .pages import check_remote, fetch, target


class OpenAlex:
    name = "openalex"

    def __init__(self):
        self.hits = {}

    async def search(self, query, limit=10):
        limit = min(50, max(1, int(limit)))
        endpoint = httpx.URL("https://api.openalex.org/works", params={"search": query, "per_page": limit})
        _, response = await fetch(str(endpoint), "openalex.org")
        hits = []
        for work in response.json()["results"][:limit]:
            identifier = work["id"].rstrip("/").rsplit("/", 1)[-1]
            key = "openalex:" + identifier
            oa = work.get("open_access") or {}
            location = work.get("primary_location") or {}
            words = work.get("abstract_inverted_index") or {}
            abstract = " ".join(w for _, w in sorted((p, w) for w, positions in words.items() for p in positions))
            authors = ", ".join(a["author"]["display_name"] for a in work.get("authorships", [])
                                if (a.get("author") or {}).get("display_name"))
            url = oa.get("oa_url") or location.get("landing_page_url") or work["id"]
            try:
                target(url)
            except QueryError:
                continue
            paper = dict(id=key, source=self.name, title=work.get("title") or identifier,
                         authors=authors, year=work.get("publication_year"),
                         journal=(location.get("source") or {}).get("display_name") or "",
                         doi=(work.get("doi") or "").removeprefix("https://doi.org/"),
                         abstract=abstract, full=False, url=url)
            self.hits[key] = paper
            hits.append(summary(paper))
        return hits

    async def open(self, id):
        check_remote()
        return self.hits[id].copy()
