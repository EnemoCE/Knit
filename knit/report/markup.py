# SPDX-License-Identifier: AGPL-3.0-only
"""Validate editor markup and render Markdown without interpreting arbitrary HTML."""
from datetime import datetime, timezone
from functools import cache
import hashlib
import html
import re
from dataclasses import dataclass, field
from .quotes import locate
from urllib.parse import quote as urlquote, urlsplit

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
    match: str = field(default="exact", compare=False)

    @property
    def quote_checksum(self):
        return hashlib.sha256(self.text.encode()).hexdigest()

    def anchor(self):
        return f"{self.ref}:{self.offset}:{self.length}"


def reader_text(text, source=None):
    """Hide legacy editor addresses without changing stored offsets or the source."""
    def substitute(match):
        ref = match[1]
        if source and ref.startswith("d"):
            try:
                _, exchange = source(ref)
            except (KeyError, ValueError):
                pass
            else:
                meta = getattr(exchange, "metadata", {})
                name = meta.get("authors") or meta.get("title") or meta.get("name")
                if name:
                    if meta.get("authors") and "," in name:
                        first = name.split(",",1)[0].strip()
                        name = re.sub(r"\s+[A-Z]{1,5}\.?$", "", first) + " и др."
                    year = f" ({meta['year']})" if meta.get("year") else ""
                    return reader_text(name + year)
        return "материал" if ref.startswith("d") else "сообщение"

    text = re.sub(r"\[sec-\d+\][ \t]*", "", text)
    text = re.sub(rf"[ \t]*[\[(](?:{ADDRESS}[,; ]*)+[\])]", "", text)
    text = re.sub(rf"\b({ADDRESS})\b(?::\d+:\d+)?", substitute, text)
    return re.sub(r"\b(отч[её]т[аеуы]?|материал[аеуы]?|стать[яеию]|источник[аеуы]?) материал\b",
                  r"\1", text, flags=re.I)


def http_url(value):
    """Only explicit web URLs may be linked from bibliographic or report text."""
    try:
        url = urlsplit(value)
        if url.scheme in ("https", "http") and url.hostname:
            return urlquote(value, safe=":/?#%&=+@,;~")
    except ValueError:
        pass
    return ""


def local_time(created):
    time = datetime.fromisoformat(created)
    if time.tzinfo is None:  # SQLite CURRENT_TIMESTAMP is UTC.
        time = time.replace(tzinfo=timezone.utc)
    return time.astimezone()


def _plain(text):
    return re.sub(r"([\\\[\]*_\x60])", r"\\\1", html.escape(text, quote=False))


