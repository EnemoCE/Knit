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
                self.assertTrue(store.rename("first", "Автоматическое", manual=False))
                self.assertTrue(store.rename("first", "Выбранное"))
                self.assertFalse(store.rename("first", "Поздний ответ", manual=False))
            with closing(Store(path, "a")) as store:
                self.assertEqual([row[:3] for row in store.threads()],
                                 [("second", 2, "Новый чат"), ("first", 1, "Выбранное")])
            with closing(Store(path, "b")) as store:
                self.assertEqual(store.threads(), [])
                self.assertFalse(store.rename("first", "Подмена"))

    def test_replacements_only_in_active_history(self):
        s = self.store
        n = s.new_session()
        q = s.ask(n, "Вопрос")
        old = s.finish(n, q, "m", [], "Первый", {}, 5)
        self.assertEqual(request(s, n, replace_ref=old)[1:], [{"role":"user","content":"Вопрос"}])
        s.finish(n, q, "m", [], "", {}, 5, "timeout", replace_ref=old)
        self.assertEqual(s.history(n)[-1][0], old)
        new = s.finish(n, q, "m", [], "Второй", {}, 5, replace_ref=old)
        newest = s.finish(n, q, "m", [], "Третий", {}, 5, replace_ref=new)
        self.assertEqual(newest, "s1.4")
        self.assertEqual([m["content"] for m in request(s, n)[1:]], ["Вопрос", "Третий"])
        self.assertEqual(s.source(q)[1], s.history(n))
        self.assertEqual(s.source(newest)[1], s.history(n))
        self.assertEqual(Versions(s).open_source(old),
                         ("Первый", [(q, "user", "Вопрос"), (old, "assistant (заменён)", "Первый")]))
        with self.assertRaisesRegex(ValueError, "последний ответ"):
            s.finish(n, q, "m", [], "Поздний", {}, 5, replace_ref=old)
        s.ask(n, "Ещё вопрос")
        with self.assertRaises(ValueError):
            s.finish(n, q, "m", [], "Поздний", {}, 5, replace_ref=newest)
