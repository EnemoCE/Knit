# SPDX-License-Identifier: AGPL-3.0-only
import csv
import json
from html import escape

from .harness import observed, summarize


FIELDS = (
    'protocol','dataset_sha256','split','method','adapter_version','repeat',
    'questions','passed','unsupported','e2e_p50_ms','e2e_p95_ms','latency_n',
    'ttft_p50_ms','ttft_p95_ms','ttft_n','api_cost_usd','api_cost_n',
    'citations_ok','citations_total','replay_ok','events',
)
QUESTION_FIELDS = (
    'protocol','dataset_sha256','split','case','step','method','adapter_version','repeat',
    'expected','actual','passed','ms','cost_usd','trace_id',
)


def number(x, digits=3):
    return '—' if x is None else f'{x:.{digits}f}'


def csv_rows(meta, traces):
    for mode,rows in traces.items():
        for repeat in range(1,meta['repeat']+1):
            batch = [t for t in rows if t['repeat']==repeat]
            scopes = [(meta['split'],batch)]
            if meta['split']=='full':
                scopes += [(s,[t for t in batch if t['split']==s])
                           for s in sorted({t['split'] for t in batch})]
            for split,part in scopes:
                # summarize uses repeat 1 as the denominator of a single run.
                d = summarize([{**t,'repeat':1} for t in part])
                yield dict(zip(FIELDS,(
                    meta['protocol'],meta['split_sha256'][split],split,mode,
                    part[0]['adapter_version'],repeat,
                    d['n'],d['correct'],d['unsupported'],d['p50_ms'],d['p95_ms'],d['latency_n'],
                    d['ttft_p50_ms'],d['ttft_p95_ms'],d['ttft_n'],d['cost_usd'],d['cost_n'],
                    *d['cited'],d['replay_n'],d['events'],
                )))


def question_row(meta, trace):
    split = trace['split']
    expected = trace['expect']
    got = observed(trace['result'])
    actual = {k:got[k] for k in dict.fromkeys(('status',*expected)) if k in got}
    return dict(zip(QUESTION_FIELDS,(
        meta['protocol'],meta['split_sha256'][split],split,trace['case'],trace['step'],
        trace['mode'],trace.get('adapter_version'),trace['repeat'],
        json.dumps(expected,ensure_ascii=False),json.dumps(actual,ensure_ascii=False),
        int(trace['passed']),trace.get('ms'),trace.get('cost_usd'),trace['id'],
    )))


def write_questions(file, meta, traces):
    with file.open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=QUESTION_FIELDS)
        writer.writeheader()
        writer.writerows(question_row(meta,t) for t in traces if t['action']=='ask')


def markdown(meta, summary, failures):
    rows = [
        '# Knit — детерминированная оценка',
        '',
        f"Набор `{meta['file']}`, SHA-256 выбранной части `{meta['sha256']}`. "
        f"{meta['cases']} историй, повторов {meta['repeat']}.",
        '',
        '| Метод | Прошло | Неподдержано | E2E P50 / P95, мс | TTFT P50 / P95, мс | API, USD |',
        '|---|---:|---:|---:|---:|---:|',
    ]
    for mode,d in summary.items():
        rows.append(f"| {mode} | {d['correct']}/{d['n']} | {d['unsupported']} | "
                    f"{number(d['p50_ms'])} / {number(d['p95_ms'])} | "
                    f"{number(d['ttft_p50_ms'])} / {number(d['ttft_p95_ms'])} | "
                    f"{number(d['cost_usd'],2)} |")
    rows += ['', '## Воспроизводимость', '']
    for mode,d in summary.items():
        trials = ', '.join(str(v) for v in d['repeat_correct'].values())
        splits = ', '.join(f'{k} {v[0]}/{v[1]}' for k,v in d['splits'].items())
        rows.append(f"- **{mode}**. {splits}. Прошло по повторам {trials}. "
                    f"Точные цитаты {d['cited'][0]}/{d['cited'][1]}. "
                    f"Проверки записи {d['action_pass']}/{d['action_count']}. "
                    f"Реплей сверился для {d['replay_n']}/{d['events']} действий.")
    rows += ['', 'Baseline и kt4-reference используют рабочую тетрадь из КТ4. '
             'Числа относятся к фиксированному синтетическому набору. '
             'Статус unsupported остаётся в знаменателе качества. '
             'Прочерк означает, что адаптер не вернул измерение.',
             '', '## Наблюдаемые провалы', '']
    for t in failures:
        bad = [k for k,v in t['checks'].items() if not v]
        if not all(t['citation_checks']):
            bad.append('точность цитаты')
        rows += [f"- **{t['mode']} / {t['case']} / шаг {t['step']}**. "
                 f"Проверки {', '.join(bad)}. Трейс `{t['id']}`.",
                 f"  Ожидалось `{json.dumps(t['expect'],ensure_ascii=False)}`.",
                 f"  Получено `{json.dumps(observed(t['result']),ensure_ascii=False)}`."]
    return '\n'.join(rows)+'\n'