class Citations:
    """One numbering per rendered snapshot, shared across sections and export formats."""
    def __init__(self, source, *, for_html=False):
        self.source = cache(source)
        self.for_html = for_html
        self.papers, self.messages, self.quotes, self.links = {}, {}, {}, {}

    def text(self, text):
        return reader_text(text, self.source)

    def markdown_text(self, text):
        # The Markdown export may be opened in an editor that accepts raw HTML.
        text = self.text(text).replace("<", "&lt;")
        return re.sub(r"(?i)\]\(\s*(?:javascript|vbscript|data|file):[^)]*\)", "]", text)

    def link(self, item, quote):
        paper = item.ref.startswith("d")
        group = self.papers if paper else self.messages
        number = group.setdefault(item.ref, len(group) + 1)
        target = f"paper-{number}" if paper else f"message-{number}"
        label = f"[{number}]" if paper else "↗"
        if self.for_html:
            # Distinct occurrences may refer to different excerpts of the same paper.
            index = len(self.links) + 1
            if paper and quote:
                self.quotes.setdefault(item.ref, []).append((index, self.text(quote)))
            key = f"cite-{index}"
            self.links["#" + key] = (item, target, key, index if quote and paper else None)
            target = key
        return f"[{label}](#{target})"

    def paper(self, ref):
        _, exchange = self.source(ref)
        meta = getattr(exchange, "metadata", {})

        def field(key):
            return reader_text(str(meta.get(key) or "").strip())

        authors, year = field("authors"), field("year")
        prefix = " ".join(x for x in (authors, f"({year})" if year else "") if x)
        title = field("title") or field("name") or "Материал"
        journal = field("journal").rstrip(".")
        if field("accessed"):
            journal += f" (дата обращения {field('accessed')})"
        doi = str(meta.get("doi") or "").strip()
        doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi, flags=re.I)
        url = "https://doi.org/" + doi if re.fullmatch(r"10\.\d+/\S+", doi) else meta.get("url")
        return (prefix.rstrip(".") + ". " if prefix else "", title, http_url(url or ""),
                ("" if title.endswith((".", "!", "?")) else ".") + (f" {journal}." if journal else ""))

    def message(self, ref):
        text, exchange = self.source(ref)
        meta = getattr(exchange, "metadata", {})
        role = meta.get("role") or next((r for address, r, _ in exchange if address == ref), None)
        who = {"user": "Вы", "assistant": "Ассистент"}.get(role, "Сообщение")
        if meta.get("created"):
            date = local_time(meta["created"])
            months = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
            who += f", {date.day} {months[date.month-1]}, {date:%H:%M}"
        if role == "assistant" and getattr(exchange, "replaced_by", None):
            who += " · ответ заменён"
        if len(text) > 450:
            text = text[:400].rstrip() + "…"
        return who, self.text(text)

    def markdown(self):
        lines = []
        if self.papers:
            lines.append("## Литература")
            for ref, n in self.papers.items():
                before, title, url, after = self.paper(ref)
                link = f"[{_plain(title)}]({url})" if url else _plain(title)
                lines.append(f'<a id="paper-{n}"></a>[{n}] {_plain(before)}{link}{_plain(after)}')
        if self.messages:
            lines.append("## Из разговора")
            for ref, n in self.messages.items():
                who, text = self.message(ref)
                lines.append(f'<a id="message-{n}"></a>**{_plain(who)}** — {_plain(text)}')
        return "\n\n".join(lines)


def escape_source(text):
    return TAG.sub(lambda m: "&lt;" + m[0][1:], text)


def fragment(ref, text, quote=None):
    start, end, method = locate(text, quote, ref)
    return Fragment(ref, start, end-start, text[start:end], hashlib.sha256(text.encode()).hexdigest(), method)


def canonical_body(body, source, *, require_quotes=False):
    """Validate before replacing q attributes, then preserve the source spelling."""
    _, fragments = parse(body, source, require_quotes=require_quotes)
    matches = iter(fragments)
    def rewrite(tag):
        attrs = list(ATTRIBUTE.finditer(tag[0]))
        ref = next(m for m in attrs if m[1]=="ref")
        items = [next(matches) for _ in ref[2].split()]
        q = next((m for m in attrs if m[1]=="q"), None)
        if q and items[0].match in ("normalized","fuzzy"):
            return tag[0][:q.start(2)] + html.escape(items[0].text, quote=True) + tag[0][q.end(2):]
        return tag[0]
    if any(f.match in ("normalized","fuzzy") for f in fragments):
        body = re.sub(r'<src\b(?:[^">]|"[^"]*")*>', rewrite, body)
    return body, fragments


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


@dataclass(frozen=True)
class LinkCounts:
    materials: int
    quoted: int
    messages: int

    def warning(self, prior):
        if self.quoted < prior.quoted:
            return f"В этой версии стало меньше цитат статей: {prior.quoted} → {self.quoted}."
        if self.quoted * prior.materials < prior.quoted * self.materials:
            return (f"Снизилась доля ссылок с цитатой: {prior.quoted}/{prior.materials} → "
                    f"{self.quoted}/{self.materials}.")
        return ""


