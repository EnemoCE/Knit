# SPDX-License-Identifier: AGPL-3.0-only
import csv
import hashlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from evaluate import replay_file
from knit.memory import Memory
from knit_eval.harness import Reference, load_cases, provenance, story, summarize


ROOT=Path(__file__).resolve().parents[1]


class CoverageAdapter:
    version='test-1'

    def __init__(self,path):
        self.path=path

    def step(self,event):
        if set(event)!={'action','input','book','steps','fail_once'}:
            raise AssertionError('В адаптер попали поля эталона')
        event['input']['question']='Изменение только локальной копии'
        return {'result':{'status':'unsupported','reason':'Только проверка интерфейса'}}


def fake_factory(path):
    return CoverageAdapter(path)


class DeterministicEvalTest(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.manifest=json.loads((ROOT/'eval/freeze.json').read_text(encoding='utf-8'))
        self.paths=[ROOT/'eval/dev.jsonl',ROOT/'eval/check.jsonl']

    def test_frozen_corpus_and_scores(self):
        cases,_,_=load_cases(self.paths,self.manifest,'full')
        self.assertEqual(len(cases),13)
        for mode,expected in [('baseline',22),('knit',30)]:
            records=[]
            for case in cases:
                records+=story(mode,case,self.root/f"{mode}-{case['id']}.sqlite3",1,
                               lambda p:Reference(p,mode))
            summary=summarize(records)
            self.assertEqual((summary['correct'],summary['n']),(expected,33))
            self.assertEqual(summary['replay_n'],len(records))
            self.assertTrue(all(t['passed'] for t in records if t['action']=='add'))

    def test_freeze_rejects_modified_file(self):
        copy=self.root/'dev.jsonl'
        copy.write_bytes(self.paths[0].read_bytes()+b'\n')
        with self.assertRaisesRegex(ValueError,'манифестом'):
            load_cases([copy],self.manifest,'full')

    def test_external_adapter_does_not_get_gold(self):
        case={'id':'X','title':'Example','split':'dev',
              'steps':[{'action':'ask','input':{'question':'Проверка?'},
                        'expect':{'status':'unknown','values':[]}}]}
        t=story('core',case,self.root/'adapter.sqlite3',1,fake_factory)
        self.assertEqual(case['steps'][0]['input']['question'],'Проверка?')
        self.assertEqual(t[0]['input']['question'],'Проверка?')
        d=summarize(t)
        self.assertEqual((d['correct'],d['n'],d['unsupported']),(0,1,1))
        self.assertIsNone(d['cost_usd'])
        self.assertIsNone(d['p95_ms'])
        self.assertIsNone(t[0]['replay_verified'])

    def test_evidence_from_fixture_and_cutoff(self):
        text='Зал открыт в 10.'
        sha=hashlib.sha256(text.encode()).hexdigest()
        quote=dict(id='a',quote='10',offset=text.index('10'),length=2,checksum=sha,
                   seen='2026-11-18',rev=2)
        out=dict(version=2,evidence=[quote])
        known={'a':dict(text=text,seen='2026-11-18',rev=2)}
        self.assertEqual(provenance(out,known,'2026-11-18'),[True])
        self.assertEqual(provenance(out,known,'2026-11-17'),[False])
        self.assertEqual(provenance(out,{}),[False])
        self.assertEqual(provenance({**out,'evidence':[{**quote,'offset':0}]},known),[False])
        self.assertEqual(provenance({**out,'evidence':[{**quote,'quote':'нет'}]},known),[False])

    def test_csv_and_cli_adapter(self):
        args=[sys.executable,'-X','utf8','evaluate.py','--split','dev','--repeat','1',
              '--out',str(self.root/'report'),'--adapter',
              'coverage=tests.test_deterministic_eval:fake_factory','--method','baseline','coverage']
        subprocess.run(args,cwd=ROOT,check=True,capture_output=True,encoding='utf-8')
        with (self.root/'report/metrics.csv').open(encoding='utf-8',newline='') as f:
            data={r['method']:r for r in csv.DictReader(f)}
        self.assertEqual(data['coverage']['unsupported'],'19')
        self.assertEqual(data['coverage']['api_cost_usd'],'')
        self.assertEqual(data['baseline']['passed'],'17')
        self.assertEqual(data['baseline']['dataset_sha256'],data['coverage']['dataset_sha256'])
        with (self.root/'report/questions.csv').open(encoding='utf-8',newline='') as f:
            questions=list(csv.DictReader(f))
        self.assertEqual(len(questions),38)
        self.assertTrue(all(q['expected'] and q['actual'] and q['trace_id'] for q in questions))
        self.assertTrue(all(q['dataset_sha256']==data[q['method']]['dataset_sha256'] for q in questions))
        sample=next(q for q in questions if q['method']=='coverage')
        self.assertEqual(json.loads(sample['actual'])['status'],'unsupported')
        self.assertEqual((sample['passed'],sample['cost_usd']),('0',''))

    def test_core_memory_contract(self):
        path=self.root/'core.sqlite3'
        a=Memory(path,'a')
        b=Memory(path,'b')
        try:
            self.assertEqual(a.put('notice','14 дней'),1)
            self.assertEqual(a.put('notice','14 дней'),1)
            self.assertEqual(a.put('notice','21 день'),2)
            self.assertEqual(a.current(),[('notice',2,'21 день')])
            self.assertEqual(a.history('notice'),[(1,'14 дней'),(2,'21 день')])
            self.assertEqual(b.current(),[])
        finally:
            b.close()
            a.close()

    def test_saved_replay_does_not_get_gold(self):
        class StrictReplay(Reference):
            def replay(self,trace):
                if set(trace)&{'expect','checks','citation_checks','passed'}:
                    raise AssertionError('В реплей попали поля эталона')
                return super().replay(trace)
        case={'id':'X','title':'Example','split':'dev',
              'steps':[{'action':'ask','input':{'question':'Проверка?'},
                        'expect':{'status':'unknown'}}]}
        def make(path):
            return StrictReplay(path,'knit')
        trace=story('x',case,self.root/'step.sqlite3',1,make)[0]
        self.assertIn('expect',trace)
        file=self.root/'record.jsonl'
        file.write_text(json.dumps(trace,ensure_ascii=False)+'\n',encoding='utf-8')
        self.assertEqual(replay_file(file,trace['id'],{'x':make}),trace['result'])


if __name__=='__main__':
    unittest.main()
