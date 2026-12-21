# SPDX-License-Identifier: AGPL-3.0-only
import hashlib
import json
import math
import re
import time
import uuid
from collections import Counter
from copy import deepcopy
from pathlib import Path

from . import reference_agent
from .reference_store import Notebook


VERSION = 'knit-eval-v1'
STATUSES = {
    'add': {'saved','error','budget','unsupported'},
    'ask': {'ok','unknown','clarify','conflict','withdrawn','partial','error','budget','unsupported'},
}


class FlakyRead:
    def __init__(self, book):
        self.book = book
        self.fail = True

    def __getattr__(self, name):
        return getattr(self.book, name)

    def topics(self, seen):
        if self.fail:
            self.fail = False
            raise TimeoutError('Тестовый таймаут чтения')
        return self.book.topics(seen)


class Reference:
    version = 'kt4-d4a942c'

    def __init__(self, path, mode):
        self.path = path
        self.mode = mode

    def step(self, event):
        book = Notebook(self.path, event['book'])
        tool = FlakyRead(book) if event['fail_once'] else book
        _, trace = reference_agent.run(tool, self.mode, event['action'], event['input'],
                                       event['steps'])
        self.book = book
        return trace

    def memory(self):
        return self.book.stats(self.book.topics(None)['version'])

    def replay(self, trace):
        return reference_agent.replay({**trace, 'mode': self.mode})


def event(step):
    a = step.get('action')
    if a not in STATUSES or not isinstance(step.get('input'),dict):
        raise ValueError('Шагу нужны action add/ask и объект input')
    args = step['input']
    if a == 'add':
        required, optional = {'sources','seen','request'},{'base'}
    else:
        required, optional = {'question'},{'seen','topic','scope','show_history','budget'}
    if not required <= args.keys() <= required | optional:
        raise ValueError(f'Некорректные поля input для {a}')
    book = step.get('book','pilot')
    steps = step.get('steps',8)
    fail = step.get('fail_once',False)
    if not isinstance(book,str) or not book.strip() or type(steps) is not int or steps < 1:
        raise ValueError('Некорректная тетрадь или лимит шагов')
    if not isinstance(fail,bool) or (fail and a != 'ask'):
        raise ValueError('fail_once поддерживается только в ask')
    return dict(action=a,input=deepcopy(args),book=book,steps=steps,fail_once=fail)


