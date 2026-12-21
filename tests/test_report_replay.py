# SPDX-License-Identifier: AGPL-3.0-only
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from bench.replay_editor import replay
from knit.report.store import Store
from tests.test_report_editor import Model, write


class ReplayTest(unittest.IsolatedAsyncioTestCase):
    async def test_replay_prefix_resume_and_isolation(self):
        with TemporaryDirectory() as tmp:
            src = Path(tmp)/"source"
            out = Path(tmp)/"out"
            path = src/"journal.sqlite"
            with closing(Store(path,"test")) as s:
                s.db.execute("CREATE TABLE exchanges(n,session,ref,trace_id TEXT,done_ms)")
                for i in [1,2]:
                    session = s.new_session()
                    ref = s.ask(session,"Вопрос", [(f"doc{i}", f"Материал {i}")])
                    s.local_reply(session,f"Ответ {i}")
                    with s.db:
                        s.db.execute("INSERT INTO exchanges VALUES (?,?,?,?,1)",(i,session,ref,i))
                        s.db.execute("INSERT INTO model_calls(book,caller,trace_id,reply_ref) VALUES ('test','chat',?,?)",
                                     (str(i),f"s{i}.2"))
            before = path.read_bytes()
            model = Model(write('<src ref="d1" q="Материал 1">Факт</src>'),"Добавлен раздел","Без изменений")
            async def run(count):
                await replay(src, out, count, client_factory=lambda: model)
            with self.assertRaises(ValueError):
                await replay(src,src,1)
            with self.assertRaises(ValueError):
                await run(3)
            await run(1)
            self.assertTrue((out/"report-v1.md").exists())
            with closing(Store(out/"journal.sqlite","test")) as dest:
                self.assertEqual(dest.sessions(),[1])
                with self.assertRaises(ValueError):
                    dest.source("d2")
                self.assertEqual(dest.source("d1")[0],"Материал 1")
            await run(2)
            await run(2)
            self.assertEqual(len(model.requests),3)
            self.assertEqual(before,path.read_bytes())
            with self.assertRaises(ValueError):
                await run(1)
