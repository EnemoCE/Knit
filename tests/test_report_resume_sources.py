# SPDX-License-Identifier: AGPL-3.0-only
"""Manual recovery after interrupted reads. All calls and journals are synthetic."""
import asyncio
import json
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessageChunk

from knit.report import editor, rebuild, wishes
from knit.report.store import Store
from knit.report.versions import Report, Versions
from tests.test_report_editor import write


class OpenAIConnectionError(Exception):
    pass


def read(key, ref):
    return dict(name="open_source", id=key, args={"ref":ref})


class Script:
    model_name, temperature, extra_body = "test", 1, {}

    def __init__(self, *steps):
        self.steps = iter(steps)
        self.requests = []

    async def astream(self, messages, tools):
        self.requests.append(messages.copy())
        value = next(self.steps)
        if value is None:
            yield AIMessageChunk(content="оборванный текст")
            raise OpenAIConnectionError
        calls = value if isinstance(value,list) else []
        yield AIMessageChunk(content="" if calls else value, tool_calls=calls,
                             response_metadata=dict(finish_reason="tool_calls" if calls else "stop"))


class ResumeSources(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        jobs = patch.dict(rebuild._jobs, clear=True)
        jobs.start()
        self.addCleanup(jobs.stop)

    def fresh(self):
        self.store = Store(":memory:", "book")
        self.addCleanup(self.store.close)
        self.store.new_session()
        self.refs = [self.store.ask(1,"Вопрос",[("sample","Материал")]),self.store.local_reply(1,"Ответ")]
        self.versions = Versions(self.store)

    async def interrupt(self, *steps):
        script = Script(*steps, None)
        with self.assertRaisesRegex(RuntimeError, "OpenAIConnectionError"):
            await editor.edit(self.store,script,self.refs,"old",network_retries=0)
        self.assertIsNone(self.versions.get())
        return script.requests[-1]

    async def repeat(self, script):
        with patch.object(rebuild,"model_client",return_value=script):
            rebuild.start(self.store)
            job = rebuild._jobs[rebuild._key(self.store)]
            await asyncio.wait_for(asyncio.gather(job.task,return_exceptions=True),1)
            return job.error

    async def test_complete_pairs_survive_two_breaks_without_automatic_retry(self):
        self.fresh()
        previous = await self.interrupt([read("one","s1.1"),read("two","s1.2")],
                                        [read("three","d1")])
        self.assertEqual(len(previous),7)
        lost = Script(None)
        self.assertTrue(await self.repeat(lost))
        self.assertEqual(lost.requests,[previous])
        self.assertIsNone(self.versions.get())
        fixed = Script([write("Готово")],"Итог")
        self.assertFalse(await self.repeat(fixed))
        self.assertEqual(fixed.requests[0],previous)
        self.assertEqual(self.versions.get().number,1)
        self.assertEqual(self.store.db.execute(
            "SELECT count(*) FROM tool_calls WHERE name='open_source'").fetchone()[0],3)

    async def test_repeat_of_an_existing_publication_keeps_original_base(self):
        self.fresh()
        self.versions.save(Report("Доступная версия", ()), "first", "Готово", self.refs)
        failed = Script([read("source","d1")], None)
        with self.assertRaisesRegex(RuntimeError, "OpenAIConnectionError"):
            await editor.edit(self.store, failed, self.refs, "repeat:0:1:failed",
                              repeat_base=0, network_retries=0)
        fixed = Script([write("Готово")], "Итог")
        self.assertFalse(await self.repeat(fixed))
        self.assertEqual(fixed.requests[0], failed.requests[-1])
        self.assertEqual(self.versions.get().number, 2)

    async def test_partial_draft_or_changed_inputs_start_normally(self):
        for reason in ("write","wishes","model","version","source","pair","duplicate","truncated",
                       "validation","triggers","report","temperature"):
            with self.subTest(reason=reason):
                self.fresh()
                steps = [[read("one","s1.1"),read("two","s1.2")]]
                if reason=="write":
                    steps.append([write("Старый черновик")])
                request = await self.interrupt(*steps)
                script = Script([write("Готово")],"Итог")
                db = self.store.db
                if reason=="wishes":
                    wishes.save(self.store,"Короче")
                elif reason=="model":
                    script.model_name = "other"
                elif reason=="temperature":
                    script.temperature = 0.5
                elif reason=="version":
                    self.versions.save(Report("Новая основа",()),"v1","Обновление",[])
                elif reason in ("pair","duplicate","truncated","source"):
                    if reason=="pair":
                        request[3] = dict(request[3],tool_call_id="wrong")
                    elif reason=="duplicate":
                        request[2]["tool_calls"][1]["id"] = request[4]["tool_call_id"] = "one"
                    elif reason=="truncated":
                        request.pop()
                    else:
                        request[4] = dict(request[4],content='{"text":"Чужие данные"}')
                    with db:
                        db.execute("UPDATE model_calls SET request=? WHERE error IS NOT NULL",
                                   (json.dumps(request),))
                elif reason=="validation":
                    with db:
                        db.execute("UPDATE model_calls SET error='invalid_response' WHERE error IS NOT NULL")
                elif reason=="triggers":
                    refs = [self.store.ask(1,"Иное"),self.store.local_reply(1,"Иной ответ")]
                    with db:
                        db.execute("UPDATE editor_runs SET triggers=?",(json.dumps(refs),))
                elif reason=="report":
                    with db:
                        db.execute("""UPDATE model_calls SET state_read=json_set(state_read,'$.report_id','other')""")
                self.assertFalse(await self.repeat(script))
                self.assertEqual(len(script.requests[0]),2)
                self.assertEqual(self.versions.get().report.sections[-1].body,"Готово")

    async def test_normal_editor_retry_does_not_inherit_manual_context(self):
        self.fresh()
        await self.interrupt([read("one","s1.2")])
        normal = Script([write("Готово")],"Итог")
        await editor.edit(self.store,normal,self.refs,"new",resume="old")
        self.assertEqual(len(normal.requests[0]),2)
