# SPDX-License-Identifier: AGPL-3.0-only
"""Validate editor markup and render Markdown without interpreting arbitrary HTML."""
import hashlib
import html
import re
from dataclasses import dataclass

ADDRESS = r"(?:s[1-9][0-9]*\.[1-9][0-9]*|d[1-9][0-9]*)"
TAG = re.compile(r"</?src\b", re.I)
ATTRIBUTE = re.compile(r'\s+(ref|q)\s*=\s*"([^"]*)"')


@dataclass(frozen=True)
class Fragment:
    ref: str
    offset: int
    length: int
    text: str
    checksum: str

    def link(self):
        label = self.ref.removeprefix("s").replace(".", "·")
        return f"[↗ {label}](#{self.ref}:{self.offset}:{self.length})"


def escape_source(text):
    return TAG.sub(lambda m: "&lt;" + m[0][1:], text)


def fragment(ref, text, quote=None):
    # Same Unicode offsets and UTF-8 checksum as evaluate.provenance.
    offset = 0 if quote is None else text.find(quote)
    if offset < 0:
        raise ValueError(f"Цитата q не найдена в источнике {ref}")
    part = text if quote is None else quote
    return Fragment(ref, offset, len(part), part, hashlib.sha256(text.encode()).hexdigest())


def _opening(body, pos):
    attrs = {}
    while match := ATTRIBUTE.match(body, pos):
        name, value = match.groups()
        if name in attrs:
            raise ValueError(f"Повтор атрибута {name} в теге src")
        attrs[name] = html.unescape(value)
        pos = match.end()
    end = re.compile(r"\s*>").match(body, pos)
    if not end:
        raise ValueError("Неверный или незакрытый открывающий тег src")
    refs = attrs.get("ref", "").split()
    if not refs:
        raise ValueError("Укажите адрес источника в ref")
    quote = attrs.get("q")
    if quote is not None:
        if len(refs) != 1:
            raise ValueError("Цитата q допустима только для одного адреса")
        if not quote.strip():
            raise ValueError("Цитата q не может быть пустой")
    return end.end(), refs, quote


def parse(body, source):
    """Return human Markdown and fragments in link order. source is Store.source."""
    output, fragments = [], []
    pos = 0
    while tag := TAG.search(body, pos):
        output.append(body[pos:tag.start()])
        if tag[0] != "<src":
            raise ValueError("Лишний закрывающий или неверный тег src")
        start, refs, quote = _opening(body, tag.end())
        close = TAG.search(body, start)
        if not close:
            raise ValueError("Незакрытый тег src")
        if not body.startswith("</src>", close.start()):
            raise ValueError("Вложенный или неверный тег src")
        content = body[start:close.start()]
        if not any(ch.isalnum() for ch in content):
            raise ValueError("Пустой тег src или только знаки препинания")
        links = []
        for ref in refs:
            if not re.fullmatch(ADDRESS, ref):
                raise ValueError(f"Неверный адрес источника {ref}")
            text, _ = source(ref)
            item = fragment(ref, text, quote)
            fragments.append(item)
            links.append(item.link())
        block = "\n" in content or content.lstrip().startswith("|")
        output.append(content.rstrip() + ("\n\n" if block else " ") + " ".join(links))
        pos = close.start() + len("</src>")
    output.append(body[pos:])
    return "".join(output), tuple(fragments)
