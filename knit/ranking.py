# SPDX-License-Identifier: AGPL-3.0-only
"""BM25 line ranking for pilot task 02 (wired in later)."""
import math
import re

K1 = 1.5
B = 0.75
_TOKEN = re.compile(r"[^\W_]+")


def tokenize(text):
    """Unicode casefold word tokens; underscores are not word chars here."""
    return _TOKEN.findall(text.casefold())


def rank(question, lines):
    """Return 0-based indices of lines with at least one query match.

    BM25 with k1=1.5, b=0.75 over casefolded Unicode tokens. Scores are
    sorted descending; ties keep the input order (stable). Repeated query
    terms count with multiplicity. Empty question, empty lines, or no
    overlap all yield an empty list.
    """
    if not isinstance(question, str) or not isinstance(lines, (list, tuple)):
        raise TypeError("rank expects (str question, list lines)")
    query = tokenize(question)
    if not query:
        return []
    docs = [tokenize(line) for line in lines]
    lengths = [len(doc) for doc in docs]
    total = sum(lengths)
    avgdl = total / len(docs) if docs and total else 1.0
    df = {}
    for doc in docs:
        for term in set(doc):
            df[term] = df.get(term, 0) + 1
    n = len(docs)
    scored = []
    for index, doc in enumerate(docs):
        score = 0.0
        for term in query:
            tf = doc.count(term)
            if not tf:
                continue
            idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
            norm = 1 - B + B * len(doc) / avgdl
            score += idf * tf * (K1 + 1) / (tf + K1 * norm)
        if score > 0:
            scored.append((-score, index))
    scored.sort()
    return [index for _, index in scored]