def load_cases(paths, manifest, split):
    cases, files = [], {}
    seen = set()
    for path in paths:
        if path.name in files:
            raise ValueError(f'Имя файла набора повторяется: {path.name}')
        raw = path.read_bytes().replace(b'\r\n',b'\n')
        rows = [json.loads(row) for row in raw.decode('utf-8-sig').splitlines() if row.strip()]
        sha = hashlib.sha256(raw).hexdigest()
        if path.name in manifest['parts']:
            spec = manifest['parts'][path.name]
            count = sum(s['action']=='ask' for c in rows for s in c['steps'])
            if sha != spec['sha256'] or len(rows) != spec['stories'] or count != spec['queries']:
                raise ValueError(f'{path}: набор не совпадает с манифестом')
        for case in rows:
            cid = case['id']
            if not isinstance(cid,str) or not re.fullmatch(r'[A-Za-z0-9_-]+',cid) or cid in seen:
                raise ValueError(f'Некорректный или повторяющийся ID истории: {cid}')
            seen.add(cid)
            if case['split'] not in ('dev','check') or not case['steps']:
                raise ValueError(f'Пустая история или неизвестный split: {cid}')
            for step in case['steps']:
                e = event(step)
                expected = step.get('expect')
                if not isinstance(expected,dict) or expected.get('status') not in STATUSES[e['action']]-{'unsupported'}:
                    raise ValueError(f'Нет проверяемого статуса в expect: {cid}')
            if split == 'full' or case['split'] == split:
                cases.append(case)
        files[path.name] = sha
    if not any(s['action']=='ask' for c in cases for s in c['steps']):
        raise ValueError('В выбранном наборе нет вопросов')
    select = json.dumps(cases,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    return cases, files, hashlib.sha256(select.encode('utf-8')).hexdigest()


def observed(out):
    x = dict(out)
    for key in ('evidence','history'):
        x[key] = [r.get('id') if isinstance(r,dict) else None for r in out.get(key,[])]
    x.setdefault('values',[])
    return x


def provenance(out, known, seen=None):
    checks = []
    for r in out.get('evidence',[]) + out.get('history',[]):
        if not isinstance(r,dict):
            checks.append(False)
            continue
        src = known.get(r.get('id')) if isinstance(r.get('id'),str) else None
        pos, length = r.get('offset'), r.get('length')
        quote, version = r.get('quote'), out.get('version')
        ok = bool(src and type(pos) is int and pos>=0 and type(length) is int and length>0
                  and isinstance(quote,str) and len(quote)==length
                  and pos+length<=len(src['text']) and src['text'][pos:pos+length]==quote
                  and hashlib.sha256(src['text'].encode('utf-8')).hexdigest()==r.get('checksum')
                  and type(version) is int and src['rev']<=version
                  and r.get('rev')==src['rev'] and r.get('seen')==src['seen']
                  and (seen is None or src['seen']<=seen))
        checks.append(ok)
    return checks


def verified_retry(calls):
    for a,b in zip(calls,calls[1:]):
        if ('error' in a and a.get('transient') and 'output' in b
                and a.get('name') and a.get('name')==b.get('name')
                and a.get('input')==b.get('input')):
            return True
    return False


def replay_input(trace):
    private = {'expect','checks','citation_checks','passed'}
    return deepcopy({k:v for k,v in trace.items() if k not in private})


def record(known, args, out):
    items = args['sources']
    rev = out.get('version')
    ids = [row['id'] for row in items]
    if out.get('sources') != ids or type(rev) is not int or rev<1 or len(ids)!=len(set(ids)):
        return False
    if out.get('repeated'):
        return all(sid in known and known[sid]['text']==row['text']
                   and known[sid]['rev']==rev and known[sid]['seen']==args['seen']
                   for sid,row in zip(ids,items))
    if any(sid in known for sid in ids):
        return False
    for sid,row in zip(ids,items):
        known[sid] = dict(text=row['text'],rev=rev,seen=args['seen'])
    return True


def story(mode, case, path:Path, repeat, factory=None):
    if factory is None:
        if mode not in ('baseline','knit','kt4-reference'):
            raise ValueError(f'Нужен адаптер для метода {mode}')
        backend = Reference(path,'baseline' if mode=='baseline' else 'knit')
    else:
        backend = factory(path)
    known, traces = {}, []
    try:
        for i,step in enumerate(case['steps'],1):
            e = event(step)
            start = time.perf_counter()
            trace = backend.step(deepcopy(e))
            ms = round((time.perf_counter()-start)*1000,3)
            out = trace['result']
            action = e['action']
            if out.get('status') not in STATUSES[action]:
                raise ValueError(f"Неизвестный статус адаптера {mode} в {case['id']}/{i}")
            if any(not isinstance(out.get(k,[]),list) for k in ('values','evidence','history')):
                raise ValueError(f'Некорректный формат ответа адаптера {mode}')
            calls = trace.get('calls')
            if calls is not None and (not isinstance(calls,list)
                                      or not all(isinstance(s,dict) for s in calls)):
                raise ValueError(f'Некорректные шаги трассы адаптера {mode}')
            facts = known.setdefault(e['book'],{})
            checks = {k:observed(out).get(k)==v for k,v in step['expect'].items()}
            if action=='add' and out['status']=='saved':
                checks['recorded_sources'] = record(facts,e['input'],out)
            if e['fail_once']:
                checks['retry'] = verified_retry(calls or [])
            if calls is not None:
                checks['step_limit'] = len(calls)<=e['steps']
            citations = provenance(out,facts,e['input'].get('seen') if action=='ask' else None)
            t = {**trace,'id':trace.get('id') or uuid.uuid4().hex,'mode':mode,
                 'action':action,'input':e['input'],'event':e,'case':case['id'],
                 'title':case['title'],'split':case['split'],'step':i,'repeat':repeat,
                 'ms':ms,'adapter_version':getattr(backend,'version',None)}
            if t.get('ttft_ms') is None and t.get('streamed') is False:
                t['ttft_ms'] = ms
            memory = getattr(backend,'memory',None)
            t['memory'] = memory() if memory else None
            replay = getattr(backend,'replay',None)
            if replay and out['status']!='unsupported':
                if replay(replay_input(t))!=out:
                    raise ValueError(f"Реплей разошёлся с ответом {mode}: {case['id']}/{i}")
                t['replay_verified'] = True
            else:
                t['replay_verified'] = None
            t.update(expect=step['expect'],checks=checks,citation_checks=citations,
                     passed=all(checks.values()) and all(citations))
            traces.append(t)
    finally:
        close = getattr(backend,'close',None)
        if close:
            close()
    return traces


def percentile(xs, p):
    return sorted(xs)[math.ceil(len(xs)*p/100)-1] if xs else None


def summarize(traces):
    qs = [t for t in traces if t['action']=='ask']
    first = [t for t in qs if t['repeat']==1]
    splits = {}
    for name in sorted({t['split'] for t in first}):
        part = [t for t in first if t['split']==name]
        splits[name] = [sum(t['passed'] for t in part),len(part)]
    statuses = Counter(t['result']['status'] for t in qs)
    statuses_first = Counter(t['result']['status'] for t in first)
    answered = [t for t in qs if t['result']['status']!='unsupported']
    spans = [t['calls'] for t in answered if t.get('calls') is not None]
    ttft = [t['ttft_ms'] for t in answered if t.get('ttft_ms') is not None]
    cost = [t['cost_usd'] for t in answered if t.get('cost_usd') is not None]
    cites = [ok for t in qs for ok in t['citation_checks']]
    context = [t['result'] for t in answered if 'context_bytes' in t['result']]
    sizes = [r['context_bytes']+r.get('history_bytes',0) for r in context]
    growth = {}
    for t in traces:
        if t['action']=='add' and t['repeat']==1 and t['memory'] is not None:
            growth.setdefault(t['case'],[]).append(t['memory']['bytes'])
    return dict(
        correct=sum(t['passed'] for t in first), n=len(first),
        unsupported=statuses_first['unsupported'], splits=splits, status=dict(statuses),
        repeat_correct={i:sum(t['passed'] for t in qs if t['repeat']==i)
                        for i in sorted({t['repeat'] for t in qs})},
        p50_ms=percentile([t['ms'] for t in answered],50),
        p95_ms=percentile([t['ms'] for t in answered],95),
        latency_n=len(answered), ttft_p50_ms=percentile(ttft,50),ttft_p95_ms=percentile(ttft,95),
        ttft_n=len(ttft),cost_usd=sum(cost) if cost else None,cost_n=len(cost),
        cited=[sum(cites),len(cites)], replay_n=sum(t['replay_verified'] is True for t in traces),
        events=len(traces), tool_calls=sum(map(len,spans)),spans_n=len(spans),
        tool_errors=sum('error' in s for calls in spans for s in calls),
        steps_p95=percentile(list(map(len,spans)),95), context_p95_bytes=percentile(sizes,95),
        memory_hit=[sum(r.get('memory_hit',False) for r in context),len(context)],
        irrelevant_context=[sum(r.get('irrelevant_frames',0)>0 for r in context),len(context)],
        context_truncated=[sum(bool(r.get('context_truncated') or r.get('history_truncated')) for r in context),
                           len(context)],
        growth=growth, action_pass=sum(t['passed'] for t in traces if t['action']=='add'),
        action_count=sum(t['action']=='add' for t in traces),
    )
