# SPDX-License-Identifier: AGPL-3.0-only
import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import date


class Invalid(ValueError):
    pass


def canonical(s):
    return ' '.join(re.findall(r'[^\W_]+', s.casefold().replace('ё', 'е')))


def day(s):
    try:
        if date.fromisoformat(s).isoformat() == s:
            return s
    except (ValueError, TypeError):
        pass
    raise Invalid('Дата должна быть в формате ГГГГ-ММ-ДД')


def packed(x):
    return json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(s):
    return hashlib.sha256(s.encode('utf-8')).hexdigest()


def field(x, key, limit, required=True):
    s = x.get(key, '')
    if not isinstance(s, str) or len(s) > limit or (required and not s.strip()):
        raise Invalid(f'Некорректное поле {key}')
    return s.strip()


def prepare(x, seen):
    if not isinstance(x, dict):
        raise Invalid('Источник должен быть объектом JSON')
    sid = field(x, 'id', 64)
    if not re.fullmatch(r'[\w.-]+', sid):
        raise Invalid('Некорректный ID источника')
    text = x.get('text')
    if not isinstance(text, str) or not text.strip() or len(text.encode('utf-8')) > 10000:
        raise Invalid('Нужен непустой текст источника размером до 10 000 байт')
    kind = field(x, 'kind', 12, False) or 'fact'
    if kind not in ('fact', 'note', 'correction', 'retraction'):
        raise Invalid('Неизвестный тип записи')
    published = field(x, 'published', 10, False)
    if published and day(published) > seen:
        raise Invalid('Дата публикации позже даты получения')
    quote = x.get('quote', '')
    val = field(x, 'value', 300, kind != 'retraction')
    target = field(x, 'target', 64, False)
    if kind != 'note':
        if not isinstance(quote, str) or not quote.strip() or len(quote) > 1600:
            raise Invalid('Нужен точный фрагмент источника')
        pos = text.find(quote)
        if pos < 0 or (val and val not in quote):
            raise Invalid('Значение и цитата должны быть в исходном тексте')
    else:
        quote, pos = '', -1
    if bool(target) != (kind in ('correction', 'retraction')):
        raise Invalid('Исправление и отзыв должны явно ссылаться на старый источник')
    if kind == 'retraction' and val:
        raise Invalid('У отзыва нет нового значения')
    topic = canonical(field(x, 'topic', 120))
    scope = canonical(field(x, 'scope', 80, False)) or 'global'
    if not topic:
        raise Invalid('Пустой ключ темы')
    return dict(id=sid, text=text, topic=topic, scope=scope, value=val, quote=quote,
                offset=pos, length=len(quote), checksum=digest(text), published=published,
                issuer=field(x, 'issuer', 90), url=field(x, 'url', 500, False),
                target=target, kind=kind)


def summarize(rows, topic, scope):
    active = {}
    history = []
    for row in rows:
        if row['topic'] != topic or row['scope'] != scope or row['kind'] == 'note':
            continue
        history.append(row)
        active.pop(row['target'], None)
        if row['kind'] != 'retraction':
            active[row['id']] = row
    return list(active.values()), history


