# SPDX-License-Identifier: AGPL-3.0-only
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch

from knit.report import dashboard, journal
from knit.report.editor import edit
from knit.report.replay import replay
from knit.report.store import Store
from tests.test_report_editor import Model, write


class Dashboard(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "journal.sqlite"
        self.store = Store(self.path, "demo")
        self.addCleanup(self.store.close)
        self.store.new_session()

    def pair(self, trace):
        q = self.store.ask(1, "private question", [("secret", "private notes")])
        meta = journal.metadata(trace, [], temperature=1, max_tokens=50, started_ms=1000)
        a = self.store.finish(1, q, "test", [], "private answer", dict(cost=1), 200, ttft_ms=70, meta=meta)
        return [q, a]

    def metrics(self, **filters):
        with closing(dashboard.journal(self.path)) as db:
            return dashboard.metrics(db, **filters)

    def test_chat_only_journal_and_filters(self):
        self.pair("only")
        data = self.metrics(book="demo")
        self.assertEqual(data["chat"], [(70, 200)])
        self.assertEqual(data["requests"], [])
        self.assertEqual(self.metrics(book="other")["traces"], 0)
        self.assertEqual(self.metrics(stage="missing")["traces"], 0)
        self.assertEqual(self.metrics(until="1900-01-01")["traces"], 0)
        self.assertEqual(self.metrics(since="2900-01-01")["traces"], 0)
        self.assertEqual(replay("only", self.path)["replies"], 1)
        with self.assertRaises(ValueError):
            replay("absent", self.path)
        with closing(dashboard.journal(self.path)) as db, self.assertRaises(sqlite3.OperationalError):
            db.execute("DELETE FROM model_calls")

    async def test_dashboard_and_offline_replay(self):
        opening = dict(name="open_source", args={"ref":"d1"}, id="open")
        finish = dict(name="finish", args={"summary":"Проверено"}, id="done")
        model = Model(opening, write('<src ref="s9.2">Нет</src>'),
                      write('<src ref="d1">Факт</src>'), finish)
        version = await edit(self.store, model, self.pair("first"), "op")
        await edit(self.store, Model(write("Другая версия", "sec-1"), "Готово"),
                   self.pair("second"), "op2")
        before = self.path.read_bytes()
        with patch("socket.socket.connect", side_effect=AssertionError("network")):
            data = self.metrics()
            self.assertEqual(replay("first", self.path)["versions"], [1])
            self.assertEqual(replay("second", self.path)["versions"], [2])
            dashboard.main(["--db", str(self.path), "--output", str(self.root)])
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(data["rates"]["Отклонённые правки"], (1, 3))
        self.assertEqual(data["rates"]["Правка раздела после открытия источника"], (1, 1))
        self.assertEqual(data["requests"], [4, 2])
        self.assertEqual(data["costs"], [2, 1.5])
        self.assertEqual(data["memory"][0][:2], (1, len(version.report.render())))
        for ext in ("html", "md"):
            content = (self.root / ("dashboard." + ext)).read_text()
            self.assertNotIn("private", content)
            self.assertNotIn("Факт", content)
            self.assertIn("P95", content)
        with self.store.db:
            self.store.db.execute("UPDATE report_versions SET snapshot=replace(snapshot,'sec-1','sec-8') WHERE number=1")
        with self.assertRaises(ValueError):
            replay("first", self.path)

    async def test_budget_and_no_op(self):
        await edit(self.store, Model("Без изменений: спасибо"), self.pair("noop"), "noop")
        with self.assertRaises(RuntimeError):
            await edit(self.store, Model(write('<src ref="d55">Нет</src>')), self.pair("bad"), "bad", steps=1)
        self.assertEqual(self.metrics()["rates"]["Сбой обновления"], (1, 2))
        self.assertEqual(replay("noop", self.path)["versions"], [])
        self.assertEqual(replay("bad", self.path)["versions"], [])
        self.assertEqual(self.metrics()["costs"], [])

    async def test_outline_and_missing_price(self):
        await edit(self.store, Model(write("Длинный текст " * 200), "Новый"), self.pair("a"), "one")
        await edit(self.store, Model("Без изменений: ок"), self.pair("b"), "two", threshold=1)
        with self.store.db:
            self.store.db.execute("UPDATE model_calls SET cost_rub=NULL WHERE caller='chat'")
        self.assertEqual(self.metrics()["rates"]["Оглавление вместо полного отчёта"], (1, 2))
        self.assertEqual(self.metrics()["missing"], 1)

    async def test_model_and_tool_disagreement(self):
        await edit(self.store, Model(write("Текст"), "Начало"), self.pair("abc"), "change")
        with self.store.db:
            self.store.db.execute("UPDATE tool_calls SET input=?", (json.dumps({"id":"new"}),))
        with self.assertRaises(ValueError):
            replay("abc", self.path)

    async def test_search_tool_output_is_replayed_without_network(self):
        from knit.report.chat import answer
        from knit.report.papers import CardPapers

        model = Model(dict(name="search_papers", id="test", args={"query":"abc"}), "Готово")
        ref = self.store.ask(1, "Тест")
        papers = CardPapers({"sources": {}, "schedule": []}, 1)
        with patch("socket.socket.connect", side_effect=AssertionError("network")):
            await answer(self.store, 1, ref, model, AsyncMock(), papers=papers, trace_id="search")
            self.assertEqual(replay("search", self.path)["tools"], 1)
        with self.store.db:
            self.store.db.execute("UPDATE tool_calls SET output='[1]'")
        with self.assertRaises(ValueError):
            replay("search", self.path)
