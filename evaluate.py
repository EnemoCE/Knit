# SPDX-License-Identifier: AGPL-3.0-only
import argparse
import hashlib
import json
import math
import platform
import sqlite3
import tempfile
from collections import Counter
from datetime import datetime, timezone
from html import escape
from pathlib import Path

from agent import VERSION, append_trace, replay, run
from notebook import Notebook


ROOT = Path(__file__).parent


class FlakyRead:
    def __init__(self, db):
        self.db = db
        self.fail = True

    def __getattr__(self, name):
        return getattr(self.db, name)

    def topics(self, seen):
        if self.fail:
            self.fail = False
            raise TimeoutError('Тестовый таймаут чтения')
        return self.db.topics(seen)


def observed(out):
    x = dict(out)
    if 'evidence' in x:
        x['evidence'] = [r['id'] for r in x['evidence']]
        x['history'] = [r['id'] for r in x['history']]
    else:
        x.update(values=[], evidence=[], history=[])
    return x


def check_gold(out, expect):
    x = observed(out)
    return {k:x.get(k) == v for k,v in expect.items()}


def provenance(out, rows):
    by_id = {r['id']:r for r in rows}
    checks = []
    for r in out.get('evidence', []) + out.get('history', []):
        src = by_id.get(r['id'])
        ok = bool(src and 0 <= r['offset'] and src['rev'] <= out['version'] and
                  src['text'][r['offset']:r['offset']+r['length']] == r['quote'] and
                  hashlib.sha256(src['text'].encode()).hexdigest() == r['checksum'])
        checks.append(ok)
    return checks


def story(mode, case, db_path, repeat):
    result = []
    for i, step in enumerate(case['steps'], 1):
        db = Notebook(db_path, step.get('book', 'pilot'))
        tool = FlakyRead(db) if step.get('fail_once') else db
        out, t = run(tool, mode, step['action'], step['input'], step.get('steps', 8))
        gold = check_gold(out, step['expect'])
        if step.get('fail_once'):
            calls = t['calls']
            gold['retry'] = len(calls) >= 2 and 'error' in calls[0] and 'output' in calls[1]
        stats = db.stats(db.topics(None)['version'])
        cite = provenance(out, db.rows(db.topics(None)['version']))
        t.update(case=case['id'], title=case['title'], split=case['split'], step=i, repeat=repeat,
                 expect=step['expect'], checks=gold, passed=all(gold.values()) and all(cite),
                 citation_checks=cite, memory=stats)
        replay(t)
        result.append(t)
    return result


def pct(xs, p):
    if not xs:
        return None
    return sorted(xs)[math.ceil(len(xs)*p/100)-1]


def summarize(traces):
    qs = [t for t in traces if t['action'] == 'ask']
    first = [t for t in qs if t['repeat'] == 1]
    sb = {}
    for split in sorted(set(t['split'] for t in first)):
        part = [t for t in first if t['split'] == split]
        sb[split] = [sum(t['passed'] for t in part), len(part)]
    citations = [x for t in qs for x in t['citation_checks']]
    errors = sum('error' in c for t in qs for c in t['calls'])
    status = Counter(t['result']['status'] for t in qs)
    context = [t['result'].get('context_bytes',0)+t['result'].get('history_bytes',0) for t in qs]
    irrelevant = sum(t['result'].get('irrelevant_frames',0)>0 for t in qs)
    truncated = sum(bool(t['result'].get('context_truncated') or
                         t['result'].get('history_truncated')) for t in qs)
    runs = {i:sum(t['passed'] for t in qs if t['repeat'] == i) for i in sorted(
        set(t['repeat'] for t in qs))}
    refused = sum(status.get(s,0) for s in ('unknown','withdrawn','budget','error','partial'))
    trajectories = {}
    for t in traces:
        if t['repeat']==1 and t['action']=='add':
            trajectories.setdefault(t['case'],[]).append(t['memory']['bytes'])
    return dict(correct=sum(t['passed'] for t in first), n=len(first), splits=sb,
                refused=refused, clarify=status.get('clarify',0), total_runs=len(qs),
                growth=trajectories,
                repeat_correct=runs, p50_ms=pct([t['ms'] for t in qs],50),
                p95_ms=pct([t['ms'] for t in qs],95), cost_usd=sum(t['cost_usd'] for t in qs),
                context_p95_bytes=pct(context,95), source_bytes_max=max(
                    (t['memory']['bytes'] for t in traces), default=0),
                cited=[sum(citations),len(citations)], status=dict(status), tool_errors=errors,
                tool_calls=sum(len(t['calls']) for t in qs),
                average_steps=round(sum(len(t['calls']) for t in qs)/len(qs),2) if qs else 0,
                p95_steps=pct([len(t['calls']) for t in qs],95),
                memory_hit=[sum(t['result'].get('memory_hit',False) for t in qs),len(qs)],
                irrelevant_context=[irrelevant,len(qs)], context_truncated=[truncated,len(qs)],
                actions_ok=sum(t['passed'] for t in traces if t['action'] == 'add'),
                actions_total=sum(t['action'] == 'add' for t in traces))


