# SPDX-License-Identifier: AGPL-3.0-only
"""Offline synthetic controls for the 60-turn M2, independent of all M1 files."""
import csv
import json
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from bench import calibrate, m2x3 as x
from bench.judge import combine
from bench.m2x3_papers import EuropePMC, Papers
from knit.report import journal
from knit.report.versions import Report, Section


class FakePilot:
    def __init__(self):
        self.exam = []
        self.reads = []
        self.store = x.Store(":memory:")

    async def call(self,kind,key,messages,instruction,check):
        self.exam.append(key)
        packet = int(key.split("/")[1])
        session = packet*2-1
        questions = [dict(kind="detail",question=f"Каков итог {packet}, пункт {i}?",answer="Пять.",
                     key_points=["Пять"], wrong_if="", sources=[dict(ref=f"s{session}.2",
                     quote="Получено пять публикаций в выборке")]) for i in range(20)]
        return check(dict(questions=questions)),key

    async def read(self,method,context,questions,repeat):
        self.reads.append((method,context,repeat))
        answers, grades = {}, {}
        wrong = dict(verdict="incorrect",error="other",missing="Нет ответа")
        correct = dict(verdict="correct",error="none",missing="")
        for i,q in enumerate(questions):
            # One positive vote on the second blind read must suffice to exclude a question.
            drop = method.endswith("/blind") and repeat==2 and i < (11 if method=="m2x3/1/1/blind" else 1)
            grades[q["id"]] = combine(wrong,correct if drop else wrong)
            answers[q["id"]] = "Нет"
        with self.store.db:
            for trace in (f"{method}/{repeat}",method+"/a",method+"/b"):
                self.store.db.execute("INSERT INTO model_calls(trace_id,elapsed_ms,cost_rub) VALUES(?,10,1)",(trace,))
        return dict(method=method,trace=f"{method}/{repeat}",answers=answers,repeat=repeat,
                    grades=grades,context_tokens=len(context),judge_traces=[method+"/a",method+"/b"])


