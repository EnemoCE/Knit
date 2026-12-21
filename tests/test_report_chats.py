# SPDX-License-Identifier: AGPL-3.0-only
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from knit.report.chat import request
from knit.report.store import Store
from knit.report.versions import Versions


class Chats(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:", "book")
        self.addCleanup(self.store.close)

    def test_order_and_manual_rename_survive_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "journal.sqlite"
            with closing(Store(path, "a")) as store:
                store.new_session("first")
                store.new_session("second")
                store.ask(1, "Первый")
                store.ask(2, "Второй")
                self.assertTrue(store.rename("first", "Автоматическое", manual=False))
                self.assertTrue(store.rename("first", "Выбранное"))
                self.assertFalse(store.rename("first", "Поздний ответ", manual=False))
            with closing(Store(path, "a")) as store:
                self.assertEqual([row[:3] for row in store.threads()],
                                 [("second", 2, "Второй"), ("first", 1, "Выбранное")])
            with closing(Store(path, "b")) as store:
                self.assertEqual(store.threads(), [])
                self.assertFalse(store.rename("first", "Подмена"))

    def test_replacements_only_in_active_history(self):
        s = self.store
        n = s.new_session()
        q = s.ask(n, "Вопрос")
        old = s.finish(n, q, "m", [], "Первый", {}, 5)
        self.assertEqual(request(s, n, replace_ref=old)[1:], [{"role": "user", "content": "Вопрос"}])
        s.finish(n, q, "m", [], "", {}, 5, "timeout", replace_ref=old)
        self.assertEqual(s.history(n)[-1][0], old)
        new = s.finish(n, q, "m", [], "Второй", {}, 5, replace_ref=old)
        newest = s.finish(n, q, "m", [], "Третий", {}, 5, replace_ref=new)
        self.assertEqual(newest, "s1.4")
        self.assertEqual([m["content"] for m in request(s, n)[1:]], ["Вопрос", "Третий"])
        active = [(q, "user", "Вопрос"), (newest, "assistant", "Третий")]
        self.assertEqual(s.source(q)[1], active)
        self.assertEqual(s.source(q)[1].replaces, new)
        self.assertEqual(s.source(old)[1].replaced_by, newest)
        self.assertEqual(s.source(old)[1].status, "replaced")
        self.assertEqual(s.source(newest)[1], active)
        self.assertEqual(Versions(s).open_source(old),
                         ("Первый", [(q, "user", "Вопрос"), (old, "assistant", "Первый")]))
        with self.assertRaisesRegex(ValueError, "последний ответ"):
            s.finish(n, q, "m", [], "Поздний", {}, 5, replace_ref=old)
        s.ask(n, "Ещё вопрос")
        with self.assertRaises(ValueError):
            s.finish(n, q, "m", [], "Поздний", {}, 5, replace_ref=newest)

    def test_existing_chats_get_question_preview(self):
        s = self.store
        n = s.new_session()
        s.ask(n, "Что  известно\nо дофамине? " + "детали " * 20)
        with s.db:
            s.db.execute("DELETE FROM chat_threads")
        s.migrate_threads()
        old, = s.threads()
        self.assertEqual(old, s.threads()[0])
        self.assertTrue(old[2].startswith("Что известно о дофамине?"))
        self.assertLessEqual(len(old[2]), 48)
        self.assertTrue(old[2].endswith("…"))


class Titles(unittest.IsolatedAsyncioTestCase):
    async def test_title_trigger_and_local_exclusion(self):
        from types import SimpleNamespace
        from knit.report.titles import generate_title

        class Model:
            async def astream(self, messages):
                yield SimpleNamespace(text="Три слова здесь.", response_metadata={
                    "raw_usage": {"cost": 0.01, "prompt_tokens": 23, "completion_tokens": 5}})

        with closing(Store(":memory:")) as s:
            n = s.new_session("abc")
            s.ask(n, "/тетрадь конфиденциально")
            s.local_reply(n, "Частные данные")
            s.ask(n, "Методика")
            s.local_reply(n, "Описание")
            self.assertFalse(await generate_title(s, n, "abc", Model()))
            s.ask(n, "Ограничения")
            s.local_reply(n, "Оговорки")
            self.assertTrue(await generate_title(s, n, "abc", Model()))
            self.assertEqual(s.threads()[0][2], "Три слова здесь")
            row, = s.db.execute("SELECT caller,request,cost_rub,reply_ref FROM model_calls")
            self.assertEqual((row[0], row[2], row[3]), ("title", 0.01, None))
            self.assertNotIn("конфиденциально", row[1])
            self.assertNotIn("Частные", row[1])
            self.assertEqual(len(s.history(n)), 6)
            s.rename("abc", "Свой выбор")
            self.assertFalse(await generate_title(s, n, "abc", Model()))
            self.assertEqual(s.threads()[0][2], "Свой выбор")

    async def test_title_failure_keeps_preview(self):
        from knit.report.titles import generate_title

        class Broken:
            def astream(self, messages):
                raise TimeoutError("sensitive")

        with closing(Store(":memory:")) as s:
            n = s.new_session("abc")
            for q in ["Сравнение", "Уточнение"]:
                s.ask(n, q)
                s.local_reply(n, "Ответ")
            self.assertFalse(await generate_title(s, n, "abc", Broken()))
            self.assertEqual(s.threads()[0][2], "Сравнение")
            self.assertEqual(s.db.execute("SELECT error FROM model_calls").fetchone()[0],
                             "TimeoutError")

    async def test_short_title_retries_on_later_turn(self):
        from types import SimpleNamespace
        from knit.report.titles import generate_title
        class Model:
            async def astream(self, messages):
                yield SimpleNamespace(text=self.title, response_metadata={})
        model = Model()
        with closing(Store(":memory:")) as s:
            n = s.new_session("abc")
            for i in range(2):
                s.finish(n, s.ask(n, str(i)), "m", [], "a", {}, 5)
            model.title = "Один"
            self.assertFalse(await generate_title(s, n, "abc", model))
            s.finish(n, s.ask(n, "третий"), "m", [], "a", {}, 5)
            model.title = "Два слова"
            self.assertTrue(await generate_title(s, n, "abc", model))
            self.assertFalse(await generate_title(s, n, "abc", model))
            self.assertEqual(s.threads()[0][2], "Два слова")


class Sidebar(unittest.IsolatedAsyncioTestCase):
    async def test_history_and_active_search_steps(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from fastapi import HTTPException
        from knit.report.sidebar import History, USER
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                "os.environ", {"KNIT_DB": str(Path(folder)/"db.sqlite")}), patch("knit.report.spend.refresh"):
            history = History()
            await history.update_thread("rejected", name="q", user_id=USER)
            with closing(Store()) as s:
                self.assertEqual(s.sessions(), [])
                n = s.new_session("first")
                ref = s.ask(n, "a")
                s.new_session("second")
                s.ask(2, "b")
                s.new_session("invisible")
                reply = s.finish(n, ref, "m", [], "reply", {}, 5)
                trace = s.db.execute("SELECT trace_id FROM model_calls").fetchone()[0]
                with s.db:
                    s.db.execute("""INSERT INTO tool_calls(book,name,trace_id,span_id,input,output)
                                    VALUES(?, 'search_papers',?,'step','{"query":"D2"}','[]')""",
                                 (s.book, trace))
                self.assertEqual(len(s.threads()), 2)
            paging = SimpleNamespace(first=1, cursor=None)
            filters = SimpleNamespace(search=None)
            page = await history.list_threads(paging, filters)
            self.assertEqual(page.data[0]["id"], "first")
            paging.cursor = "first"
            self.assertEqual((await history.list_threads(paging, filters)).data[0]["id"], "second")
            steps = (await history.get_thread("first"))["steps"]
            self.assertEqual([x["type"] for x in steps], ["user_message", "tool", "tool", "assistant_message"])
            self.assertEqual(steps[1]["name"], "Исследование")
            self.assertFalse(steps[1]["defaultOpen"])
            self.assertEqual(steps[2]["parentId"], steps[1]["id"])
            self.assertFalse(steps[2]["defaultOpen"])
            self.assertIn("D2", steps[2]["name"])
            with closing(Store()) as s:
                s.finish(1, ref, "m", [], "new", {}, 5, replace_ref=reply)
            self.assertEqual(len((await history.get_thread("first"))["steps"]), 2)
            with self.assertRaises(HTTPException) as e:
                await history.delete_thread("first")
            self.assertEqual(e.exception.status_code, 405)


class TokenLabels(unittest.TestCase):
    def test_exact_and_estimated_tokens(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from knit.report.sidebar import tool_content
        with patch("knit.report.token_count._mimo") as loader:
            loader.return_value.encode.return_value = SimpleNamespace(ids=[1, 2, 3])
            title,text = tool_content("open_paper",{},{"ref":"d1","text":"статья","full":True},"mimo-v2.6-pro")
            self.assertEqual(text,"d1 · Полный текст · 3 токена")
            title,text = tool_content("search_papers",{},[dict(title="A",url="https://example.org",
                                abstract="первые слова",abstract_chars=120)],"mimo-v2.6-pro")
            self.assertIn("≈ 30 токенов",text)
            self.assertNotIn("зн.", text)
            self.assertIn("≈",tool_content("open_paper",{},dict(ref="d2", text="text"),"other")[1])
