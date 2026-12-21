# SPDX-License-Identifier: AGPL-3.0-only
"""Immutable report snapshots on the chat journal's SQLite connection."""
import hashlib
import json
import re
from dataclasses import asdict, dataclass, replace

from .markup import ADDRESS, TAG, Citations, Fragment, canonical_body, parse


@dataclass(frozen=True)
class Section:
    title: str
    body: str
    id: str = "new"


@dataclass(frozen=True)
class Report:
    title: str
    sections: tuple[Section, ...]

    def __post_init__(self):
        for title in [self.title, *(s.title for s in self.sections)]:
            if not title.strip() or len(title.splitlines()) != 1 or TAG.search(title):
                raise ValueError("Нужен непустой заголовок в одну строку без тегов src")

    @classmethod
    def from_editor(cls, markdown):
        """Read an editor export, including the initial editor-probe report."""
        title, _, rest = markdown.partition("\n")
        if not title.startswith("# "):
            raise ValueError("Нужен заголовок отчёта")
        parts = re.split(r"^## \[(sec-[1-9][0-9]*)\] ([^\n]+)\n", rest, flags=re.M)
        if parts[0].strip():
            raise ValueError("Нужен заголовок раздела с ID")
        sections = tuple(Section(parts[i + 1], parts[i + 2].rstrip("\n"), parts[i])
                         for i in range(1, len(parts), 3))
        if len({s.id for s in sections}) != len(sections):
            raise ValueError("Повтор ID раздела")
        return cls(title[2:], sections)

    def render(self, source=None):
        """Without source return editor Markdown. With Store.source return reader Markdown."""
        if source is None:
            parts = ["# " + self.title]
            parts.extend(f"## [{s.id}] {s.title}\n{s.body}" for s in self.sections)
        else:
            citations = Citations(source)
            parts = ["# " + citations.markdown_text(self.title)]
            for section in self.sections:
                body, _ = parse(section.body, source, citations=citations)
                parts.append(f"## {citations.markdown_text(section.title)}\n{body}")
            if bibliography := citations.markdown():
                parts.append(bibliography)
        return "\n\n".join(parts) + "\n"


@dataclass(frozen=True)
class Version:
    number: int
    report: Report
    operation: str
    change: str
    triggers: tuple[str, ...]
    cost_rub: float
    elapsed_ms: int
    created: str
    fragments: tuple[Fragment, ...]


