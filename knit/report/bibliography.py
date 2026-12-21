# SPDX-License-Identifier: AGPL-3.0-only
"""Fill missing publication metadata without sending chat text or altering sources."""
import asyncio
import logging
import re
from contextlib import closing

from .papers import EuropePMC
from .store import Store


def heading(meta):
    if not meta.get("title"):
        return meta["name"]
    authors = meta.get("authors","").rstrip(". ")
    year = meta.get("year")
    lead = f"{authors} ({year})" if year else authors
    return " ".join(part.strip().rstrip(".")+"." for part in
                    (lead,meta["title"],meta.get("journal")) if part and part.strip())


async def backfill(store, client=None):
    client = client or EuropePMC()
    keys = [k for k, in store.db.execute("""
        SELECT paper_id FROM chat_papers WHERE book=? AND
        (authors IS NULL OR year IS NULL OR journal IS NULL OR doi IS NULL OR abstract IS NULL)
        """,(store.book,)) if re.fullmatch(r"[A-Z]{2,6}:[A-Za-z0-9_-]+",k)]
    updated = 0
    for start in range(0,len(keys),15):
        batch = keys[start:start+15]
        query = " OR ".join(f'(SRC:{src} AND EXT_ID:"{num}")'
                            for src,num in (k.split(":") for k in batch))
        try:
            await client.search_papers(query,limit=len(batch))
        except Exception as exc:
            logging.getLogger(__name__).warning("Europe PMC · %s",type(exc).__name__)
            continue
        with store.db:
            for key in batch:
                if key in client.hits:
                    store.update_citation(client.hits[key])
                    updated += 1
    return updated, len(keys)


async def refresh():
    with closing(Store()) as store:
        return await backfill(store)


if __name__ == "__main__":
    print(asyncio.run(refresh()))
