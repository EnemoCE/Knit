# SPDX-License-Identifier: AGPL-3.0-only
"""The reader sees only the report. Baseline and evidence must match the two journals."""
import csv
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from bench import m1b, m2
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions


class M2(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.dialog, self.out = base/"dialog", base/"out"
        self.report, self.folder = base/"teaching/report-v2.md", base/"m1b"
        self.messages = {f"s{s}.{i}": f"Текст беседы в сессии {s} номер {i}"
                         for s in (1,2) for i in range(1,21)}
        for path in [self.dialog, self.report.parent]:
            with closing(Store(path/"journal.sqlite", "reward-long")) as store:
                with store.db:
                    store.db.executemany("INSERT INTO chat_messages(book,session,num,role,text) VALUES(?,?,?,?,?)",
                                         [(store.book,s,i,"assistant",self.messages[f"s{s}.{i}"])
                                          for s in (1,2) for i in range(1,21)])
                if path == self.report.parent:
                    versions = Versions(store)
                    for i in (0,1):
                        report = Report("Отчёт", (Section("Вывод", "Только результат"),))
                        version = versions.save(report, f"v{i+1}", "", list(self.messages)[20*i:20*(i+1)])
                    self.report.write_text(version.report.render(store.source))
        self.q = dict(id="q1", kind="detail", question="Каков номер?", answer="1", key_points=["1"],
                      sources=[dict(ref="s1.1", quote=self.messages["s1.1"])], wrong_if="")
        self.first = dict(list(self.messages.items())[:20])
        g = dict(verdict="incorrect", error="other", missing="Не назван номер")
        self.grade = dict(**g, votes=[g,g], agree=True)
        self.control = dict(trace="a", grades={"q1":self.grade})
        self.history = [dict(questions=[self.q], controls=[self.control,dict(self.control, trace="b")],
                             kept=["q1"], dropped=[])]
        m1b.save(self.folder/"screen.json", self.history)
        m1b.save(self.folder/"questions.json",dict(questions=[self.q]))
        self.rows = [dict(method=m, context_sha256=m2.digest(m2.transcript(self.messages)),
                          answers=dict(q1="Не знаю"), grades=dict(q1=self.grade), trace=m+"/1",
                          judge_traces=[m+"/judge/1",m+"/judge/2"],
                          ms=1, cached_tokens=0, input_tokens=100, context_tokens=80, cost_rub=1,
                          judge_rub=.1, repeat=1) for m in m2.METHODS]
        with closing(Store(":memory:")) as store:
            m2.export(self.folder,"m1b",store.db,self.history,[self.q],self.rows,"mimo-v2.6-pro")

    def test_require_complete_comparable_baseline(self):
        _, _, full = m2.baseline(self.folder,self.first,self.messages)
        self.assertEqual(full, self.rows[1])
        with self.assertRaises(m2.StopRun):
            m2.baseline(self.folder,self.first,dict(self.messages, extra="Изменённый диалог"))
        with patch.object(m2, "prompt", return_value="Другая инструкция"), self.assertRaises(m2.StopRun):
            m2.baseline(self.folder,self.first,self.messages)
        saved = json.loads((self.folder/"answers.json").read_text())
        m1b.save(self.folder/"answers.json", dict(saved,results=self.rows[:2]))
        with self.assertRaises(m2.StopRun):
            m2.baseline(self.folder,self.first,self.messages)

    def test_partial_requires_ordered_prefix_and_same_inputs(self):
        path = self.folder/"answers.json"
        saved = json.loads(path.read_text())
        def partial():
            return m2.baseline(self.folder,self.first,self.messages,allow_partial_m1b=True)
        path.unlink()
        with self.assertRaises(m2.StopRun):
            partial()
        for n in range(2,len(m2.METHODS)+1):
            m1b.save(path, dict(saved,results=self.rows[:n]))
            self.assertEqual(partial()[2], self.rows[1])
        for indices in ([], [0], [1], [1,0], [0,1,1], [0,1,3], [0,1,2,3,4,0]):
            m1b.save(path, dict(saved,results=[self.rows[i] for i in indices]))
            with self.subTest(indices=indices), self.assertRaises(m2.StopRun):
                partial()
        for change in (dict(prompts={}), dict(reader="other"), dict(judge="other"), dict(dataset_sha256="")):
            m1b.save(path, dict(saved,results=self.rows[:2],**change))
            with self.subTest(change=change), self.assertRaises(m2.StopRun):
                partial()

    def test_partial_needs_two_independent_grades_and_the_original_verdict(self):
        path = self.folder/"answers.json"
        saved = json.loads(path.read_text())
        for change in (dict(judge_traces=["a"]), dict(judge_traces=["a","a"]), dict(repeat=2),
                       dict(context_sha256=""), dict(answers={}), dict(answers={"q1":" "}),
                       dict(grades={}), dict(grades={"q1":dict(self.grade,votes=self.grade["votes"][:1])}),
                       dict(grades={"q1":dict(self.grade,verdict="correct")})):
            m1b.save(path,dict(saved,results=[self.rows[0],dict(self.rows[1],**change)]))
            with self.subTest(change=change), self.assertRaises(m2.StopRun):
                m2.baseline(self.folder,self.first,self.messages,allow_partial_m1b=True)
        # A disagreement is valid when the recorded result is the worse of the two.
        original = self.grade["votes"][0]
        other = dict(verdict="correct",error="none",missing="")
        grade = dict(original, votes=[other,original], agree=False)
        full = dict(self.rows[1], grades={"q1":grade})
        m1b.save(path,dict(saved,results=[self.rows[0],full]))
        self.assertEqual(m2.baseline(self.folder,self.first,self.messages,allow_partial_m1b=True)[2],full)

    def test_pre_p21_journal_is_migrated_only_in_memory(self):
        path = self.report.parent/"journal.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DROP TABLE reports")
            db.execute("DROP INDEX threads_report")
            db.execute("ALTER TABLE chat_threads DROP COLUMN report")
            for name in ("report_versions","report_fragments"):
                db.execute(f"ALTER TABLE {name} DROP COLUMN book")
                db.execute(f"ALTER TABLE {name} RENAME COLUMN report_id TO book")
        before = path.read_bytes()
        text, note = m2.verified_report(self.dialog,self.report,self.messages,[self.q])
        self.assertEqual(text,self.report.read_text())
        self.assertIn("40 реплик",note)
        self.assertEqual(path.read_bytes(),before)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE report_versions SET triggers='[]' WHERE number=2")
        with self.assertRaisesRegex(m2.StopRun, "обе сессии"):
            m2.verified_report(self.dialog,self.report,self.messages,[self.q])

    def test_reject_stale_report_and_unseen_quote(self):
        with self.assertRaises(m2.StopRun):
            m2.verified_report(self.dialog,self.report,self.messages,
                               [dict(sources=[dict(ref="s1.1",quote="не было")])])
        self.report.write_text("Изменённый отчёт")
        with self.assertRaises(m2.StopRun):
            m2.verified_report(self.dialog,self.report,self.messages,[self.q])

    async def test_report_only_and_no_new_chat_call(self):
        args = SimpleNamespace(dialog=self.dialog, m1b=self.folder, report=self.report, max_rub=None)
        with (patch.object(m2, "load_dialog", return_value=(self.first, self.messages, [], [])),
              patch.object(m2, "model_client", return_value=SimpleNamespace(model_name="mimo-v2.6-pro")) as client,
              patch.object(m2, "OUT", self.out), patch.object(m2, "RUN", self.out),
              patch.object(m2, "tokenizer"), patch.object(m2, "OpenPilot", autospec=True) as pilot,
              patch.object(m2, "measured", return_value=dict(self.rows[1],method="report-only"))):
            await m2.run(args)
            client.assert_not_called()
            path = self.folder/"answers.json"
            saved = json.loads(path.read_text())
            m1b.save(path, dict(saved,results=self.rows[:2]))
            with self.assertRaises(m2.StopRun):
                await m2.run(args)
            args.allow_partial_m1b = True
            await m2.run(args)
            client.assert_not_called()
            args.max_rub = 100
            await m2.run(args)
            pilot.return_value.read.assert_awaited_once_with("report-only", self.report.read_text(), [self.q], 1)
        with (self.out/"questions.csv").open() as file:
            data = list(csv.DictReader(file))
        self.assertEqual([r["method"] for r in data], ["full-chat","report-only"])
        self.assertEqual(data[0]["trace_id"], "full-chat/1")