class Notebook:
    def __init__(self, path, book):
        self.path = path
        self.book = book
        with self.open() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS commits(
                    book TEXT, rev INTEGER, request TEXT, sha TEXT, seen TEXT, result TEXT,
                    PRIMARY KEY(book,rev), UNIQUE(book,request)
                );
                CREATE TABLE IF NOT EXISTS sources(
                    book TEXT, id TEXT, rev INTEGER, seq INTEGER, data TEXT,
                    PRIMARY KEY(book,id)
                );
                CREATE INDEX IF NOT EXISTS sources_by_revision ON sources(book,rev,seq);
                CREATE TABLE IF NOT EXISTS current_summary(
                    book TEXT, topic TEXT, scope TEXT, rev INTEGER, items TEXT,
                    PRIMARY KEY(book,topic,scope,rev)
                );
            """)

    @contextmanager
    def open(self):
        db = sqlite3.connect(self.path, timeout=1)
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def get_version(self, db, seen=None):
        sql = 'SELECT COALESCE(MAX(rev),0) FROM commits WHERE book=?'
        if seen:
            return db.execute(sql + ' AND seen<=?', (self.book, seen)).fetchone()[0]
        return db.execute(sql, (self.book,)).fetchone()[0]

    def read_rows(self, db, rev):
        q = db.execute('SELECT data FROM sources WHERE book=? AND rev<=? ORDER BY rev,seq',
                       (self.book, rev))
        return [json.loads(row[0]) for row in q]

    def save(self, data, seen, request, base=None):
        day(seen)
        if not isinstance(request, str) or not request.strip() or len(request) > 100:
            raise Invalid('Нужен ID операции длиной до 100 символов')
        if base is not None and (type(base) is not int or base < 0):
            raise Invalid('Версия должна быть неотрицательным целым числом')
        if not isinstance(data, list) or not 1 <= len(data) <= 3:
            raise Invalid('За один раз можно добавить от 1 до 3 источников')
        rows = [prepare(x, seen) for x in data]
        if sum(len(r['text'].encode('utf-8')) for r in rows) > 10000:
            raise Invalid('Пакет превышает 10 000 байт')
        sha = digest(packed([seen, base, rows]))
        with self.open() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT sha,result FROM commits WHERE book=? AND request=?',
                             (self.book, request)).fetchone()
            if old:
                if old[0] != sha:
                    raise Invalid('Этот ID операции уже занят другой записью')
                return {**json.loads(old[1]), 'repeated': True}
            rev = self.get_version(db)
            if base is not None and base != rev:
                raise Invalid(f'Конфликт версий, актуальная версия {rev}')
            last = db.execute('SELECT seen FROM commits WHERE book=? AND rev=?',
                              (self.book, rev)).fetchone()
            if last and seen < last[0]:
                raise Invalid('Дата получения старше последней записи. Проверьте порядок событий')
            prev = self.read_rows(db, rev)
            ids = {x['id'] for x in prev}
            keys = {(x['topic'], x['scope']) for x in rows}
            for i, row in enumerate(rows):
                sid = row['id']
                if sid in ids:
                    raise Invalid(f'Источник {sid} уже существует')
                if row['target']:
                    active, _ = summarize(prev, row['topic'], row['scope'])
                    match = next((x for x in active if x['id'] == row['target']), None)
                    if not match or canonical(match['issuer']) != canonical(row['issuer']):
                        raise Invalid('Заменить можно актуальную запись того же автора, темы и области')
                    if match['published'] and row['published'] and row['published'] < match['published']:
                        raise Invalid('Исправление опубликовано раньше исправляемого источника')
                row.update(seen=seen, rev=rev+1)
                db.execute('INSERT INTO sources VALUES (?,?,?,?,?)',
                           (self.book, sid, rev+1, i, packed(row)))
                prev.append(row)
                ids.add(sid)
            for topic, scope in keys:
                active, _ = summarize(prev, topic, scope)
                items = [r['id'] for r in active]
                db.execute('INSERT INTO current_summary VALUES (?,?,?,?,?)',
                           (self.book, topic, scope, rev+1, packed(items)))
            res = dict(version=rev+1, sources=[r['id'] for r in rows], request=request)
            db.execute('INSERT INTO commits VALUES (?,?,?,?,?,?)',
                       (self.book, rev+1, request, sha, seen, packed(res)))
        return res

    def topics(self, seen):
        if seen:
            day(seen)
        with self.open() as db:
            rev = self.get_version(db, seen)
            keys = db.execute(
                'SELECT DISTINCT topic,scope FROM current_summary WHERE book=? AND rev<=? '
                'ORDER BY topic,scope', (self.book, rev)).fetchall()
        return dict(version=rev, keys=[list(x) for x in keys])

    def current(self, topic, scope, rev):
        with self.open() as db:
            row = db.execute(
                'SELECT items FROM current_summary WHERE book=? AND topic=? AND scope=? AND rev<=? '
                'ORDER BY rev DESC LIMIT 1', (self.book, topic, scope, rev)).fetchone()
        return json.loads(row[0]) if row else []

    def rows(self, rev):
        with self.open() as db:
            return self.read_rows(db, rev)

    def entries(self, ids, rev):
        if not ids:
            return []
        sql = 'SELECT data FROM sources WHERE book=? AND rev<=? AND id IN ('
        sql += ','.join('?' for sid in ids) + ') ORDER BY rev,seq'
        with self.open() as db:
            return [json.loads(r[0]) for r in db.execute(sql, (self.book, rev, *ids))]

    def history(self, topic, scope, rev):
        with self.open() as db:
            sql = ('SELECT data FROM sources WHERE book=? AND rev<=? '
                   "AND json_extract(data,'$.topic')=? AND json_extract(data,'$.scope')=? "
                   'ORDER BY rev,seq')
            return [json.loads(r[0]) for r in db.execute(sql, (self.book, rev, topic, scope))]

    def stats(self, rev):
        with self.open() as db:
            n, size = db.execute(
                'SELECT COUNT(*),COALESCE(SUM(length(CAST(data AS BLOB))),0) FROM sources '
                'WHERE book=? AND rev<=?', (self.book, rev)).fetchone()
        return dict(sources=n, bytes=size)
