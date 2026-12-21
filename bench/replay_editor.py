# SPDX-License-Identifier: AGPL-3.0-only
"""Replay completed T9 replies in order. Never give the editor future sources."""
import argparse
import asyncio
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from knit.report.chat import model_client
from knit.report.editor import edit, setup
from knit.report.store import Store
from knit.report.versions import Versions


def pairs(src, count):
    rows = src.execute("""
        SELECT e.n,m.book,e.session,e.ref,m.reply_ref FROM exchanges e
        JOIN model_calls m USING(trace_id) WHERE e.done_ms IS NOT NULL AND e.n<=?
        AND m.caller='chat' AND m.error IS NULL AND m.reply_ref IS NOT NULL ORDER BY e.n
    """, (count,)).fetchall()
    if count < 1 or [r[0] for r in rows] != list(range(1, count+1)) or len({r[1] for r in rows}) != 1:
        raise ValueError("Нужны завершённые ответы с 1 по запрошенный номер в одной тетради")
    return rows


def import_pair(src, store, session, refs):
    db, book = store.db, store.book
    tables = [
        ("chat_messages", "ref IN (?,?)"),
        ("chat_documents", "message IN (?,?)"),
        ("chat_papers", "num IN (SELECT num FROM chat_documents WHERE book=? AND message IN (?,?))"),
        ("sources", "(name,version) IN (SELECT name,version FROM chat_documents WHERE book=? AND message IN (?,?))"),
    ]
    with db:
        db.execute("INSERT OR IGNORE INTO chat_sessions(book,session) VALUES(?,?)", (book, session))
        for table, where in tables:
            available = {r[1] for r in src.execute(f"PRAGMA table_info({table})")}
            cols = ",".join(r[1] for r in db.execute(f"PRAGMA table_info({table})") if r[1] in available)
            query = f"SELECT {cols} FROM {table} WHERE book=? AND {where} ORDER BY 1,2,3"
            args = [book] * (query.count("?")-2) + refs
            data = src.execute(query, args).fetchall()
            if table == "chat_messages" and (len(data) != 2 or [r[3] for r in data] != ["user","assistant"]
                                             or any(r[1] != session for r in data)):
                raise ValueError("Повреждён диалог")
            if data:
                placeholders = ",".join("?" * len(data[0]))
                db.executemany(f"INSERT OR IGNORE INTO {table} ({cols}) VALUES ({placeholders})", data)
            if db.execute(query, args).fetchall() != data:
                raise ValueError("Данные изменились. Укажите новую папку для отчёта")


async def replay(folder, out, count, *, preview=2000, seconds=600, client_factory=model_client):
    source = (folder/"journal.sqlite").resolve()
    target = (out/"journal.sqlite").resolve()
    if source == target or (target.exists() and source.samefile(target)):
        raise ValueError("Выберите отдельную папку для отчёта")
    with closing(sqlite3.connect(source.as_uri()+"?mode=ro", uri=True)) as src:
        rows = pairs(src, count)
        with closing(Store(target, rows[0][1])) as store:
            setup(store)
            versions = Versions(store)
            db = store.db
            previous = db.execute("SELECT book,ref FROM chat_messages ORDER BY session,num").fetchall()
            expected = [(book, ref) for _,book,_,q,a in rows for ref in (q,a)]
            if previous != expected[:len(previous)] or db.execute(
                    "SELECT 1 FROM model_calls WHERE caller!='editor' LIMIT 1").fetchone():
                raise ValueError("В папке уже есть другой диалог или более поздние ответы")
            client = None
            for n, book, session, q, a in rows:
                refs = [q,a]
                import_pair(src, store, session, refs)
                last = db.execute("""SELECT operation,outcome,version FROM editor_runs
                        WHERE book=? AND triggers=? ORDER BY rowid DESC LIMIT 1""",
                        (book,json.dumps(refs))).fetchone()
                if last and last[1] in ("ok","unchanged"):
                    version = versions.get(last[2]) if last[2] else None
                else:
                    client = client or client_factory()
                    version = await edit(store, client, refs, uuid4().hex, preview=preview,
                                         seconds=seconds, resume=last[0] if last else None)
                if version:
                    path = out/f"report-v{version.number}.md"
                    path.write_text(version.report.render(store.source), encoding="utf-8")
                    (out/f"editor-v{version.number}.md").write_text(version.report.render(), encoding="utf-8")
                    print(f"Ответ {n} · {path} · {version.cost_rub:.2f} ₽", flush=True)
                else:
                    print(f"Ответ {n} · без изменений", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dialog", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=Path("runs/editor-replay"))
    parser.add_argument("--through", type=int, required=True)
    parser.add_argument("--preview", type=int, default=2000, help="Символов в начале статьи, 0 для полного текста")
    parser.add_argument("--seconds", type=int, default=600)
    args = parser.parse_args()
    if args.preview < 0 or args.seconds < 1 or Path("runs").resolve() not in args.out.resolve().parents:
        parser.error("Нужна папка в runs, неотрицательный размер фрагмента и положительное время")
    os.environ["KNIT_STAGE"] = "editor-replay"
    asyncio.run(replay(args.dialog, args.out, args.through, preview=args.preview, seconds=args.seconds))


if __name__ == "__main__":
    main()
