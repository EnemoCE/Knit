# SPDX-License-Identifier: AGPL-3.0-only
"""Visible report characters versus the messages actually processed by the editor."""
from dataclasses import dataclass
from functools import lru_cache
import json
import re

from markdown_it import MarkdownIt

from .markup import reader_text
from .versions import Report, Section

_SOURCE = re.compile(r'<src\b(?:[^">]|"[^"]*")*>|</src>')


@dataclass(frozen=True)
class Size:
    chat: int
    report: int
    details: int

    @property
    def share(self):
        return f"{100*self.report/self.chat:.1f}".replace(".", ",").removesuffix(",0")+" %" if self.chat else "—"

    def instruction(self):
        return (f"Размер: разговор — {self.chat} знаков, отчёт сейчас — {self.report} знаков "
                f"({self.share})")

    def label(self):
        count = f"{self.report:,}".replace(",", " ")
        return f"Отчёт: {count} знаков" + (f" · {self.share} разговора" if self.chat else "")


def conversation(db, book, number=None, triggers=(), *, report_id=None):
    """Count each consumed message once. A later replacement cannot change an older version."""
    report_id = report_id or book
    refs = set(triggers)
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "report_versions" in tables:
        for raw, in db.execute("""SELECT triggers FROM report_versions
                WHERE book=? AND (? IS NULL OR number<=?)""", (report_id,number,number)):
            refs.update(json.loads(raw))
    if "editor_runs" in tables:
        for raw, in db.execute("""SELECT triggers FROM editor_runs
                WHERE book=? AND outcome='unchanged' AND (? IS NULL OR rowid<=(
                    SELECT max(rowid) FROM editor_runs WHERE book=? AND version=?))""",
                    (report_id,number,report_id,number)):
            refs.update(json.loads(raw))
    if "chat_replacements" in tables:
        previous = {new:old for old,new in db.execute(
            "SELECT old_ref,new_ref FROM chat_replacements WHERE book=?", (book,))}
        for ref in list(refs):
            while ref in previous:
                ref = previous.pop(ref)
                refs.discard(ref)
    return sum(n for ref, n in db.execute("""SELECT ref,length(text) FROM chat_messages
        WHERE book=? AND role IN ('user','assistant')""", (book,)) if ref in refs)


def measure(report, chat):
    """Count headings, prose and code without Markdown syntax, reference metadata or appendices."""
    md = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")
    total = len(reader_text(report.title))
    details = 0
    for section in report.sections:
        if section.title.strip().casefold() in {"литература","из разговора"}:
            continue
        total += len(reader_text(section.title))
        body = reader_text(_SOURCE.sub("", section.body))
        tokens = md.parse(body)
        in_details = False
        for i, block in enumerate(tokens):
            if (block.type == "heading_open" and block.level == 0 and block.tag == "h3"
                    and tokens[i+1].content.strip() == "Подробности"):
                in_details = True
            if block.type == "inline":
                n = sum(1 if t.type in ("softbreak", "hardbreak") else len(t.content)
                        for t in block.children)
            elif block.type in ("code_block", "fence"):
                n = len(block.content.rstrip("\n"))
            else:
                continue
            total += n
            if in_details:
                details += n
    return Size(chat, total, details)


@lru_cache(maxsize=4)
def _snapshot(raw, chat):
    data = json.loads(raw)
    report = Report(data["title"], tuple(Section(**s) for s in data["sections"]))
    return measure(report, chat)


def saved(db, book, number, *, report_id=None):
    """Reuse the Markdown parse during panel polling, keyed by immutable contents."""
    row = db.execute("SELECT snapshot FROM report_versions WHERE book=? AND number=?",
                     (report_id or book, number)).fetchone()
    if not row:
        raise ValueError("Версия отчёта не найдена")
    return _snapshot(row[0], conversation(db, book, number, report_id=report_id))
