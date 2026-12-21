# SPDX-License-Identifier: AGPL-3.0-only
import json
import sqlite3
import time
import uuid

from .reference_store import Invalid, canonical, packed


VERSION = 'knit-0.1'
CONTEXT = 1600


class Exhausted(RuntimeError):
    pass


class Trace:
    def __init__(self, mode, action, args, steps=8, seconds=10, recorded=None):
        self.started = time.perf_counter()
        self.steps = steps
        self.seconds = seconds
        self.recorded = recorded
        self.data = dict(id=uuid.uuid4().hex, version=VERSION, mode=mode, action=action,
                         input=args, max_steps=steps, timeout_s=seconds, calls=[])

    def call(self, name, fn, *args, retry=False):
        while True:
            calls = self.data['calls']
            if len(calls) >= self.steps or time.perf_counter() - self.started >= self.seconds:
                raise Exhausted('Закончился бюджет шагов или времени')
            span = dict(name=name, input=list(args), retry=retry, parent=self.data['id'])
            if self.recorded is not None:
                i = len(calls)
                if i >= len(self.recorded):
                    raise ValueError(f'В записи нет шага {name}')
                prev = self.recorded[i]
                if any(span[x] != prev[x] for x in ('name', 'input', 'retry')):
                    raise ValueError(f'На шаге {i+1} ожидался другой вызов')
                span.update(ms=prev['ms'])
                if 'output' in prev:
                    span['output'] = prev['output']
                else:
                    span.update(error=prev['error'], transient=prev['transient'])
            else:
                start = time.perf_counter()
                try:
                    span['output'] = fn(*args)
                except (Invalid, TimeoutError, sqlite3.Error) as e:
                    span['error'] = str(e)
                    span['transient'] = isinstance(e, TimeoutError) or (
                        isinstance(e, sqlite3.OperationalError) and 'locked' in str(e))
                span['ms'] = round((time.perf_counter() - start) * 1000, 3)
            calls.append(span)
            if 'error' not in span:
                return span['output']
            if not retry or not span['transient']:
                raise Invalid(span['error'])
            retry = False

    def finish(self, result):
        model_spans = [s['output'] for s in self.data['calls'] if 'output' in s
                       and s['name'] == 'предложить факт']
        usage = [s.get('usage',{}) for s in model_spans]
        self.data.update(result=result, ms=round((time.perf_counter()-self.started)*1000, 3),
                         cost_usd=sum(s.get('cost_usd',0) for s in model_spans),
                         input_tokens=sum(s.get('prompt_tokens',0) or 0 for s in usage),
                         output_tokens=sum(s.get('completion_tokens',0) or 0 for s in usage),
                         streamed=False)
        return result


def ref(x):
    return {k:x[k] for k in ('id', 'value', 'quote', 'offset', 'length', 'checksum',
                             'published', 'seen', 'issuer', 'url', 'kind', 'target', 'rev')}


def take_context(rows, budget):
    used = 0
    kept = []
    for row in reversed(rows):
        size = len(packed(ref(row)).encode('utf-8'))
        if used + size > budget:
            break
        used += size
        kept.append(row)
    return list(reversed(kept)), used


def choose_key(keys, question, topic, scope):
    q = ' ' + canonical(question) + ' '
    matches = [k for k in keys if k[0] == topic or (
        not topic and ' ' + k[0] + ' ' in q)]
    if scope:
        matches = [k for k in matches if k[1] == scope]
    return matches


