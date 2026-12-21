# SPDX-License-Identifier: AGPL-3.0-only
"""Render assistant citations without touching the stored answer or its offsets."""
import re
from types import SimpleNamespace

from .markup import Citations, _plain, reader_text

_MARKER = re.compile(r"\[(d[1-9][0-9]*)\]")


def display(text, papers):
    """Return answer Markdown and source lines. papers maps dN to metadata."""
    numbers = {}

    def cite(match):
        n = numbers.setdefault(match[1], len(numbers) + 1)
        return f"[[{n}]](#knit-cite-{n})"

    text = _MARKER.sub(cite, text)
    # Share DOI validation and bibliographic punctuation with the report.
    citations = Citations(lambda ref: ("", SimpleNamespace(metadata=papers[ref])))
    sources = []
    for ref, number in numbers.items():
        line = f"**[{number}]** "
        paper = papers.get(ref)
        if not paper:
            sources.append(line + "Источник недоступен")
            continue
        lead, title, url, tail = citations.paper(ref)
        title = _plain(title)
        line += _plain(lead) + (f"[{title}]({url})" if url else title) + _plain(tail)
        if paper.get("full") in (False, 0):
            line += " *(только аннотация)*"
        sources.append(line)
    return text, sources


def chat_text(text, store):
    """Format a completed reply or replayed history. No article bodies are loaded."""
    papers = {}
    for ref in dict.fromkeys(_MARKER.findall(text)):
        row = store.db.execute("""
            SELECT name,title,authors,year,journal,doi,url,full,accessed FROM chat_documents
            LEFT JOIN chat_papers USING(book,num) WHERE book=? AND num=?
        """, (store.book, ref[1:])).fetchone()
        if row:
            papers[ref] = dict(zip(("name", "title", "authors", "year", "journal", "doi", "url", "full", "accessed"), row))
    body, sources = display(text, papers)
    body = reader_text(body, store.source)
    return body + "\n\n### Источники\n\n" + "\n\n".join(sources) if sources else body