def count_links(bodies):
    """Count occurrences from validated snapshots, including historical multi-reference tags.

    report_fragments cannot distinguish a quote of the entire source from a bare ref.
    """
    materials = quoted = messages = 0
    for body in bodies:
        for tag in TAG.finditer(body):
            if tag[0] != "<src":
                continue
            _, refs, quote = _opening(body, tag.end())
            for ref in refs:
                if ref.startswith("d"):
                    materials += 1
                    quoted += bool(quote)
                else:
                    messages += 1
    return LinkCounts(materials, quoted, messages)


def parse(body, source, *, citations=None, require_quotes=False):
    """Return human Markdown and fragments in link order. source is Store.source."""
    display = reader_text
    if citations:
        display = citations.text if citations.for_html else citations.markdown_text
    citations = citations or Citations(source)
    output, fragments = [], []
    pos = 0
    while tag := TAG.search(body, pos):
        output.append(display(body[pos:tag.start()]))
        if tag[0] != "<src":
            raise ValueError("Лишний закрывающий или неверный тег src")
        start, refs, quote = _opening(body, tag.end())
        close = TAG.search(body, start)
        if not close or not body.startswith("</src>", close.start()):
            line = body.count("\n", 0, tag.start()) + 1
            if "</src>" not in body[start:]:
                raise ValueError(
                    f"Незакрытый тег src в строке {line}. До конца раздела нет ни одного </src>. "
                    "Закрой каждую ссылку сразу после её текста, до начала следующей. "
                    'Образец: <src ref="d1" q="фраза из статьи">Утверждение.</src> '
                    "Сохрани реальные ref и q. Повтори запись всего отклонённого раздела.")
            raise ValueError(f"Вложенный или неверный тег src. Закрой ссылку из строки {line} "
                             "тегом </src> до следующей ссылки. Внутри таблицы ссылки не ставь.")
        content = body[start:close.start()]
        pos = close.start() + len("</src>")
        if not any(ch.isalnum() for ch in content):
            raise ValueError("Пустой тег src или только знаки препинания")
        links = []
        excerpt = None
        for ref in refs:
            if not re.fullmatch(ADDRESS, ref):
                raise ValueError(f"Неверный адрес источника {ref}")
            text, exchange = citations.source(ref)
            material = require_quotes and ref.startswith("d")
            if material:
                meta = getattr(exchange, "metadata", {})
                title = escape_source(meta.get("title") or meta.get("name") or "Материал")
                if not quote:
                    raise ValueError(f"Ссылка {ref} («{title}»). В отдельном теге src укажи один адрес "
                                     "и добавь q — дословную фразу из этой работы.")
            item = fragment(ref, text, quote)
            if (material and not meta.get("full") and meta.get("abstract")
                    and item.text not in meta["abstract"]):
                raise ValueError(f"Ссылка {ref} («{title}»). Доступна только аннотация. "
                                 "В q приведи дословную фразу из аннотации.")
            fragments.append(item)
            # Some old drafts append a verbatim excerpt after a complete claim.
            # Keep authored claims, tables, standalone quotations and source offsets.
            if citations.for_html and len(refs) == 1 and "\n" not in content and "|" not in content:
                candidate = content.strip().strip('«»“”"')
                if (len(candidate.split()) >= 5 and candidate in text
                        and (not quote or quote == candidate)
                        and re.search(r'[.!?][ \t]+$', body[:tag.start()])
                        and re.match(r'[ \t]*(?:\n|$|<src\b)', body[pos:])):
                    excerpt = candidate
                    if ref.startswith("s"):
                        citations.quotes.setdefault(ref, []).append((None, citations.text(excerpt)))
            links.append(citations.link(item, item.text if quote else excerpt))
        block = "\n" in content or content.lstrip().startswith("|")
        claim = "" if excerpt else display(content.rstrip()) + ("\n\n" if block else " ")
        output.append(claim + "".join(links))
    output.append(display(body[pos:]))
    return "".join(output), tuple(fragments)
