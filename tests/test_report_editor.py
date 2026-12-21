# SPDX-License-Identifier: AGPL-3.0-only
import asyncio
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessageChunk

from knit.report.editor import edit, inputs
from knit.report.store import Store
from knit.report.versions import Versions


def write(body, key="new"):
    return {"id":"tool", "name":"write_section", "args":{"title":"Итоги", "body":body, "id":key}}


class Model:
    model_name, temperature, extra_body = "test", 1, {"max_tokens": 131072}

    def __init__(self, *answers):
        self.answers = iter(answers)
        self.requests = []

    async def astream(self, messages, tools):
        self.requests.append(messages.copy())
        value = next(self.answers)
        if value is None:
            await asyncio.sleep(2)
        call = isinstance(value, dict)
        yield AIMessageChunk(content="" if call else value, tool_calls=[value] if call else [],
                             response_metadata=dict(raw_usage=dict(cost=.25),
                                                    finish_reason="tool_calls" if call else "stop"))


class EditorTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.session = self.store.new_session()
        self.refs = [self.store.ask(1, 'Текст <src ref="s9.9">', [('notes', 'новые данные')]),
                     self.store.local_reply(1, "Начало и конец")]
        self.versions = Versions(self.store)

    async def run_model(self, model, key="first", **kwargs):
        return await edit(self.store, model, self.refs, key, **kwargs)

    async def test_validation_retry_journal_and_duplicate(self):
        model = Model(write('<src ref="s1.2" q="нет">текст</src>'),
                      write('<src ref="s1.2" q="Начало">Отсюда</src> <src ref="d1" q="данные">Данные</src>'), "Добавлены итоги")
        with patch.dict("os.environ", {"KNIT_API_KEY":"fake-never-log-this"}):
            v = await self.run_model(model)
        self.assertIn("не найдена", model.requests[1][-1]["content"])
        self.assertIn("&lt;src", model.requests[0][-1]["content"])
        self.assertIn("[d1]", model.requests[0][-1]["content"])
        self.assertEqual((v.number, v.cost_rub, v.triggers), (1, .75, tuple(self.refs)))
        self.assertEqual(v, await self.run_model(model))
        self.assertEqual(len(self.versions.history()), 1)
        self.assertEqual(self.store.db.execute("SELECT outcome FROM tool_calls").fetchall(),
                         [("rejected",), ("ok",)])
        self.assertNotIn("fake-never-log-this", "\n".join(self.store.db.iterdump()))
        self.assertIn('"version": 1', self.store.db.execute(
            "SELECT state_written FROM model_calls ORDER BY rowid DESC").fetchone()[0])

    async def test_skip(self):
        self.assertIsNone(await self.run_model(Model("Без изменений: спасибо")))
        self.assertIsNone(await self.run_model(Model()))
        self.assertFalse(self.versions.history())

    async def test_rollback_on_limit_timeout_or_invalid_end(self):
        v = await self.run_model(Model(write("А"), "Добавлена А"))
        with self.assertRaises(RuntimeError):
            await self.run_model(Model(write('<src ref="s7.1">Б</src>')), "second", steps=1)
        with self.assertRaises(TimeoutError):
            await self.run_model(Model(None), "timeout", seconds=.01)
        with self.assertRaises(ValueError):
            await self.run_model(Model(write('<src ref="s3.2">Б</src>'), "Добавлена Б","Добавлена Б"), "bad")
        self.assertEqual(self.versions.get(), v)

    async def test_outline(self):
        v = await self.run_model(Model(write("Длинный текст " * 100),
                                       write('<src ref="s1.2">Есть связь</src>'), "Два раздела"))
        messages, ids, _ = inputs(self.store, v.report, self.refs, 1)
        self.assertEqual(ids, {"sec-2"})
        self.assertLess(messages[-1]["content"].count("Длинный"), 20)
        read = dict(id="r", name="read_section", args={"id":"sec-1"})
        v2 = await self.run_model(Model(read, write("Иное", "sec-1"), "Правка"), "short", threshold=1)
        self.assertEqual(v2.report.sections[0].body,"Иное")

    async def test_catch_up_then_batch_across_sessions_and_replace(self):
        from knit.report.report_queue import configure, drain
        store = self.store
        store.ask(1, "/тетрадь вопрос")
        store.local_reply(1, "Локальный")
        store.ask(1, "Второй")
        store.local_reply(1, "Ответ")
        configure(store, batch=2, start=True)
        client = Model(write("А"), "Один", write("Б"), "Два", write("В"), "Три", write("Г"), "Четыре")
        await asyncio.gather(drain(store, lambda: client), drain(store, lambda: client))
        self.assertEqual(len(self.versions.history()), 2)
        from knit.report import reports
        session = store.new_session("second")
        self.assertEqual(reports.bind(store,"second",store.book),0)
        store.ask(session, "Третий")
        store.local_reply(session, "Ответ 3")
        await drain(store, lambda: client)
        self.assertEqual(len(self.versions.history()), 2)
        q = store.ask(session, "Четвёртый")
        a = store.local_reply(session, "Ответ 4")
        await drain(store, lambda: client)
        self.assertEqual(self.versions.get().triggers, ("s2.1","s2.2","s2.3","s2.4"))
        store.finish(session, q, "test", [], "Другой", {}, 1, replace_ref=a)
        await drain(store, lambda: client)
        self.assertIn("s2.4 заменён на s2.5", client.requests[-2][-1]["content"])
        self.assertEqual(self.versions.get().triggers, ("s2.3","s2.5"))

    async def test_table_requires_one_source_block(self):
        table = "| Сон | Выборка |\n|---|---|\n| ночь | 412 |"
        model = Model(write(table), write(f'<src ref="s1.2">\n\n{table}\n\n</src>'), "Добавлено сравнение")
        result = await self.run_model(model)
        self.assertIn("Таблица без общей ссылки",model.requests[1][-1]["content"])
        self.assertEqual(len(result.fragments),1)

    async def test_invalid_new_section_cannot_hide_behind_another(self):
        second = write("Хороший раздел")
        second["args"]["title"]="Другое"
        with self.assertRaises(ValueError):
            await self.run_model(Model(write('<src ref="s1.2">.</src>'),second,"Всё хорошо","Всё хорошо"))
        self.assertIsNone(self.versions.get())

    async def test_report_title_is_validated_and_saved_with_sections(self):
        def title(value):
            return dict(id="title", name="set_title", args={"title":value})
        model = Model(title("Две\nстроки"), title("Сон и память"), write("Факт"), "Есть данные")
        version = await self.run_model(model)
        self.assertIn("заголовок",model.requests[1][-1]["content"])
        self.assertEqual(version.report.title, "Сон и память")
        self.assertEqual(version.number, 1)

    async def test_correction_and_resume(self):
        bad = write('<src ref="s3.9">Ошибка</src>')
        model = Model(bad, "Завершено",write("Исправлено"),"Добавлен раздел")
        result = await self.run_model(model)
        self.assertIn("Отклонённые",model.requests[2][-1]["content"])
        self.assertEqual(result.number,1)
        with self.assertRaises(RuntimeError):
            await self.run_model(Model(write("Новые данные"), ""), "limit", steps=2)
        continued = Model("Новые данные сохранены")
        v = await self.run_model(continued, "continue", resume="limit")
        self.assertIn("Новые данные",continued.requests[0][-1]["content"])
        self.assertEqual((v.number,v.report.sections[-1].body),(2,"Новые данные"))

    async def test_skip_twice_failed_then_retry(self):
        from knit.report.report_queue import configure, drain, failures, pending
        configure(self.store,start=True)
        self.store.ask(1,"Дальше")
        self.store.local_reply(1,"Ответ")
        model = Model("", "", write("Второй"), "Добавлен второй", write("Первый"), "Восстановлен")
        with self.assertRaises(RuntimeError):
            await drain(self.store,lambda:model)
        await drain(self.store,lambda:model)
        self.assertEqual(self.versions.get().triggers, ("s1.3","s1.4"))
        failed = failures(self.store,list(pending(self.store)))
        self.assertEqual(failed[tuple(self.refs)][0],2)
        await drain(self.store,lambda:model,retry=True)
        self.assertFalse(list(pending(self.store)))

    async def test_article_preview_and_full_open(self):
        store=self.store
        q=store.ask(1,"статья",[("work","A"*3000+"Конец")])
        a=store.local_reply(1,"Принято")
        client=Model(dict(name="open_source",id="open",args={"ref":"d2"}),"Без изменений: повтор")
        await edit(store,client,[q,a],"preview")
        self.assertNotIn("Конец",client.requests[0][-1]["content"])
        self.assertIn("Конец",client.requests[1][-1]["content"])

    async def test_second_interruption_keeps_the_whole_draft(self):
        with self.assertRaises(RuntimeError):
            await self.run_model(Model(write("А"), ""), "one", steps=2)
        with self.assertRaises(RuntimeError):
            await self.run_model(Model(write("Б"), ""), "two", resume="one", steps=2)
        result = await self.run_model(Model("Добавлены оба раздела"), "three", resume="two")
        self.assertEqual([s.body for s in result.report.sections], ["А","Б"])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0],2)

    async def test_limit_with_valid_draft_publishes(self):
        result = await self.run_model(Model(write("А")), steps=1)
        self.assertIn("Добавлены разделы",result.change)
        self.assertEqual(len(result.report.sections),1)

    async def test_one_response_with_finish_and_order(self):
        from knit.report.versions import Section, Report
        self.versions.save(Report("Отчёт",(Section("Раз","А"),Section("Два","Б"))),"seed","Старт",self.refs)
        class Batch(Model):
            async def astream(self, messages, tools):
                assert "finish" in {t["function"]["name"] for t in tools}
                first = write("В")
                first["args"]["after"]="sec-1"
                yield AIMessageChunk(content="",tool_calls=[first,write("Г"),dict(
                    id="f",name="finish",args={"summary":"Добавлены два раздела"})],
                    response_metadata={"finish_reason":"tool_calls"})
        v=await self.run_model(Batch(),steps=1)
        self.assertEqual([s.body for s in v.report.sections], ["А","В","Г","Б"])
        self.assertEqual(self.store.db.execute("SELECT steps FROM editor_runs").fetchone()[0],1)

    async def test_reject_existing_address_only_outside_attributes(self):
        bad = write("В материале d1 и ответе s1.2")
        good = write('D2-рецепторы, d777 <src ref="d1" q="новые данные">Факт</src>')
        client = Model(bad,good,dict(id="f",name="finish",args={"summary":"Готово"}))
        v=await self.run_model(client)
        self.assertIn("служебный адрес",client.requests[1][-1]["content"])
        self.assertEqual(len(v.report.sections),1)
        self.assertIn("D2-рецепторы",v.report.sections[0].body)

    async def test_failed_write_finish_and_retry(self):
        class Batch(Model):
            async def astream(self, messages, tools):
                self.requests.append(messages.copy())
                finish=dict(id="f",name="finish",args={"summary":"Два раздела"})
                wrong=write("см. s1.2")
                wrong["args"]["title"]="Б"
                fix=write("Второй")
                fix["args"]["title"]="Б"
                batch=[write("Первый"),wrong,finish] if len(self.requests)==1 else [fix,finish]
                yield AIMessageChunk(content="",tool_calls=batch,response_metadata={"finish_reason":"tool_calls"})
        model=Batch()
        v=await self.run_model(model,steps=2)
        self.assertEqual([s.body for s in v.report.sections],["Первый","Второй"])
        self.assertIn("служебный адрес s1.2", model.requests[1][-2]["content"])
        self.assertEqual(len(self.versions.history()),1)

    async def test_unchanged_finish(self):
        result=await self.run_model(Model(dict(id="f",name="finish",args={"summary":"Без изменений: повтор"})))
        self.assertIsNone(result)
