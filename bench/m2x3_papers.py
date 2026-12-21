# SPDX-License-Identifier: AGPL-3.0-only
"""Real literature for M2×3, with explicit provenance and a resumable metadata cache."""
import asyncio
import json
import re
import time

import httpx

from knit.report.papers import EuropePMC
from knit.report.sources.openalex import OpenAlex
from .m1b import save


class Papers(EuropePMC):
    def __init__(self, folder):
        super().__init__()
        self.alternate = OpenAlex()
        self.path = folder/"paper-cache.json"
        self.paused_until = 0
        if self.path.is_file():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.hits.update(data["europepmc"])
            self.alternate.hits.update(data["openalex"])

    async def search_papers(self, query, limit=10):
        results = []
        if time.monotonic() >= self.paused_until:
            try:
                results = await asyncio.wait_for(super().search_papers(query,limit),timeout=10)
            except (TimeoutError,httpx.HTTPError):
                self.paused_until = time.monotonic()+120
        if results:
            source = "europepmc"
        else:
            source = "openalex"
            # OpenAlex search does not implement Europe PMC field selectors.
            terms = re.sub(r"\b(?:TITLE_ABS|TITLE|ABSTRACT|AUTH|JOURNAL):", "", query, flags=re.I)
            results = await self.alternate.search(terms,limit)
        save(self.path,dict(europepmc=self.hits,openalex=self.alternate.hits))
        return [dict(row,source=source) for row in results]

    async def open_paper(self, id):
        if id.startswith("openalex:"):
            return await self.alternate.open(id)
        return dict(await super().open_paper(id),source="europepmc")
