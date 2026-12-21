# SPDX-License-Identifier: Apache-2.0
import argparse
import json
import sys
from datetime import date
from pathlib import Path

from knit_eval.reference_agent import CONTEXT, append_trace, replay, run
from local_model import TransformersModel, extract
from knit_eval.reference_store import Invalid, Notebook


def parse():
    p = argparse.ArgumentParser(description='Knit — исследовательская тетрадь')
    p.add_argument('--db', type=Path, default=Path('.knit/notebook.sqlite3'))
    p.add_argument('--book', default='research')
    p.add_argument('--mode', choices=['knit', 'baseline'], default='knit')
    p.add_argument('--trace', type=Path)
    p.add_argument('--steps', type=int, default=8)
    sub = p.add_subparsers(dest='action', required=True)
    a = sub.add_parser('add', help='Сохранить JSON с 1–3 источниками')
    a.add_argument('file', type=Path)
    a.add_argument('--seen', default=date.today().isoformat())
    a.add_argument('--request', required=True)
    a.add_argument('--base', type=int)
    q = sub.add_parser('ask', help='Спросить по сохранённым источникам')
    q.add_argument('question')
    q.add_argument('--as-of')
    q.add_argument('--topic', default='')
    q.add_argument('--scope', default='')
    q.add_argument('--history', action='store_true')
    q.add_argument('--context', type=int, default=CONTEXT)
    sub.add_parser('stats', help='Показать темы, размер и версию тетради')
    rp = sub.add_parser('replay', help='Повторить запрос по записанным ответам')
    rp.add_argument('file', type=Path)
    rp.add_argument('--id')
    propose = sub.add_parser('propose', help='Извлечь предложение записи из обычного текста')
    propose.add_argument('file', type=Path)
    propose.add_argument('--topic', required=True)
    propose.add_argument('--scope', default='global')
    propose.add_argument('--issuer', required=True)
    propose.add_argument('--source-id', required=True)
    propose.add_argument('--published', default='')
    propose.add_argument('--url', default='')
    propose.add_argument('--endpoint', default='http://127.0.0.1:8080')
    propose.add_argument('--model', default='qwen2.5-1.5b')
    propose.add_argument('--model-dir', type=Path)
    propose.add_argument('--device', choices=['auto','cpu','cuda'], default='auto')
    propose.add_argument('--timeout', type=float, default=30)
    return p.parse_args()


def main():
    a = parse()
    try:
        if a.action == 'replay':
            rows = (json.loads(s) for s in a.file.read_text(encoding='utf-8-sig').splitlines() if s)
            trace = next((t for t in rows if not a.id or t['id'] == a.id), None)
            if trace is None:
                raise Invalid('Трейс не найден')
            res = replay(trace)
        elif a.action == 'propose':
            text = a.file.read_text(encoding='utf-8-sig')
            if a.model_dir:
                model = TransformersModel(a.model_dir, a.device)
                def propose(text, topic, scope):
                    return model.extract(text, topic, scope, a.timeout)
            else:
                def propose(text, topic, scope):
                    return extract(text, topic, scope, a.endpoint, a.model, a.timeout)
            out, trace = run(None,'knit','propose',dict(text=text,topic=a.topic,scope=a.scope),
                             seconds=a.timeout,extract=propose)
            if a.trace:
                append_trace(a.trace, trace)
            if out['status'] != 'draft':
                raise Invalid(out['reason'])
            res = dict(id=a.source_id, topic=a.topic, scope=a.scope, issuer=a.issuer, text=text,
                       published=a.published, url=a.url, value=out['value'], quote=out['quote'])
            print(json.dumps({k:out[k] for k in ('usage', 'model', 'prompt_version')},
                             ensure_ascii=False), file=sys.stderr)
        else:
            if a.steps < 1:
                raise Invalid('Лимит шагов должен быть положительным')
            a.db.parent.mkdir(exist_ok=True, parents=True)
            db = Notebook(a.db, a.book)
            data = {}
            if a.action == 'add':
                rows = json.loads(a.file.read_text(encoding='utf-8-sig'))
                data = dict(sources=rows if isinstance(rows, list) else [rows],
                            request=a.request, seen=a.seen, base=a.base)
            elif a.action == 'ask':
                data = dict(question=a.question, seen=a.as_of, topic=a.topic, scope=a.scope,
                            show_history=a.history, budget=a.context)
            res, trace = run(db, a.mode, a.action, data, a.steps)
            if a.trace:
                append_trace(a.trace, trace)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 2 if res.get('status') in ('error', 'budget') else 0
    except (OSError, ValueError) as e:
        print(str(e), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
