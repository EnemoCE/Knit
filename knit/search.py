# SPDX-License-Identifier: AGPL-3.0-only
import re

from .ranking import rank

STOP = set("кто что где это как или для про такие такой сколько почему какая какие они чем".split())

NUMERIC_WORDS = frozenset("""
ноль нуль один одна одно одни два две три четыре пять шесть семь восемь девять
десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать
семнадцать восемнадцать девятнадцать двадцать тридцать сорок пятьдесят шестьдесят
семьдесят восемьдесят девяносто сто двести триста четыреста пятьсот шестьсот
семьсот восемьсот девятьсот тысяча миллион миллиард полтора полторы
сколько столько несколько
""".split())

_DIGIT = re.compile(r"\d")
_WORD = re.compile(r"[^\W_]+")


def terms(text):
    return set(re.findall(r"[^\W_]{3,}", text.casefold())) - STOP


def _is_numeric(text):
    """True when text carries a digit or a numeric/quantity word."""
    return bool(_DIGIT.search(text)) or any(
        word in NUMERIC_WORDS for word in _WORD.findall(text.casefold()))


def answer(memory, question, mode="baseline", limit=3):
    """baseline requires all terms; system ranks partial matches with BM25."""
    if mode not in ("baseline", "system") or limit < 1:
        raise ValueError("invalid mode or limit")
    query = terms(question)
    hits = []
    if mode == "system":
        rows = [(name, version, line, quote)
                for name, version, body in memory.current()
                for line, quote in enumerate(body.splitlines(), 1)]
        for index in rank(question, [quote for _, _, _, quote in rows]):
            name, version, line, quote = rows[index]
            words = terms(quote)
            if not query & words:
                continue
            if "сколько" in _WORD.findall(question.casefold()):
                numbers = NUMERIC_WORDS - {"сколько", "столько", "несколько"}
                if not (words & numbers or re.search(r"(?<![\w-])\d+(?![\w-])", quote)):
                    continue
                roots = {w[:4] for w in words if len(w) >= 5}
                if any(len(w) < 5 or w[:4] not in roots for w in query - words):
                    continue
            hits.append(dict(source=name, version=version, line=line,
                             quote=quote, matches=len(query & terms(quote))))
    else:
        for name, version, body in memory.current():
            for line, quote in enumerate(body.splitlines(), 1):
                overlap = query & terms(quote)
                if overlap and overlap == query:
                    hits.append(dict(source=name, version=version, line=line,
                                     quote=quote, matches=len(overlap)))
        hits.sort(key=lambda hit: -hit["matches"])
    hits = hits[:limit]
    if _is_numeric(question) and not any(_is_numeric(hit["quote"]) for hit in hits):
        hits = []
    return dict(status="found" if hits else "insufficient_evidence",
                answer=hits[0]["quote"] if hits else "Недостаточно данных.",
                citations=hits)