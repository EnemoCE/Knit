# SPDX-License-Identifier: AGPL-3.0-only
import json
import unittest
from unittest.mock import patch

from bench import findings
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions


class Judge:
    def __init__(self):
        self.payload = {}

    async def call(self, kind, key, messages, system, check):
        self.payload[key] = json.loads(messages[-1]["content"])
        if key.startswith("support"):
            result = dict(verdict="supported", missing="")
        else:
            result = dict(matches=[1] if key=="takeaway/1" else [])
        return check(result), key


class Findings(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(":memory:", "test")
        self.addCleanup(self.store.close)
        self.store.new_session()
        q = self.store.ask(1,"Сколько?")
        a = self.store.local_reply(1,"Ответ — два. Посторонний текст.")
        section = Section("Итоги", '<src ref="s1.2" q="Ответ — два.">Два.</src>')
        self.version = Versions(self.store).save(Report("Обзор",(section,)), "v1", "Итог", [q,a])
        self.points = [dict(text="Два.",fragments=self.version.fragments),dict(text="Три.",fragments=())]

    async def test_only_cited_text_and_separate_recall(self):
        judge = Judge()
        with patch("socket.socket.connect",side_effect=AssertionError):
            data = await findings.evaluate(self.store,self.version,self.points,["Два","Четыре"],judge)
        self.assertEqual(judge.payload["support/1"], {"finding":"Два.","fragments":["Ответ — два."]})
        self.assertNotIn("support/2",judge.payload)
        self.assertEqual(judge.payload["takeaway/1"]["findings"],{"1":"Два.","2":"Три."})
        self.assertEqual((data["linked"],data["supported"],data["recovered"]),(.5,.5,.5))
        self.assertEqual(data["findings"][1]["verdict"],"unsupported")
        self.assertNotIn("Посторонний",str(data))

    async def test_no_model_missing_source_and_empty_section(self):
        with self.store.db:
            self.store.db.execute("UPDATE chat_messages SET text='другой' WHERE ref='s1.2'")
        data = await findings.evaluate(self.store,self.version,self.points)
        self.assertEqual(data["linked"],0)
        self.assertIsNone(data["supported"])
        self.assertIsNone(data["recovered"])
        judge = Judge()
        data = await findings.evaluate(self.store,self.version,[],["А","Б"],judge)
        self.assertIsNone(data["supported"])
        self.assertEqual(data["recovered"],0)
        self.assertFalse(judge.payload)

    def test_scoped_product_counts(self):
        db = self.store.db
        db.execute("DROP TABLE IF EXISTS claims")
        db.execute("CREATE TABLE claims(book,kind,author,status)")
        db.executemany("INSERT INTO claims VALUES ('test','finding','model',?)",
                       [(s,) for s in ("accepted","rejected","proposed")])
        db.execute("INSERT INTO claims VALUES ('test','observation','user','accepted')")
        db.execute("INSERT INTO claims VALUES ('other','finding','model','accepted')")
        result = findings.acceptance(self.store)
        self.assertEqual(result["accepted_of_decided"],.5)
        self.assertEqual(result["accepted_of_all"],1/3)

    def test_judge_model_and_output_contract(self):
        db = self.store.db
        db.execute("INSERT INTO model_calls(book,caller,model) VALUES('test','editor','mimo-v2.6-pro')")
        findings.verify_models(self.store)
        db.execute("UPDATE model_calls SET model=? WHERE caller='editor'", (findings.JUDGE,))
        with self.assertRaises(findings.StopRun):
            findings.verify_models(self.store)
        for nums in [[0],[1,1],[True],[2]]:
            with self.assertRaises(ValueError):
                findings.matches(dict(matches=nums),1)
        with self.assertRaises(ValueError):
            findings.support(dict(verdict="correct",missing=""))
