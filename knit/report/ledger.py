# SPDX-License-Identifier: AGPL-3.0-only
"""Link immutable chat materials to the core's verified, versioned evidence."""
from datetime import date
import json
import re

from knit import mi_export, mi_provenance, mi_related, mi_summary, mi_timeline, mi_traversal
from knit.research import Book, contains
from . import claims
from .markup import fragment


def locate(store, ref, quote):
    if not isinstance(ref, str) or not re.fullmatch(r"d[1-9][0-9]*", ref):
        raise ValueError("Нужен адрес материала вида d1.")
    if not isinstance(quote, str) or not quote.strip() or quote.splitlines() != [quote]:
        raise ValueError("Цитата должна быть внутри одного абзаца.")
    row = store.db.execute("SELECT name,version FROM chat_documents WHERE book=? AND num=?",
                           (store.book, ref[1:])).fetchone()
    if not row:
        raise ValueError("Материал не найден.")
    name, version = row
    current, body = store.memory.history(name)[-1]
    if version != current:
        raise ValueError("Материал заменён. Нужна цитата из текущей версии.")
    match = fragment(ref, body, quote)
    # The report can cite the first exact occurrence. The ledger needs one
    # unambiguous paragraph for checking the other fields in the assertion.
    lines = [i for i, line in enumerate(body.splitlines(), 1) if match.text in line]
    if not lines:
        raise ValueError("Цитата должна быть внутри одного абзаца.")
    if len(lines) > 1:
        raise ValueError("Цитата встречается в нескольких абзацах. Уточните её.")
    return name, version, lines[0]


def record(store, subject, key, value, ref, quote, as_written=None):
    name, version, line = locate(store, ref, quote)
    paragraph = store.source(ref)[0].splitlines()[line-1]
    for part in (subject, key, value, as_written if as_written is not None else subject):
        if not isinstance(part, str) or not part.strip() or not part.isprintable() or len(part) > 120:
            raise ValueError("Предмет, свойство и значение должны содержать от 1 до 120 печатных знаков.")
    missing = [part for part in (as_written or subject, value) if not contains(paragraph, part.strip())]
    if missing:
        raise ValueError("В абзаце нет слов: " + ", ".join(missing))
    added, published, full = store.db.execute("""
        SELECT d.created,p.year,p.full FROM chat_documents d LEFT JOIN chat_papers p USING(book,num)
        WHERE d.book=? AND d.num=?""", (store.book, ref[1:])).fetchone()
    # The core needs a day, so never invent a full date from a publication year.
    try:
        day = date.fromisoformat(published or "").isoformat()
    except ValueError:
        day = added[:10]
    book = Book(store.memory)
    try:
        fid = book.confirm(name, version, line, subject, key, value, day, .6 if full == 0 else .9,
                           mention=as_written)
    except ValueError as exc:
        reason = {"retracted": "Запись отозвана человеком.",
                  "metadata differs": "Запись уже существует с другими датой или уверенностью.",
                  "mentions differ": "Запись уже существует с другим написанием предмета."}
        raise ValueError(reason.get(str(exc), "Проверьте версию материала и точное написание слов.")) from None
    return {"id": fid, "status": book.inspect(subject, key)["status"]}


def _refs(store):
    return {(name, version): "d" + str(num) for name, version, num in store.db.execute("""
        SELECT name,version,min(num) FROM chat_documents WHERE book=? GROUP BY name,version""",
        (store.book,))}


def table(store):
    book = Book(store.memory)
    refs = _refs(store)
    slots = mi_export.snapshot(book)["knowledge"]
    for row in slots:
        history = mi_timeline.timeline(book, row["subject"], row["key"])
        row["facts"] = [dict(f, id=f["fact_id"], ref=refs.get((f["source"], f["version"])))
                        for f in history if f["event"] == "fact" and f["status"] == "live"]
    return slots


def graph(store, start=None):
    data = mi_provenance.build(Book(store.memory))
    if start:
        return mi_traversal.walk(data, start)
    # Project core claims onto the subject-to-subject links used in the diagram.
    nodes = {e["subject"]: dict(subject=e["subject"], properties=[]) for e in data["entities"]}
    claims = {c["id"]: c for c in data["claims"]}
    edges = []
    for e in data["entities"]:
        for uid in ([e["current"]] if e["current"] else e["claims"]):
            item = claims[uid]
            detail = dict(key=e["key"], value=item["value"], status=e["status"], id=uid)
            target = item["value"].casefold()
            if target in nodes:
                edges.append(dict(detail, source=e["subject"], target=target))
            else:
                nodes[e["subject"]]["properties"].append(detail)
    return dict(nodes=list(nodes.values()), edges=edges)


def facts(store, subject):
    book = Book(store.memory)
    summary = mi_summary.summarize(book, subject)
    related = mi_related.related(book, subject)
    refs = _refs(store)
    # The summary shares evidence dicts with accepted and alternative values.
    for slot in [*summary["keys"], *related]:
        for evidence in slot["evidence"]:
            evidence["ref"] = refs.get((evidence["source"], evidence["version"]))
    return dict(summary=summary, related=related, accepted_notes=claims.context(store))


def notices(store):
    """Snapshot active decisions and invalidations, independent of SQLite's second precision."""
    lines = []
    refs = _refs(store)
    for row in table(store):
        label = f"{row['subject']} / {row['key']}"
        values = {f["id"]: f"{f['value']} ({f['ref'] or f['source']})" for f in row["facts"]}
        if row["status"] == "conflict":
            lines.append(f"расхождение — {label}: " + " против ".join(values.values()))
        elif row["status"] == "resolved":
            lines.append(f"выбрано {values[row['current']]} — {label}, причина: {row['reason']}")
    for f in mi_provenance.build(Book(store.memory))["history"]:
        if "unverified" not in f["reasons"]:
            ref = refs.get((f["source"], f["version"]), f["source"])
            kind = "отозвано" if "retracted" in f["reasons"] else "устарело"
            lines.append(f"{kind} — {f['subject']} / {f['key']}: {f['value']} ({ref})")
    return ["[факты: " + " ".join(line.split()) + "]" for line in lines]


def changes(store, since_version):
    row = store.db.execute("""SELECT state_read FROM tool_calls WHERE book=? AND name='facts_run'
        AND tool_call_id=? ORDER BY rowid LIMIT 1""", (store.book, f"facts-v{since_version}")).fetchone()
    before = set(json.loads(row[0])["before"]) if row else set()
    return [note for note in notices(store) if note not in before]


def apply(store, payload):
    """Human decisions only. The model's tool set deliberately omits this function."""
    if not isinstance(payload, dict):
        raise ValueError("Нужны параметры действия.")
    book = Book(store.memory)
    action = payload.get("action")
    reason = payload.get("reason")
    if action != "retract" and (not isinstance(reason, str) or not reason.strip()):
        raise ValueError("Укажите причину.")
    try:
        if action == "choose":
            book.choose(int(payload["id"]), reason.strip())
        elif action == "retract":
            if not book.facts.retract(int(payload["id"])):
                raise ValueError
        elif action == "merge":
            book.add_alias(payload["alias"], payload["canonical"], reason)
        elif action == "split":
            book.remove_alias(payload["alias"], reason)
        else:
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("Проверьте выбранное значение или название. Обновите страницу и повторите.") from None
