# SPDX-License-Identifier: AGPL-3.0-only
"""Notebook-scoped decisions. Only accepted items enter long-term memory."""
from html import escape
import json
import re

from .markup import escape_source

SOURCE = "Принятые выводы и заметки"
KINDS = {"observation": "Наблюдение пользователя", "idea": "Идея пользователя",
         "finding": "Вывод модели, принят пользователем"}
NOTE = dict(type="function", function=dict(name="note", parameters=dict(type="object", properties={
    "text": {"type": "string"}, "kind": {"type": "string", "enum": ["observation", "idea"]}},
    required=["text", "kind"], additionalProperties=False)))
REQUEST = re.compile(
    r"^\s*(?:(?:пожалуйста|давай|и ещё|please)[, ]+)*"
    r"(?:зафиксируй(?:те)?|запиши(?:те)?|запомни(?:те)?|сохрани(?:те)?|запишем|"
    r"(?:прошу|можешь|можете)\s+(?:записать|запомнить|зафиксировать|сохранить)|"
    r"remember|save|note)\b", re.I)


def setup(store):
    store.db.execute("""CREATE TABLE IF NOT EXISTS claims(
        id INTEGER PRIMARY KEY, book TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
        author TEXT NOT NULL, status TEXT NOT NULL, refs TEXT NOT NULL,
        section TEXT, version INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP,
        updated TEXT DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(book,kind,text),
        CHECK (status IN ('proposed','accepted','rejected')),
        CHECK ((kind='finding' AND author='model' AND section IS NOT NULL AND version IS NOT NULL)
            OR (kind IN ('idea','observation') AND author='user')))""")


def rows(store, status="accepted"):
    setup(store)
    columns = ("id", "kind", "text", "author", "status", "refs", "section", "version", "created", "updated")
    result = []
    for values in store.db.execute("""SELECT id,kind,text,author,status,refs,section,version,created,updated
            FROM claims WHERE book=? AND status=? ORDER BY id""", (store.book, status)):
        item = dict(zip(columns, values))
        item["refs"] = json.loads(item["refs"])
        result.append(item)
    return result


def line(item):
    return KINDS[item["kind"]] + " — " + " ".join(item["text"].splitlines())


def mirror(store):
    # Memory.put owns its transaction, so publish after committing decisions.
    # A nonempty tombstone invalidates the last source version on final removal.
    while True:
        body = "\n".join(line(item) for item in rows(store))
        store.memory.put(SOURCE, body or "Принятых записей нет.")
        if body == "\n".join(line(item) for item in rows(store)):
            return


def note(store, user_ref, text, kind):
    if kind not in ("observation", "idea") or not isinstance(text, str) or not text.strip():
        raise ValueError("Нужны идея или наблюдение и дословный текст.")
    row = store.db.execute("SELECT text FROM chat_messages WHERE book=? AND ref=? AND role='user'",
                           (store.book, user_ref)).fetchone()
    request = REQUEST.match(row[0]) if row else None
    if not request:
        raise ValueError("Сохранение возможно только по прямой просьбе пользователя.")
    text = text.strip()
    if text not in row[0][request.end():]:
        raise ValueError("Используйте дословную формулировку из реплики пользователя.")
    setup(store)
    refs = json.dumps([user_ref])
    with store.db:
        store.db.execute("""INSERT INTO claims(book,kind,text,author,status,refs)
            VALUES(?,?,?,'user','accepted',?) ON CONFLICT(book,kind,text) DO UPDATE SET
            status='accepted', refs=excluded.refs, updated=CURRENT_TIMESTAMP
            WHERE claims.status='rejected' AND excluded.refs!=claims.refs""", (store.book, kind, text, refs))
        number, status = store.db.execute("SELECT id,status FROM claims WHERE book=? AND kind=? AND text=?",
                                          (store.book, kind, text)).fetchone()
    if status != "accepted":
        raise ValueError("Заметка уже отозвана.")
    mirror(store)
    return dict(id=number, status=status, kind=kind)


def revoke(store, number):
    setup(store)
    with store.db:
        changed = store.db.execute("""UPDATE claims SET status='rejected', updated=CURRENT_TIMESTAMP
            WHERE book=? AND id=? AND status='accepted'""", (store.book, number)).rowcount
    if not changed:
        raise ValueError("Запись не найдена или уже отозвана.")
    mirror(store)


def context(store, limit=12):
    return "\n".join(escape_source(line(item)) for item in rows(store)[-limit:])


def editor_notes(store, triggers):
    return [f"[заметка пользователя: {escape_source(line(item))} ({item['refs'][0]})]"
            for item in rows(store) if item["author"] == "user" and item["refs"][0] in triggers]


def panel(store):
    items = rows(store)
    if not items:
        return ""
    return "<h2>Заметки и выводы</h2>" + "".join(
        f'<section><small>{KINDS[item["kind"]]}</small><p>{escape(item["text"])}</p>'
        f'<form data-action="revoke"><input type="hidden" name="id" value="{item["id"]}">'
        '<button type="submit">Отозвать</button></form></section>' for item in items)
