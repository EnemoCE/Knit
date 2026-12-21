# SPDX-License-Identifier: AGPL-3.0-only
import argparse
import hashlib
import importlib
import json
import platform
import re
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from knit_eval.harness import VERSION, Reference, load_cases, replay_input, story
from knit_eval.report import number, write


ROOT = Path(__file__).parent


def parse():
    p = argparse.ArgumentParser(description='Детерминированное сравнение тетрадей Knit')
    p.add_argument('--data',type=Path,nargs='+',
                   default=[ROOT/'eval/dev.jsonl',ROOT/'eval/check.jsonl'])
    p.add_argument('--out',type=Path,default=ROOT/'runs/deterministic-eval')
    p.add_argument('--repeat',type=int,default=3)
    p.add_argument('--split',choices=['dev','check','full'],default='full')
    p.add_argument('--adapter',action='append',default=[],metavar='NAME=MODULE:FACTORY')
    p.add_argument('--method',nargs='+')
    p.add_argument('--replay',type=Path)
    p.add_argument('--trace-id')
    a = p.parse_args()
    if a.repeat<1:
        p.error('Число повторов должно быть положительным')
    if a.trace_id and not a.replay:
        p.error('--trace-id используется с --replay')
    factories = {'baseline':partial(Reference,mode='baseline'),
                 'kt4-reference':partial(Reference,mode='knit')}
    for spec in a.adapter:
        m = re.fullmatch(r'([\w-]+)=([\w.]+):([\w]+)',spec)
        if not m or m[1] in factories:
            p.error(f'Некорректное или повторяющееся имя адаптера: {spec}')
        name, module, attr = m.groups()
        try:
            f = getattr(importlib.import_module(module),attr)
        except (ImportError,AttributeError) as e:
            p.error(str(e))
        if not callable(f):
            p.error(f'Фабрика адаптера не вызывается: {spec}')
        factories[name] = f
    names = a.method or list(factories)
    if set(names)-factories.keys() or len(set(names))!=len(names):
        p.error('В --method нужны уникальные имена доступных адаптеров')
    return p,a,factories,names


def code_revision():
    try:
        p=subprocess.run(['git','rev-parse','HEAD'],cwd=ROOT,capture_output=True,text=True,check=True)
    except (OSError,subprocess.CalledProcessError):
        return None
    return p.stdout.strip()


def replay_file(path, tid, factories):
    with path.open(encoding='utf-8-sig') as file:
        rows = (json.loads(line) for line in file if line.strip())
        t = next((row for row in rows if not tid or row['id']==tid),None)
    if not t:
        raise ValueError('Трейс не найден')
    if t['mode'] not in factories:
        raise ValueError(f"Подключите адаптер {t['mode']} через --adapter")
    if t.get('replay_verified') is None:
        raise ValueError('Для этого трейса реплей недоступен')
    with tempfile.TemporaryDirectory() as d:
        backend=factories[t['mode']](Path(d)/'unused.sqlite3')
        try:
            out=backend.replay(replay_input(t))
        finally:
            close=getattr(backend,'close',None)
            if close:
                close()
        if out!=t['result']:
            raise ValueError('Реплей разошёлся с сохранённым результатом')
        return out


def main():
    p,a,factories,names=parse()
    try:
        if a.replay:
            print(json.dumps(replay_file(a.replay,a.trace_id,factories),ensure_ascii=False,indent=2))
            return
        manifest=json.loads((ROOT/'eval/freeze.json').read_text(encoding='utf-8'))
        cases,files,sha=load_cases(a.data,manifest,a.split)
        split_sha={a.split:sha}
        if a.split=='full':
            for name in sorted({c['split'] for c in cases}):
                subset=[c for c in cases if c['split']==name]
                blob=json.dumps(subset,ensure_ascii=False,sort_keys=True,separators=(',',':'))
                split_sha[name]=hashlib.sha256(blob.encode('utf-8')).hexdigest()
        meta=dict(protocol=manifest['protocol'],harness=VERSION,revision=code_revision(),
                  file=', '.join(files),files=files,sha256=sha,split_sha256=split_sha,
                  split=a.split,cases=len(cases),repeat=a.repeat,
                  time=datetime.now(timezone.utc).isoformat(),
                  python=platform.python_version(),sqlite=sqlite3.sqlite_version)
        traces={name:[] for name in names}
        with tempfile.TemporaryDirectory() as d:
            for i in range(1,a.repeat+1):
                for j,case in enumerate(cases,1):
                    order=names if i%2 else list(reversed(names))
                    for name in order:
                        path=Path(d)/f'{name}-{i}-{j}.sqlite3'
                        traces[name].extend(story(name,case,path,i,factories[name]))
        for name,d in write(a.out,meta,traces).items():
            print(f"{name}: {d['correct']}/{d['n']}, "
                  f"неподдержано {d['unsupported']}, P95 {number(d['p95_ms'])} мс")
        print(a.out.resolve())
    except (OSError,ValueError,TypeError,KeyError) as e:
        p.error(str(e))


if __name__=='__main__':
    main()
