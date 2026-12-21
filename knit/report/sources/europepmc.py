# SPDX-License-Identifier: AGPL-3.0-only
"""Share T7 caching and identifiers, including previously saved papers."""
from ..papers import EuropePMC as Base
from .pages import check_remote


class EuropePMC(Base):
    name = "europepmc"

    async def search(self, query, limit=10):
        check_remote()
        return [dict(hit, source=self.name) for hit in await self.search_papers(query, limit)]

    async def open(self, id):
        check_remote()
        return dict(await self.open_paper(id), source=self.name)