def md_report(meta, summary, failures):
    rows = [
        '# Knit — локальное сравнение',
        '',
        f"Набор `{meta['file']}`, SHA-256 `{meta['sha256']}`. "
        f"{meta['cases']} историй, {meta['repeat']} прогона, раздел `{meta['split']}`.",
        '',
        '| Метод | Запросы прошли | P50, мс | P95, мс | P95 контекста, байты | API, USD |',
        '|---|---:|---:|---:|---:|---:|',
    ]
    for name,d in summary.items():
        rows.append(f"| {name} | {d['correct']}/{d['n']} | {d['p50_ms']:.3f} | {d['p95_ms']:.3f} | "
                    f"{d['context_p95_bytes']} | {d['cost_usd']:.2f} |")
    rows += ['', '## Проверки и разброс', '']
    for name,d in summary.items():
        trials = ', '.join(str(v) for v in d['repeat_correct'].values())
        splits = ', '.join(f'{k} {v[0]}/{v[1]}' for k,v in d['splits'].items())
        rows += [f"- {name}. {splits}. Прошло по повторам {trials}. "
                 f"Exact-цитаты {d['cited'][0]}/{d['cited'][1]}. "
                 f"Операции записи {d['actions_ok']}/{d['actions_total']} с учётом ожидаемых отказов. "
                 f"P95 числа шагов {d['p95_steps']}. "
                 f"Ошибки инструментов с учётом тестовых таймаутов {d['tool_errors']}/{d['tool_calls']}."]
    rows += ['', 'Ответ отображается целиком, поэтому TTFT совпадает с e2e. '
             'Контекст измерен в байтах сохранённых фрагментов вместе с метаданными. '
             'Время запуска Python и подготовки корпуса измеряется отдельно от запроса. '
             'В этом сравнении модель не вызывается, расходы на API равны нулю. '
             'Результат относится к синтетическому пилоту и проверяет память.',
             '', '## Наблюдаемые провалы', '']
    for t in failures:
        bad = ', '.join(k for k,v in t['checks'].items() if not v)
        rows += [f"- **{t['mode']} / {t['case']} / шаг {t['step']}**. "
                 f"Проверки {bad}. Трейс `{t['id']}`.",
                 f"  Ожидалось `{json.dumps(t['expect'],ensure_ascii=False)}`.",
                 f"  Получено `{json.dumps(observed(t['result']),ensure_ascii=False)}`."]
    return '\n'.join(rows)+'\n'


def dashboard(meta, summary):
    cards = []
    for name,d in summary.items():
        ds = [
            ('Прошли все проверки', f"{d['correct']} / {d['n']}"),
            ('E2E P50 / P95, мс', f"{d['p50_ms']:.3f} / {d['p95_ms']:.3f}"),
            ('TTFT P50 / P95, мс', f"{d['p50_ms']:.3f} / {d['p95_ms']:.3f}"),
            ('P95 контекста, байты', d['context_p95_bytes']),
            ('API на запрос, USD', f"{d['cost_usd']/d['total_runs']:.2f}"),
            ('Отказы или неполный ответ', f"{d['refused']/d['total_runs']:.1%}"),
            ('Запросы на уточнение', f"{d['clarify']/d['total_runs']:.1%}"),
            ('Попадания в память', '/'.join(map(str,d['memory_hit']))),
            ('Запросы с лишними фрагментами', '/'.join(map(str,d['irrelevant_context']))),
            ('Срабатывания усечения', '/'.join(map(str,d['context_truncated']))),
            ('Пик объёма источников, байты', d['source_bytes_max']),
            ('Среднее / P95 шагов', f"{d['average_steps']} / {d['p95_steps']}"),
            ('Ошибки инструментов', f"{d['tool_errors']} / {d['tool_calls']}"),
            ('Статусы', ', '.join(f'{k} {v}' for k,v in sorted(d['status'].items()))),
        ]
        lines=''.join(f'<div><dt>{escape(k)}</dt><dd>{escape(str(v))}</dd></div>' for k,v in ds)
        cards.append(f"<section><h2>{escape(name)}</h2><meter aria-label='Доля успешных запросов' "
                     f"min='0' max='{d['n']}' value='{d['correct']}'></meter><dl>{lines}</dl></section>")
    grow = summary['knit']['growth'].get('GROW',[])
    points = ''.join(f'<li>Шаг {i+1} · {value} байт '
                     f'<meter min="0" max="{max(grow)}" value="{value}"></meter></li>'
                     for i,value in enumerate(grow))
    graph = f'<h2>Рост тетради в сценарии GROW</h2><ol>{points}</ol>' if points else ''
    return """<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Knit — результаты пилота</title>
<style>
body{background:#f5f2eb;color:#21312b;font:16px/1.5 system-ui,sans-serif;margin:0}
main{max-width:980px;margin:auto;padding:40px 22px}
h1{font-size:clamp(2rem,4vw,3rem);margin:.1em 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:18px}
section{padding:18px 22px;background:#fff;border:1px solid #d5ded3;border-radius:12px}
meter{width:100%;height:22px}dl div{padding:8px 0;border-bottom:1px solid #dae1d8}
dt{font-size:.87rem;color:#436054}dd{font-weight:620;margin:0}a{color:#145944}
</style><main><h1>Knit — результаты пилота</h1>""" + (
        f"<p>{meta['cases']} историй · {meta['repeat']} повтора · {escape(meta['mode_info'])}</p>"
        f"<div class='grid'>{''.join(cards)}</div>{graph}") + """
<p>Показатели рассчитаны из записанных трейсов. Намеренно вызванные таймауты включены в счётчик ошибок.
Ответы выдаются целиком, поэтому TTFT равен E2E.</p>
<p><a href="report.md">Отчёт</a> · <a href="summary.json">Метрики JSON</a> ·
<a href="traces.jsonl">Трейсы JSONL</a></p></main></html>"""


