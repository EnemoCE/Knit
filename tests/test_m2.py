# SPDX-License-Identifier: AGPL-3.0-only
"""The reader sees only the report. Baseline and evidence must match the two journals."""
import csv
import json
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
            args.max_rub = 100
            await m2.run(args)
            pilot.return_value.read.assert_awaited_once_with("report-only", self.report.read_text(), [self.q], 1)
        with (self.out/"questions.csv").open() as file:
            data = list(csv.DictReader(file))
        self.assertEqual([r["method"] for r in data], ["full-chat","report-only"])
        self.assertEqual(data[0]["trace_id"], "full-chat/1")