class M2x3(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        paths = patch.multiple(x, DIALOG=base/"calibration"/x.BOOK, RUN=base/"run", OUT=base/"out")
        paths.start()
        self.addCleanup(paths.stop)
        x.save(x.DIALOG/"manifest.json",dict(protocol="m2x3",agenda_sha=x.digest(x.PLAN.read_text()),plan_exchanges=60,
                                                 model="mimo-v2.6-pro"))
        with closing(x.Store(x.DIALOG/"journal.sqlite",x.BOOK)) as s:
            s.db.execute("CREATE TABLE exchanges(n,session,ref,trace_id,done_ms)")
            for n in range(1,61):
                if n%10 == 1:
                    session = s.new_session()
                ref = s.ask(session,f"Вопрос {n}")
                meta = journal.metadata(str(n),[],temperature=1,max_tokens=100,started_ms=1)
                s.finish(session,ref,"mimo-v2.6-pro",[],f"Получено пять публикаций в выборке {n}",
                         {"cost":1},1,meta=meta)
                with s.db:
                    s.db.execute("INSERT INTO exchanges VALUES (?,?,?,?,1)",(n,session,ref,str(n)))
            with s.db:
                s.db.execute("INSERT INTO chat_papers(book,num,abstract) VALUES(?,1,'Результаты')",(x.BOOK,))
                s.db.execute("INSERT INTO tool_calls(book,name,trace_id,output) VALUES(?,'search_papers','1','[{}]')",
                             (x.BOOK,))
                s.db.execute("INSERT INTO tool_calls(book,name,trace_id,output) VALUES(?,'open_paper','1',?)",
                             (x.BOOK,json.dumps(dict(ref='d1',text='Результаты'))))
        self.messages = x.source(x.DIALOG)
        self.assertEqual(len(self.messages),120)

    async def test_source_and_incremental_report_no_future_replies(self):
        seen = []
        async def edit(store,client,refs,operation,**kwargs):
            seen.append(store.db.execute("SELECT count(*) FROM chat_messages").fetchone()[0])
            self.assertEqual(refs,list(self.messages)[seen[-1]-20:seen[-1]])
            self.assertEqual(kwargs["before_request"].maximum,Decimal(50))
            version = x.Versions(store).save(Report("Обзор",(Section("Итог","Вывод"),)),operation,"",refs)
            with store.db:
                store.db.execute("INSERT INTO editor_runs(report_id,operation,triggers,outcome,version) "
                                 "VALUES(?,?,?,'ok',?)",(store.book,operation,json.dumps(refs),version.number))
        out = x.RUN/"editor"
        with patch.object(x.editor,"edit",side_effect=edit):
            first = await x.prepare(x.DIALOG,self.messages,out,None,None,Decimal(50))
            second = await x.prepare(x.DIALOG,self.messages,out,None,None,Decimal(50))
        self.assertEqual(seen,[20,40,60,80,100,120])
        self.assertEqual(first,second)
        self.assertEqual(first[1].chat,sum(map(len,self.messages.values())))
        (out/"report.md").write_text("Другая версия")
        with self.assertRaises(x.StopRun):
            x.verified(self.messages,out)

    async def test_three_batches_two_arms_two_controls_and_two_votes(self):
        pilot = FakePilot()
        self.addCleanup(pilot.store.close)
        size = x.report_size.Size(100,50,0)
        await x.evaluate(pilot,self.messages,"Готовый отчёт",size,x.OUT)
        self.assertEqual(len(pilot.exam),4)
        self.assertEqual([r for _,c,r in pilot.reads if not c],[1,2]*4)
        self.assertEqual([c for _,c,r in pilot.reads if c],[x.transcript(self.messages),"Готовый отчёт"]*3)
        questions = json.loads((x.OUT/"questions.json").read_text())["questions"]
        self.assertEqual(len(questions),57)
        self.assertEqual({q["id"] for q in questions},{f"q{i}" for i in range(1,61) if i not in (1,21,41)})
        rows = json.loads((x.OUT/"answers.json").read_text())["results"]
        self.assertEqual(len(rows),6)
        for group, row in zip([1,1,2,2,3,3],rows):
            self.assertEqual(row["packet"],group)
            self.assertEqual(len(row["grades"]),19)
        with (x.OUT/"questions.csv").open() as f:
            self.assertEqual(len(list(csv.DictReader(f))),114)
        self.assertIn("50 %",(x.OUT/"summary.md").read_text())

    def test_limit_counts_past_cost_and_unknowns_once(self):
        extra = x.RUN/"editor"/"journal.sqlite"
        with closing(x.Store(extra,x.BOOK)) as s:
            s.finish(None,"request","mimo-v2.6-pro",[],"",{"cost":3},1,caller="editor")
            meta = journal.metadata("missing",[],temperature=1,max_tokens=100,started_ms=1)
            s.finish(None,"request","mimo-v2.6-pro",[],"",{},1,"timeout",meta=meta,caller="editor")
            held = x.unknown_reserve(s.db)
        self.assertGreater(held,0)
        self.assertEqual(x.remaining(Decimal(1500)),Decimal(1437)-held)
        self.assertEqual(x.remaining(Decimal(1500),[extra]),Decimal(1440))
        for bad in (Decimal(63),Decimal(1501),Decimal("NaN")):
            with self.assertRaises(x.StopRun):
                x.remaining(bad)
        with closing(x.Store(x.DIALOG/"journal.sqlite",x.BOOK)) as s, s.db:
            s.db.execute("UPDATE exchanges SET done_ms=NULL WHERE n=60")
        with self.assertRaises((x.StopRun,ValueError)):
            x.source(x.DIALOG)

    def test_partial_open_requires_both_search_and_returned_abstract(self):
        with closing(x.Store(":memory:",x.BOOK)) as store, store.db as db:
            db.execute("INSERT INTO chat_papers(book,num,abstract) VALUES(?,1,'Результаты')",(x.BOOK,))
            db.execute("INSERT INTO tool_calls(book,name,trace_id,output) VALUES(?,'search_papers','a','[]')",
                       (x.BOOK,))
            db.execute("""INSERT INTO tool_calls(book,name,trace_id,output,outcome,error)
                VALUES(?,'open_paper','a',?,'partial','ReadTimeout')""",
                       (x.BOOK,json.dumps(dict(ref="d1",text="Заголовок"))))
            self.assertFalse(calibrate.opened_abstract(db))
            db.execute("UPDATE tool_calls SET output=? WHERE name='open_paper'",
                       (json.dumps(dict(ref="d1",text="Заголовок\nРезультаты")),))
            self.assertTrue(calibrate.opened_abstract(db))
            db.execute("UPDATE tool_calls SET error='HTTP_503' WHERE name='search_papers'")
            self.assertFalse(calibrate.opened_abstract(db))

    async def test_complete_source_is_not_regenerated(self):
        with patch.object(x,"dialogue") as dialogue, patch.object(x,"follow") as follow:
            await x.run("all",Decimal(1500))
            dialogue.assert_not_awaited()
            follow.assert_awaited_once_with(Decimal(1500))

    async def test_openalex_fallback_and_resume_without_repeating_search(self):
        source = Papers(x.DIALOG)
        key = "openalex:W100"
        paper = dict(id=key,source="openalex",title="Анализ публикаций",abstract="Результат")
        source.alternate.hits[key] = paper
        with (patch.object(EuropePMC,"search_papers",side_effect=TimeoutError) as primary,
              patch.object(source.alternate,"search",return_value=[paper]) as alternative):
            self.assertEqual(await source.search_papers("TITLE_ABS:review",5),[paper])
            alternative.assert_awaited_once_with("review",5)
            await source.search_papers("review",5)
            primary.assert_awaited_once()
        with patch.dict("os.environ",{"KNIT_ALLOW_REMOTE":"1"}):
            self.assertEqual(await Papers(x.DIALOG).open_paper(key),paper)
        with patch.object(EuropePMC,"search_papers",return_value=[{"id":"MED:1"}]):
            self.assertEqual((await Papers(x.DIALOG).search_papers("review"))[0]["source"],"europepmc")

    def test_preflight_cannot_substitute_for_a_source_in_the_dialogue(self):
        with closing(x.Store(x.DIALOG/"journal.sqlite",x.BOOK)) as store, store.db as db:
            db.execute("UPDATE tool_calls SET error='HTTP_503' WHERE name='search_papers'")
        with self.assertRaisesRegex(x.StopRun,"успешного поиска"):
            x.source(x.DIALOG)

    async def test_transient_retries_reset_only_after_progress(self):
        attempts = []
        async def unstable():
            attempts.append(1)
            if len(attempts) < 5:
                raise x.StopRun("OpenAIConnectionError")
            return True
        with patch("asyncio.sleep"):
            self.assertTrue(await x.resume(unstable,lambda:len(attempts)//3))
            attempts.clear()
            with self.assertRaises(x.StopRun):
                await x.resume(unstable)
            self.assertEqual(len(attempts),3)