def main():
    p = argparse.ArgumentParser(description='Сравнение Knit и плоской тетради')
    p.add_argument('--data', type=Path, nargs='+',
                   default=[ROOT/'eval/dev.jsonl',ROOT/'eval/check.jsonl'])
    p.add_argument('--out', type=Path, default=ROOT/'results/kt4')
    p.add_argument('--repeat', type=int, default=3)
    p.add_argument('--split', choices=['dev','check','full'], default='full')
    a = p.parse_args()
    if a.repeat <= 0:
        p.error('Число повторов должно быть положительным')
    manifest = json.loads((ROOT/'eval/freeze.json').read_text(encoding='utf-8'))
    cases, files = [], {}
    for data in a.data:
        raw = data.read_bytes().replace(b'\r\n',b'\n')
        rows = [json.loads(row) for row in raw.decode('utf-8-sig').splitlines() if row.strip()]
        sha = hashlib.sha256(raw).hexdigest()
        if data.name in manifest['parts']:
            spec = manifest['parts'][data.name]
            count = sum(step['action']=='ask' for case in rows for step in case['steps'])
            if sha != spec['sha256'] or len(rows) != spec['stories'] or count != spec['queries']:
                p.error(f'{data}: файл не совпадает с замороженным манифестом')
        cases.extend(rows)
        files[data.name] = sha
    cases = [case for case in cases if a.split == 'full' or case['split'] == a.split]
    if not cases or len({c['id'] for c in cases}) != len(cases):
        p.error('Нет историй для этого раздела или найдены повторяющиеся ID')
    meta = dict(file=', '.join(files), sha256=hashlib.sha256(''.join(files.values()).encode()).hexdigest(),
                files=files, protocol=manifest['protocol'], cases=len(cases),
                repeat=a.repeat, split=a.split, time=datetime.now(timezone.utc).isoformat(),
                python=platform.python_version(), sqlite=sqlite3.sqlite_version, version=VERSION,
                model=None, prompt_version=None, seed=None, temperature=None,
                mode_info='детерминированная проверка памяти')
    traces = {'baseline':[], 'knit':[]}
    with tempfile.TemporaryDirectory() as d:
        for i in range(1,a.repeat+1):
            for case in cases:
                modes = ['baseline','knit'] if i%2 else ['knit','baseline']
                for mode in modes:
                    traces[mode] += story(mode, case, Path(d)/f"{mode}-{i}-{case['id']}.sqlite3", i)
    a.out.mkdir(parents=True,exist_ok=True)
    path = a.out/'traces.jsonl'
    path.write_text('',encoding='utf-8')
    result = {mode:summarize(rows) for mode,rows in traces.items()}
    for rows in traces.values():
        for t in rows:
            append_trace(path,t)
    failed = [t for rows in traces.values() for t in rows if t['repeat']==1 and not t['passed']]
    (a.out/'summary.json').write_text(json.dumps(dict(metadata=meta, methods=result),
                                                  ensure_ascii=False,indent=2),encoding='utf-8')
    (a.out/'report.md').write_text(md_report(meta,result,failed),encoding='utf-8')
    (a.out/'dashboard.html').write_text(dashboard(meta,result),encoding='utf-8')
    for mode,d in result.items():
        print(f"{mode}: {d['correct']}/{d['n']}, P95 {d['p95_ms']:.3f} ms")
    print(a.out.resolve())


if __name__ == '__main__':
    main()