def dashboard(meta, summary):
    cards = []
    for name,d in summary.items():
        n = sum(d['status'].values())
        refused = sum(d['status'].get(s,0) for s in ('unknown','withdrawn','budget','error','partial'))
        ds = [
            ('Прошли все проверки', f"{d['correct']} / {d['n']}"),
            ('Неподдержанные вопросы', d['unsupported']),
            ('E2E P50 / P95, мс', f"{number(d['p50_ms'])} / {number(d['p95_ms'])}"),
            ('TTFT P50 / P95, мс', f"{number(d['ttft_p50_ms'])} / {number(d['ttft_p95_ms'])}"),
            ('API на запрос, USD', number(d['cost_usd']/d['cost_n'] if d['cost_n'] else None,4)),
            ('Отказы или неполный ответ', f'{refused/n:.1%}'),
            ('Запросы на уточнение', f"{d['status'].get('clarify',0)/n:.1%}"),
            ('Контекст P95, байты', number(d['context_p95_bytes'],0)),
            ('Попадания в память', '/'.join(map(str,d['memory_hit']))),
            ('Запросы с лишними фрагментами', '/'.join(map(str,d['irrelevant_context']))),
            ('Усечения контекста', '/'.join(map(str,d['context_truncated']))),
            ('Ошибки инструментов', f"{d['tool_errors']} / {d['tool_calls']}" if d['spans_n'] else '—'),
            ('P95 числа шагов', number(d['steps_p95'],0)),
            ('Проверенные реплеи', f"{d['replay_n']} / {d['events']}"),
        ]
        lines=''.join(f'<div><dt>{escape(k)}</dt><dd>{escape(str(v))}</dd></div>' for k,v in ds)
        grow = d['growth'].get('GROW',[])
        series = ' → '.join(map(str,grow))
        memory = f'<p>Размер тетради после записей GROW, байты · {series}</p>' if grow else ''
        cards.append(f"<section><h2>{escape(name)}</h2><meter aria-label='Доля успешных запросов' "
                     f"min='0' max='{d['n']}' value='{d['correct']}'></meter><dl>{lines}</dl>"
                     f"{memory}</section>")
    return """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Knit — детерминированная оценка</title>
<style>
body{background:#f5f2eb;color:#21312b;font:16px/1.5 system-ui,sans-serif;margin:0}
main{max-width:980px;margin:auto;padding:40px 22px}
h1{font-size:clamp(2rem,4vw,3rem);margin:.1em 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:18px}
section{padding:18px 22px;background:#fff;border:1px solid #d5ded3;border-radius:12px}
meter{width:100%;height:22px}dl div{padding:8px 0;border-bottom:1px solid #dae1d8}
dt{font-size:.87rem;color:#436054}dd{font-weight:620;margin:0}a{color:#145944}
</style></head><body><main><h1>Knit — детерминированная оценка</h1>""" + (
        f"<p>{meta['cases']} историй · {meta['repeat']} повтора · {escape(meta['split'])}</p>"
        f"<div class='grid'>{''.join(cards)}</div>") + """
<p>Прочерк означает, что адаптер не вернул измерение. Подставленные таймауты включены в счётчик ошибок.</p>
<p><a href="report.md">Отчёт</a> · <a href="summary.json">Метрики JSON</a> ·
<a href="metrics.csv">Сводная таблица</a> · <a href="questions.csv">По вопросам</a> ·
<a href="traces.jsonl">Трейсы JSONL</a></p>
</main></body></html>"""


def write(out, meta, traces):
    out.mkdir(parents=True,exist_ok=True)
    summary = {mode:summarize(rows) for mode,rows in traces.items()}
    failures = [t for rows in traces.values() for t in rows if t['repeat']==1 and not t['passed']]
    with (out/'traces.jsonl').open('w',encoding='utf-8',newline='\n') as f:
        for rows in traces.values():
            for t in rows:
                f.write(json.dumps(t,ensure_ascii=False)+'\n')
    with (out/'metrics.csv').open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(csv_rows(meta,traces))
    write_questions(out/'questions.csv',meta,(t for rows in traces.values() for t in rows))
    (out/'summary.json').write_text(json.dumps(dict(metadata=meta,methods=summary),
                                              ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (out/'report.md').write_text(markdown(meta,summary,failures),encoding='utf-8')
    (out/'dashboard.html').write_text(dashboard(meta,summary),encoding='utf-8')
    return summary
