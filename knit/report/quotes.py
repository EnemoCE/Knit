# SPDX-License-Identifier: AGPL-3.0-only
"""Align a quotation while preserving raw Unicode offsets, including Markdown."""
from collections import Counter
from difflib import SequenceMatcher
import re

PUNCT = str.maketrans({**dict.fromkeys("«»“”„‟", '"'), **dict.fromkeys("‘’", "'"),
                       **dict.fromkeys("‐‑‒–—―", "-"), "ё": "е"})
TOKEN = re.compile(r"\s+|(?<!\w)[*_]{1,3}(?=\w)|(?<=\w)[*_]{1,3}(?!\w)|\x60+|.", re.S)
WORD = re.compile(r"\w+|[^\w\s]")


def normalized(text):
    chars, offsets = [], []
    for m in TOKEN.finditer(text):
        value = m[0]
        if value.isspace():
            if chars and chars[-1] != " ":
                chars.append(" ")
                offsets.append(m.start())
            continue
        if value.startswith("\x60") or value[0] in "*_" and (
                m.start() == 0 or m.end() == len(text) or
                not text[m.start()-1].isalnum() or not text[m.end()].isalnum()):
            continue
        for char in value.casefold().translate(PUNCT):
            chars.append(char)
            offsets.append(m.start())
    return "".join(chars).rstrip(), offsets


def _candidates(text, needle):
    # Align on uncommon intact tokens. Restrict changes to spelling within
    # words. Numbers, negation, punctuation and the token count must survive.
    words = WORD.findall(needle)
    spans = list(WORD.finditer(text))
    freq = Counter(m[0] for m in spans)
    anchors = sorted((i for i,w in enumerate(words) if len(w) >= 3 and freq[w]),
                     key=lambda i: freq[words[i]])[:5]
    starts = Counter(j-i for i in anchors for j,m in enumerate(spans)
                     if words[i] == m[0] and 0 <= j-i <= len(spans)-len(words))
    if not starts:
        starts[0] = 1
        if len(spans)>len(words):
            starts[len(spans)-len(words)] = 1
    for at, _ in starts.most_common(100):
        window = spans[at:at+len(words)]
        if not window:
            continue
        a, b = window[0].start(), window[-1].end()
        candidate = text[a:b]
        score = SequenceMatcher(None, needle, candidate, autojunk=False).ratio()
        changes = [(x,y[0]) for x,y in zip(words,window) if x != y[0]]
        safe = (len(starts) <= 100 and len(words) == len(window) and len(needle) >= 24 and len(changes) == 1
                and all(min(len(x), len(y)) >= 5 and x.isalpha() and y.isalpha()
                        and abs(len(x)-len(y)) <= 1 and SequenceMatcher(None,x,y).ratio() >= .80
                        and not (x.startswith("не") != y.startswith("не")) for x,y in changes))
        yield score, a, b, safe


def locate(text, quote, ref):
    if quote is None:
        return 0, len(text), "source"
    pos = text.find(quote)
    if pos >= 0:
        return pos, pos+len(quote), "exact"
    hay, offsets = normalized(text)
    target = normalized(quote)[0]
    start = hay.find(target) if target else -1
    if start >= 0 and hay.find(target, start+1) == -1:
        return offsets[start], offsets[start+len(target)-1]+1, "normalized"
    best = sorted(_candidates(hay, target), reverse=True)[:2] if 0 < len(target) <= 600 else []
    if best and start < 0:
        score, a, b, safe = best[0]
        if safe and score >= .97 and (len(best) == 1 or score > best[1][0]):
            return offsets[a], offsets[b-1]+1, "fuzzy"
    examples = [text[offsets[a]:offsets[b-1]+1][:240] for _,a,b,_ in best]
    hint = " Ближайшие фрагменты источника — " + " / ".join(examples) if examples else ""
    raise ValueError(f"Цитата q не найдена в источнике {ref} однозначно." + hint)
