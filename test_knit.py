# SPDX-License-Identifier: AGPL-3.0-only
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from knit_eval.reference_agent import replay, run
from evaluate import story
from local_model import check
from knit_eval.reference_store import Notebook


class KnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'test.sqlite3'
        self.db = Notebook(self.path,'labs')

    def src(self, sid, value, **extra):
        text = f'Срок выдачи — {value}.'
        return dict(id=sid, topic='срок выдачи', issuer='Архив', text=text, quote=text,
                    value=value, **extra)

    def add(self, rows, key='req', day='2026-10-01', base=None):
        return run(self.db,'knit','add',dict(sources=rows,request=key,seen=day,base=base))[0]

    def ask(self, **args):
        return run(self.db,'knit','ask',dict(question='Какой срок выдачи?',**args))

    def test_exact_quote_and_restart(self):
        self.add([self.src('a','14 дней')])
        self.db = Notebook(self.path,'labs')
        out,t = self.ask()
        self.assertEqual(out['values'],['14 дней'])
        self.assertEqual(out['evidence'][0]['quote'],'Срок выдачи — 14 дней.')
        self.assertEqual(replay(json.loads(json.dumps(t))),out)

    def test_rollback_after_first_insert(self):
        self.add([self.src('a','14 дней')])
        wrong = self.src('c','21 день',kind='correction',target='missing')
        res = self.add([self.src('b','7 дней'),wrong],key='second')
        self.assertEqual(res['status'],'error')
        self.assertEqual(self.db.topics(None)['version'],1)
        self.assertEqual([x['id'] for x in self.db.rows(1)],['a'])
        self.assertEqual(self.ask()[0]['values'],['14 дней'])

    def test_idempotency_changes_and_scope(self):
        row = self.src('a','14 дней',scope='главный зал')
        self.assertEqual(self.add([row],base=0)['version'],1)
        self.assertTrue(self.add([row],base=0)['repeated'])
        self.assertEqual(self.add([self.src('b','7 дней')],base=0)['status'],'error')
        self.assertEqual(self.add([self.src('b','7 дней')],key='new',base=0)['status'],'error')
        self.assertEqual(self.ask(scope='филиал')[0]['status'],'unknown')

    def test_history_and_source_date(self):
        row = self.src('a','14 дней',published='2026-09-10')
        self.add([row])
        res = self.add([self.src('b','21 день',kind='correction',target='a',
                                 published='2026-09-15')],key='fix',day='2026-10-12')
        self.assertEqual(res['status'],'saved')
        self.assertEqual(self.ask(seen='2026-10-06')[0]['values'],['14 дней'])
        now = self.ask(show_history=True)[0]
        self.assertEqual(now['values'],['21 день'])
        self.assertEqual([x['id'] for x in now['history']],['a','b'])

    def test_conflict_and_budget(self):
        self.add([self.src('a','14 дней'),self.src('b','21 день')])
        self.assertEqual(self.ask()[0]['status'],'conflict')
        self.assertEqual(self.ask(budget=20)[0]['status'],'partial')
        self.assertEqual(self.db.topics(None)['version'],1)

    def test_unverified_note(self):
        self.add([self.src('a','14 дней'),self.src('b','365 дней',kind='note')])
        self.assertEqual(self.ask()[0]['values'],['14 дней'])
        with self.assertRaises(ValueError):
            check(dict(value='4 недели',quote='Срок — 4 недели.'),'Режим работы уточняется.')

    def test_model_proposal_replays_without_model(self):
        args=dict(text='Срок выдачи — 14 дней.',topic='срок выдачи',scope='global')
        def fake(text,topic,scope):
            return dict(value='14 дней',quote=text,usage=dict(prompt_tokens=30,completion_tokens=8))
        out,t=run(None,'knit','propose',args,extract=fake)
        self.assertEqual(out['status'],'draft')
        self.assertEqual((t['input_tokens'],t['output_tokens']),(30,8))
        self.assertEqual(replay(json.loads(json.dumps(t))),out)

    def test_pilot(self):
        path=Path(__file__).parent/'eval/dev.jsonl'
        book=[json.loads(s) for s in path.read_text(encoding='utf-8-sig').splitlines()]
        scores = {}
        for mode in ('knit','baseline'):
            rows = []
            for case in book:
                traces=story(mode,case,self.path.with_name(f"{mode}-{case['id']}.sqlite3"),1)
                rows.extend(traces)
            self.assertTrue(all(t['passed'] for t in rows if t['action']=='add'))
            scores[mode]=sum(t['passed'] for t in rows if t['action']=='ask')
        self.assertEqual(scores,{'knit':19,'baseline':17})

    def test_check_data(self):
        from hashlib import sha256
        folder=Path(__file__).parent/'eval'
        spec=json.loads((folder/'freeze.json').read_text(encoding='utf-8'))
        p=folder/'check.jsonl'
        raw=p.read_bytes().replace(b'\r\n',b'\n')
        self.assertEqual(sha256(raw).hexdigest(),spec['parts'][p.name]['sha256'])
        cases=[json.loads(line) for line in raw.decode().splitlines()]
        self.assertEqual(sum(s['action']=='ask' for c in cases for s in c['steps']),14)
        ids={c['id'] for c in cases}
        visible={json.loads(l)['id'] for l in (folder/'dev.jsonl').read_text(encoding='utf-8').splitlines()}
        self.assertFalse(ids & visible)


if __name__ == '__main__':
    unittest.main()
