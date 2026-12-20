# SPDX-License-Identifier: AGPL-3.0-only
import re

STOP = set("кто что где это как или для про такие такой сколько почему какая какие они чем".split())


def terms(text):
    return set(re.findall(r"[^\W_]{3,}", text.casefold())) - STOP


def answer(memory, question, mode="baseline", limit=3):
    """baseline requires all terms, system ranks partial matches too."""
    if mode not in ("baseline", "system") or limit < 1:
        raise ValueError("invalid mode or limit")
    query = terms(question)
    hits = []
    for name, version, body in memory.current():
        for line, quote in enumerate(body.splitlines(), 1):
            overlap = query & terms(quote)
            if overlap and (mode == "system" or overlap == query):
                hits.append(dict(source=name, version=version, line=line,
                                 quote=quote, matches=len(overlap)))
    hits.sort(key=lambda hit: -hit["matches"])
    hits = hits[:limit]
    return dict(status="found" if hits else "insufficient_evidence",
                answer=hits[0]["quote"] if hits else "Недостаточно данных.",
                citations=hits)
