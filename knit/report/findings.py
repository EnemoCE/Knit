# SPDX-License-Identifier: AGPL-3.0-only
"""Validate linked report findings and offer them to the human reader."""
import json
import re

from . import claims
from .markup import parse

TITLE = "Наблюдения и выводы"
BULLET = re.compile(r"^[ \t]*(?:[-*+•]|\d+[.)])[ \t]+", re.M)
TAGS = re.compile(r'</?src\b(?:[^">]|"[^"]*")*>')


def is_findings(title):
    return title.strip(" *#.:").casefold() == TITLE.casefold()


def section_items(section, source, *, strict=True):
    if not is_findings(section.title):
        return []
    raw = BULLET.split(section.body)
    if len(raw) == 1 and strict:
        raise ValueError(f"В разделе «{TITLE}» нужен список с отдельной ссылкой <src> в каждом пункте.")
    parts = raw[1:] if len(raw) > 1 else raw
    output = []
    for n, part in enumerate(parts, 1):
        try:
            fragments = parse(part, source)[1]
            if not fragments:
                raise ValueError("нет ссылки <src>")
        except (ValueError, KeyError) as exc:
            if strict:
                raise ValueError(f"«{TITLE}», пункт {n} — {exc}. Укажите источник именно в этом пункте.") from exc
            fragments = ()
        text = " ".join(TAGS.sub("", part).split())
        output.append(dict(text=text, section=section.id, fragments=fragments))
    return output


def items(version, source, *, strict=True):
    return [item for section in version.report.sections
            for item in section_items(section, source, strict=strict)]


def options(store):
    from .model_options import storage
    data = storage(store)
    return data.get("findings_enabled", True), data.get("findings_count", 10)


def validate(section, store):
    if not is_findings(section.title):
        return
    enabled, count = options(store)
    if not enabled:
        raise ValueError(f"Раздел «{TITLE}» выключен в настройках.")
    if len(section_items(section, store.source)) > count:
        raise ValueError(f"В разделе «{TITLE}» разрешено не больше {count} пунктов.")


def publish(store, version, *, report_id=None):
    """Run inside Versions.save so a rejected item cannot leave half a version."""
    if not any(is_findings(s.title) for s in version.report.sections):
        return
    enabled, count = options(store)
    entries = items(version, store.source)
    if not enabled or len(entries) > count:
        raise ValueError(f"Раздел «{TITLE}» выключен или превышено число пунктов.")
    claims.setup(store)
    report_id = claims.report_key(store) if report_id is None else report_id
    for entry in entries:
        refs = list(dict.fromkeys(f.ref for f in entry["fragments"]))
        store.db.execute("""INSERT INTO claims(book,report_id,kind,text,author,status,refs,section,version)
            VALUES(?,?,'finding',?,'model','proposed',?,?,?) ON CONFLICT(book,report_id,kind,text) DO UPDATE SET
            version=excluded.version, section=excluded.section, refs=excluded.refs, updated=CURRENT_TIMESTAMP
            WHERE claims.status='proposed'""",
            (store.book, report_id, entry["text"], json.dumps(refs), entry["section"], version.number))


def pending(store, version):
    if not version or not options(store)[0]:
        return []
    return [dict(id=r["id"], text=r["text"]) for r in claims.rows(store, "proposed", report_id=claims.report_key(store))
            if r["kind"] == "finding" and r["version"] == version]


def decide(store, version, shown, selected):
    if not (type(version) is int and isinstance(shown, list) and isinstance(selected, list)
            and all(type(n) is int for n in [*shown, *selected]) and set(selected) <= set(shown)):
        raise ValueError("Проверьте выбранные пункты.")
    report_id = claims.report_key(store)
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        latest = store.db.execute("SELECT max(number) FROM report_versions WHERE book=?",
                                  (report_id,)).fetchone()[0]
        if latest != version or not shown or shown != [r["id"] for r in pending(store, latest)]:
            raise ValueError("Список выводов изменился. Откройте карточку ещё раз.")
        store.db.executemany("""UPDATE claims SET status=?, updated=CURRENT_TIMESTAMP
            WHERE book=? AND report_id=? AND id=? AND version=? AND status='proposed'""",
            [("accepted" if n in selected else "rejected", store.book, report_id, n, version) for n in shown])
    if selected:
        claims.mirror(store)
