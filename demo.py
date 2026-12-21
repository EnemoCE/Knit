# SPDX-License-Identifier: AGPL-3.0-only
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from knit_eval.reference_agent import append_trace, run
from local_model import TransformersModel
from knit_eval.reference_store import Invalid, Notebook


def main():
    p = argparse.ArgumentParser(description='Две сессии по одной теме и контрольный вопрос')
    p.add_argument('--model-dir',type=Path)
    p.add_argument('--device',choices=['auto','cuda','cpu'],default='auto')
    p.add_argument('--out',type=Path)
    a = p.parse_args()
    model = TransformersModel(a.model_dir,a.device) if a.model_dir else None
    inputs = [
        ('notice-1','2026-09-14','Срок выдачи книги составляет 14 дней.','14 дней',''),
        ('notice-2','2026-10-17','Новый срок выдачи книги составляет 21 день.','21 день','notice-1'),
        ('review-1','2026-11-18','Журнал сообщает, что срок выдачи книги составляет 28 дней.',
         '28 дней',''),
    ]
    log = []
    traces = []
    with TemporaryDirectory() as td:
        path = Path(td)/'demo.sqlite3'
        for sid,seen,text,gold,target in inputs:
            data = dict(id=sid,topic='срок выдачи',issuer='Журнал' if sid=='review-1'
                        else 'Библиотека',published=seen,text=text,target=target,
                        kind='correction' if target else 'fact')
            if model:
                draft,t = run(None,'knit','propose',dict(text=text,topic='срок выдачи книги',
                              scope='библиотека'),seconds=30,extract=model.extract)
                traces.append(t)
                draft = dict(draft)
                draft.setdefault('model',model.name)
                draft.setdefault('revision',model.version)
                draft.update(source_id=sid,expected=gold,passed=draft.get('value')==gold)
                log.append(draft)
                if draft['status'] != 'draft':
                    print(f'{sid}: {draft}')
                    continue
                data.update(value=draft['value'],quote=draft['quote'])
            else:
                data.update(value=gold,quote=text)
            out,t = run(Notebook(path,'library'),'knit','add',
                        dict(sources=[data],seen=seen,request=sid))
            if out['status'] != 'saved':
                raise Invalid(out['reason'])
            traces.append(t)
            print(f"{sid} → версия {out['version']}")
        for mode in ('baseline','knit'):
            for seen in ('2026-09-20','2026-10-18',None):
                out,t = run(Notebook(path,'library'),mode,'ask',
                            dict(question='Какой срок выдачи?',seen=seen,show_history=True))
                traces.append(t)
                ids = ', '.join(r['id'] for r in out.get('evidence',[]))
                print(f"{mode:8} {seen or 'сейчас':10} {out['status']:10} {', '.join(out.get('values',[]))} [{ids}]")
    if a.out:
        a.out.mkdir(parents=True,exist_ok=True)
        path=a.out/'session.jsonl'
        path.write_text('',encoding='utf-8')
        for t in traces:
            append_trace(path,t)
        if log:
            (a.out/'extraction.json').write_text(json.dumps(log,ensure_ascii=False,indent=2),
                                                 encoding='utf-8')
    if log:
        print(f"Модель извлекла {sum(x['passed'] for x in log)}/{len(log)} значений.")


if __name__ == '__main__':
    main()