def ask(db, trace, question, seen=None, topic='', scope='', show_history=False, budget=CONTEXT):
    if not isinstance(question, str) or not question.strip() or len(question.encode('utf-8')) > 4000:
        raise Invalid('Нужен вопрос размером до 4 000 байт')
    if type(budget) is not int or budget < 1:
        raise Invalid('Нужен положительный бюджет контекста')
    info = trace.call('темы', db.topics, seen, retry=True)
    rev = info['version']
    keys = choose_key(info['keys'], question, canonical(topic), canonical(scope))
    result = dict(status='unknown', version=rev, values=[], evidence=[], history=[],
                  context_bytes=0, memory_hit=False, context_frames=0, irrelevant_frames=0,
                  context_truncated=False)
    if len(keys) != 1:
        if keys:
            result.update(status='clarify', choices=keys)
        return result
    topic, scope = keys[0]
    result.update(topic=topic, scope=scope)

    if trace.data['mode'] == 'baseline':
        rows = trace.call('плоская тетрадь', db.rows, rev, retry=True)
        visible, used = take_context(rows, budget)
        matches = [r for r in visible if (r['topic'], r['scope']) == (topic, scope)]
        active = matches[-1:]
        hist = matches if show_history else []
        if active and active[0]['kind'] in ('note', 'retraction'):
            active = []
        result.update(context_bytes=used, context_frames=len(visible),
                      irrelevant_frames=len(visible)-len(matches),
                      context_truncated=len(visible)<len(rows))
    else:
        ids = trace.call('текущее резюме', db.current, topic, scope, rev, retry=True)
        if len(ids) > 16:
            return {**result, 'status': 'partial', 'reason': 'Слишком много актуальных источников'}
        active = trace.call('фрагменты', db.entries, ids, rev, retry=True) if ids else []
        visible, used = take_context(active, budget)
        result.update(context_bytes=used, context_frames=len(visible),
                      context_truncated=len(visible)<len(ids))
        if len(visible) != len(ids):
            return {**result, 'status': 'partial', 'reason': 'Фрагменты не помещаются в контекст'}
        hist = []
        if show_history or not active:
            rows = trace.call('история', db.history, topic, scope, rev, retry=True)
            rows = [r for r in rows if r['kind'] != 'note']
            hist, used = take_context(rows, budget)
            result['history_truncated'] = len(hist) < len(rows)
            if not active and hist and hist[-1]['kind'] == 'retraction':
                result.update(status='withdrawn', evidence=[ref(rows[-1])])
            result['history_bytes'] = used

    vals = {}
    for row in active:
        key = ' '.join(row['value'].casefold().split())
        vals.setdefault(key, row['value'])
    if vals:
        result.update(status='ok' if len(vals) == 1 else 'conflict', values=list(vals.values()),
                      evidence=[ref(r) for r in active], memory_hit=True)
    result['history'] = [ref(r) for r in hist]
    return result


def run(db, mode, action, args, steps=8, seconds=10, recorded=None, failed=False, extract=None):
    trace = Trace(mode, action, args, steps, seconds, recorded)
    try:
        if action == 'ask':
            out = ask(db, trace, **args)
        elif action == 'add':
            out = trace.call('зафиксировать источники', db.save, args['sources'],
                             args['seen'], args['request'], args.get('base'), retry=True)
            out = dict(status='saved', **out)
        elif action == 'stats':
            info = trace.call('темы', db.topics, None)
            out = trace.call('размер тетради', db.stats, info['version'])
            out.update(status='ok', **info)
        elif action == 'propose':
            draft = trace.call('предложить факт', extract, args['text'], args['topic'], args['scope'])
            out = dict(status='draft', **draft)
        else:
            raise Invalid('Неизвестная операция')
    except Exhausted as e:
        out = dict(status='budget', reason=str(e))
    except (Invalid, TypeError, KeyError) as e:
        out = dict(status='error', reason=str(e))
    if recorded is not None and len(recorded) != len(trace.data['calls']):
        raise ValueError('Остались неиспользованные шаги записи')
    if failed and out.get('status') != 'budget':
        raise ValueError('Реплей должен завершиться исчерпанием бюджета')
    trace.finish(out)
    return out, trace.data


def replay(data):
    out, _ = run(NoneStorage(), data['mode'], data['action'], data['input'],
                 min(data['max_steps'], len(data['calls']))
                 if data['result']['status'] == 'budget' else data['max_steps'],
                 data['timeout_s'], data['calls'], data['result']['status'] == 'budget')
    if out != data['result']:
        raise ValueError('Воспроизведённый результат отличается от записи')
    return out


class NoneStorage:
    def __getattr__(self, name):
        def unexpected(*args):
            raise RuntimeError(f'Реплей обратился к БД: {name}')
        return unexpected


def append_trace(path, trace):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as f:
        f.write(json.dumps(trace, ensure_ascii=False) + '\n')
