# SPDX-License-Identifier: AGPL-3.0-only
"""M4/M5 use published JSON only, never provider clients or paid journals."""
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from bench import manual


def read(path):
    with path.open(encoding="utf-8-sig",newline="") as stream:
        return list(csv.reader(stream))[1:]


def question(qid):
    return dict(id=qid,question="Вопрос "+qid,answer="Эталон "+qid,key_points=["Смысл"],
                sources=[dict(ref="s1.2",quote="Данные d2")],kind="detail")


def batch(name,ids,method,merged=False):
    key = name+"/"+method
    row = dict(method=method,trace=key,judge_traces=[key+"a",key+"b"],
               answers={i:("текст" if method=="full-chat" else "другой")+i for i in ids},
               grades={i:dict(votes=[dict(verdict="correct")]*2,agree=True,verdict="correct") for i in ids})
    if merged:
        row["judge_traces_by_id"] = {i:[key+i+"a",key+i+"b"] for i in ids}
        row["trace_by_id"] = {i:key+i for i in ids}
        row["judge_traces"] = []
    return row


class Manual(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_blind_forms_use_same_items_and_inverse_sides(self):
        n,pairs = manual.export(out=self.root)
        self.assertGreaterEqual(n,38)
        self.assertEqual(pairs,30)
        m4,m5 = self.root/"m4",self.root/"m5"
        for person in (1,2):
            first = read(m4/f"questions-{person}.csv")
            second = read(m4/f"check-{person}.csv")
            self.assertEqual(len(first),n)
            self.assertEqual([x[:2] for x in first],[x[:2] for x in second])
            self.assertTrue(all(not any(x[2:]) for x in first))
            self.assertTrue(all(not any(x[4:]) for x in second))
        a,b = [read(m5/f"pairs-{i}.csv") for i in (1,2)]
        key = json.loads((m5/"key.json").read_text())["items"]
        self.assertEqual(len(key),2*pairs)
        self.assertNotEqual([r[1] for r in a],[r[1] for r in b])
        reverse = {r[1]:r for r in b}
        for row in a:
            other = reverse[row[1]]
            self.assertEqual(row[4:6],other[5:3:-1])
            self.assertNotEqual(row[4],row[5])
            self.assertFalse(any(row[6:]+other[6:]))
            self.assertEqual(key[row[0]]["A"],key[other[0]]["B"])
            self.assertNotIn("judge_traces",str(row))
        copy = self.root/"new"
        manual.export(out=copy)
        for group in ("m4","m5"):
            for path in (self.root/group).iterdir():
                self.assertEqual(path.read_bytes(),(copy/group/path.name).read_bytes())

    def test_expanded_inputs_and_limits(self):
        m2 = self.root/"m2x3"
        m3 = self.root/"m3x3"
        m2.mkdir()
        m3.mkdir()
        questions,results,history = [],[],[]
        for packet in (1,2,3):
            ids = [f"q{i+20*(packet-1)}" for i in range(1,21)]
            candidates = [question(qid) for qid in ids]
            history.append(dict(packet=packet,questions=candidates,kept=ids[:-1],
                                controls=[batch(str(packet),ids,"blind")]))
            questions.extend(candidates[:-1])
            results.extend(dict(batch(str(packet),ids[:-1],method),packet=packet)
                           for method in ("full-chat","report-only"))
        manual.save_json(m2/"screen.json",history)
        manual.save_json(m2/"questions.json",dict(questions=questions))
        manual.save_json(m2/"answers.json",dict(results=results))
        items,answers,screen = {},{},{}
        for case in ("a","r","d"):
            ids = [f"{case}{i}" for i in range(1,22)]
            items[case] = [question(qid) for qid in ids]
            answers[case] = {m:batch(case,ids,m,True) for m in ("full-chat","report-only","no-context")}
            screen[case] = dict(kept=ids,controls=[answers[case]["no-context"]])
        manual.save_json(m3/"questions.json",items)
        manual.save_json(m3/"answers.json",answers)
        manual.save_json(m3/"screen.json",screen)
        self.assertEqual(manual.export(self.root),(123,30))
        table = manual.collect(self.root)[-1]
        self.assertEqual(table[-1][-2:],(60+57*2+63*3,)*2)
        history[-1]["rejected"] = [{"reason":"bad"}]
        manual.save_json(m2/"screen.json",history)
        with self.assertRaisesRegex(ValueError,"лимит"):
            manual.export(self.root)

    def test_bad_votes_and_aliases(self):
        row = batch("group",["q1"],"full-chat")
        row["grades"]["q1"]["votes"] = [dict(verdict="partial"),dict(verdict="correct")]
        with self.assertRaises(ValueError):
            manual.votes(row,"q1")
        self.assertEqual(manual.shown("D1 и D2 (d9)"),"D1 и D2")
        manual.write_csv(self.root/"sample.csv",[["Вопрос"],["=unsafe"]])
        self.assertEqual(read(self.root/"sample.csv"),[["'=unsafe"]])