class Versions:
    def __init__(self, store, report_id=None):
        from . import reports
        reports.setup(store)
        if report_id is not None:
            reports.select(store,report_id)
        self.report_id = getattr(store,'report_id',store.book)
        self.store = store
        self.db, self.book, self.source = store.db, store.book, store.source
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS report_versions(
                report_id TEXT, book TEXT AS (report_id) VIRTUAL, number INTEGER, snapshot TEXT, operation TEXT, digest TEXT,
                change TEXT, triggers TEXT, cost_rub REAL, elapsed_ms INTEGER, last_id INTEGER,
                created TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(report_id,number), UNIQUE(report_id,operation));
            CREATE TABLE IF NOT EXISTS report_fragments(
                report_id TEXT, book TEXT AS (report_id) VIRTUAL, number INTEGER, ordinal INTEGER, ref TEXT,
                offset INTEGER, length INTEGER, text TEXT, checksum TEXT,
                PRIMARY KEY(report_id,number,ordinal));
        """)

    def open_source(self, ref):
        """Accept an address, saved Fragment, or the anchor of a reader link."""
        if isinstance(ref, Fragment):
            text, exchange = self.source(ref.ref)
            if (ref.offset < 0 or ref.length != len(ref.text) or
                    hashlib.sha256(text.encode()).hexdigest() != ref.checksum or
                    text[ref.offset:ref.offset + ref.length] != ref.text):
                raise ValueError(f"Фрагмент {ref.ref} не совпадает с источником")
            return ref.text, exchange
        anchor = re.fullmatch(rf"#?({ADDRESS}):([0-9]+):([0-9]+)", ref)
        if anchor:
            row = self.db.execute("""
                SELECT ref,offset,length,text,checksum FROM report_fragments
                WHERE report_id=? AND ref=? AND offset=? AND length=? LIMIT 1
            """, (self.report_id, *anchor.groups())).fetchone()
            if not row:
                raise ValueError("Фрагмент не существует")
            return self.open_source(Fragment(*row))
        return self.source(ref)

    def get(self, number=None):
        row = self.db.execute("""
            SELECT number,snapshot,operation,change,triggers,cost_rub,elapsed_ms,created
            FROM report_versions WHERE report_id=? AND (? IS NULL OR number=?)
            ORDER BY number DESC LIMIT 1
        """, (self.report_id, number, number)).fetchone()
        if not row:
            if number is None:
                return None
            raise ValueError(f"Версия {number} не существует")
        number, raw, operation, change, triggers, cost_rub, ms, created = row
        data = json.loads(raw)
        report = Report(data["title"], tuple(Section(**s) for s in data["sections"]))
        fragments = self.db.execute("""
            SELECT ref,offset,length,text,checksum FROM report_fragments
            WHERE report_id=? AND number=? ORDER BY ordinal
        """, (self.report_id, number))
        return Version(number, report, operation, change, tuple(json.loads(triggers)), cost_rub,
                       ms, created, tuple(Fragment(*r) for r in fragments))

    def history(self):
        rows = self.db.execute(
            "SELECT number FROM report_versions WHERE report_id=? ORDER BY number", (self.report_id,))
        return [self.get(n) for n, in rows]

    def diff(self, before, after):
        """Map changed IDs to before/after (position, section) pairs. Missing sides are None."""
        left, right = [{s.id: (i, s) for i, s in enumerate(self.get(n).report.sections)}
                       for n in (before, after)]
        return {key: (left.get(key), right.get(key))
                for key in left | right if left.get(key) != right.get(key)}

    def save(self, report, operation, change, triggers, cost_rub=0, elapsed_ms=0, *, base=None):
        """Assign new IDs inside the transaction. Retry with the original input."""
        if not operation.strip():
            raise ValueError("Нужен ID операции")
        triggers = tuple(triggers)
        payload = [asdict(report), change, triggers, cost_rub, elapsed_ms, base]
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        # As in Notebook.save, resolve retries before checking the base revision.
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            old = self.db.execute(
                "SELECT number,digest FROM report_versions WHERE report_id=? AND operation=?",
                (self.report_id, operation)).fetchone()
            if old:
                if old[1] != digest:
                    raise ValueError("Этот ID операции уже занят другим содержимым")
                return self.get(old[0])
            number, last_id, prior = self.db.execute("""
                SELECT number,last_id,snapshot FROM report_versions WHERE report_id=?
                ORDER BY number DESC LIMIT 1
            """, (self.report_id,)).fetchone() or (0, 0, None)
            if base is not None and base != number:
                raise ValueError(f"Конфликт версий, актуальная версия {number}")
            for ref in triggers:
                if not re.fullmatch(ADDRESS, ref) or not ref.startswith("s"):
                    raise ValueError("Причиной правки должна быть реплика")
                self.source(ref)
            available = {s["id"] for s in json.loads(prior)["sections"]} if prior else set()
            sections, fragments = [], []
            for section in report.sections:
                if section.id == "new":
                    last_id += 1
                    section = replace(section, id=f"sec-{last_id}")
                elif section.id in available:
                    available.remove(section.id)
                else:
                    raise ValueError(f"Неизвестный или повторный раздел {section.id}")
                body, matched = canonical_body(section.body, self.source)
                sections.append(replace(section, body=body))
                fragments.extend(matched)
            snapshot = Report(report.title, tuple(sections))
            number += 1
            self.db.execute("""
                INSERT INTO report_versions(report_id,number,snapshot,operation,digest,change,
                    triggers,cost_rub,elapsed_ms,last_id) VALUES(?,?,?,?,?,?,?,?,?,?)
            """, (self.report_id, number, json.dumps(asdict(snapshot), ensure_ascii=False),
                  operation, digest, change, json.dumps(triggers), cost_rub, elapsed_ms, last_id))
            self.db.executemany("""
                INSERT INTO report_fragments(report_id,number,ordinal,ref,offset,length,text,checksum)
                VALUES(?,?,?,?,?,?,?,?)
            """, ((self.report_id, number, i, f.ref, f.offset, f.length, f.text, f.checksum)
                  for i, f in enumerate(fragments)))
            self.db.execute("""INSERT INTO reports(id,owner,title) VALUES(?,?,?)
                ON CONFLICT(id) DO UPDATE SET title=excluded.title WHERE manual=0""",
                (self.report_id,self.book,snapshot.title))
            from .findings import publish
            version = self.get(number)
            # A caller may have opened another report on the same connection since construction.
            from copy import copy
            selected = copy(self.store)
            selected.report_id = self.report_id
            publish(selected, version)
            return version
