# SPDX-License-Identifier: AGPL-3.0-only
from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from knit.report import facts_run, facts_view, ledger
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions
from knit.research import Book
from tests.test_report_editor import Model


class Ledger(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixture = json.loads(Path("eval/dialogs/render-fixture.json").read_text())
        material = fixture["materials"][0]
        self.text = material["text"]
        self.name = material["name"]
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "base.sqlite"
        self.store = s = Store(self.path)
        self.addCleanup(s.close)
        session = s.new_session()
        self.refs = []
        for message in fixture["messages"]:
            if message["role"] == "user":
                files = [(self.name, self.text)] if message["ref"] == "s1.1" else []
                self.refs.append(s.ask(session, message["text"], files))
            else:
                self.refs.append(s.local_reply(session, message["text"]))
        self.versions = Versions(s)
        self.report = Report(fixture["report"]["title"], tuple(
            Section(x["title"], x["body"]) for x in fixture["report"]["sections"]))
        self.v = self.versions.save(self.report, "one", "Первая версия", self.refs)
        self.args = dict(subject="торможение", key="снижение", value="41 %",
                         ref="d1", quote="самостимуляцию на 41 %")

    def test_quote_alignment_requires_one_paragraph(self):
        s = self.store
        typo = "Сначала участникам предложили провести исследование на 58 примерах."
        body = 'Вступление.\nОбъём **выборки** — 42 «записи».\n' + typo
        s.ask(1, "Цитаты", [("Текст", body), ("Повтор", "Одна фраза.\nОдна фраза.")])
        self.assertEqual(ledger.locate(s, "d2", 'объем выборки - 42 "записи"'), ("Текст",1,2))
        self.assertEqual(ledger.locate(s, "d2", typo.replace("исследование","иследование")), ("Текст",1,3))
        with self.assertRaisesRegex(ValueError, "внутри одного"):
            ledger.locate(s, "d2", "Вступление. Объём выборки")
        with self.assertRaisesRegex(ValueError, "нескольких абзацах"):
            ledger.locate(s, "d3", "Одна фраза.")
        with self.assertRaisesRegex(ValueError, "однозначно"):
            ledger.locate(s, "d3", "одна фраза.")
        with self.assertRaises(ValueError):
            ledger.locate(s, "d2", typo.replace("58", "62"))

    async def test_facts_and_note_tools_coexist_without_search(self):
        from knit.report import chat, claims, fact_options
        from knit.report.sources import Sources
        s = self.store
        fact_options.configure(s, True)
        text = "Сверить выборки"
        ref = s.ask(1, "Запиши идею: " + text)
        model = Model(dict(name="note",id="note",args=dict(kind="idea",text=text)),
                      dict(name="facts",id="facts",args=dict(subject="выборки")), "Готово")
        _, error = await chat.answer(s, 1, ref, model, AsyncMock(), papers=Sources([]))
        self.assertIsNone(error)
        tools = json.loads(s.db.execute("SELECT tools FROM model_calls WHERE caller='chat' LIMIT 1").fetchone()[0])
        self.assertEqual({tool["function"]["name"] for tool in tools}, {"facts", "note"})
        data, = s.db.execute("SELECT output FROM tool_calls WHERE name='facts'").fetchone()
        self.assertIn(text, json.loads(data)["accepted_notes"])
        self.assertIn(text, facts_view.page(s))
        claims.revoke(s, claims.rows(s)[0]["id"])
        self.assertFalse(ledger.facts(s, "выборки")["accepted_notes"])
        self.assertNotIn(text, facts_view.page(s))

    async def test_account_rechecked_for_queued_decision(self):
        import asyncio
        import os
        from knit.report import accounts, fact_options, report_queue
        from types import SimpleNamespace
        first = accounts.Owner("first.1", self.path, self.store.book, False)
        second = accounts.Owner("second.1", self.path.parent / "other.sqlite", "other", False)
        owners = {item.subject:item for item in (first,second)}
        index = SimpleNamespace(lookup=owners.get)
        with patch.dict(os.environ, KNIT_AUTH="1"), patch.object(report_queue, "model_client", return_value=Model()), \
                patch.object(report_queue, "edit", new_callable=AsyncMock, return_value=None) as edit, \
                patch.object(ledger, "changes", return_value=["изменение"]):
            token = accounts._session.set((index,first.subject))
            try:
                with closing(Store()) as local:
                    fact_options.configure(local, True)
                    report_queue.update_decisions(local)
                accounts._session.set((index,second.subject))
                await asyncio.gather(*list(report_queue._tasks))
                edit.assert_awaited_once()
                self.assertEqual(edit.await_args.args[0].book, first.book)
                self.assertTrue(edit.await_args.args[0].track_spend)
                self.assertFalse(second.path.exists())
            finally:
                accounts._session.reset(token)

    def test_literal_and_stale(self):
        s = self.store
        self.assertEqual(ledger.locate(s, "d1", "41 %"), (self.name, 1, 1))
        with self.assertRaisesRegex(ValueError, "внутри одного"):
            ledger.locate(s, "d1", "41\n%")
        with self.assertRaisesRegex(ValueError, "57%"):
            ledger.record(s, **dict(self.args, value="57%"))
        record = ledger.record(s, **self.args)
        self.assertEqual(record["status"], "supported")
        self.assertEqual(ledger.record(s, **self.args), record)
        self.assertEqual(ledger.table(s)[0]["facts"][0]["confidence"], .9)
        s.ask(1, "Новая версия", [(self.name, "Значение изменено")])
        self.assertEqual(ledger.table(s), [])
        with self.assertRaisesRegex(ValueError, "заменён"):
            ledger.record(s, **self.args)
        self.assertIn("устарело", ledger.changes(s, 1)[0])

    def test_conflict_decision_retraction(self):
        s = self.store
        s.ask(1, "Новое", [("replication", "Торможение — 6 %.")])
        winner = ledger.record(s, **self.args)["id"]
        other = ledger.record(s, **dict(self.args, ref="d2", quote="6 %", value="6 %"))
        self.assertEqual(other["status"], "conflict")
        self.assertIn("41 % (d1) против 6 % (d2)", ledger.changes(s, 1)[0])
        page = facts_view.page(s)
        self.assertEqual(page.count("Выбрать это значение"), 2)
        self.assertNotIn(">d1 ·", page)
        self.assertNotIn(">d2 ·", page)
        self.assertIn(self.text, page)
        self.assertIn("Торможение — 6 %.", page)
        slot = ledger.facts(s, "торможение")["summary"]["keys"][0]
        self.assertEqual({e["ref"] for alt in slot["alternatives"] for e in alt["facts"]}, {"d1", "d2"})
        with self.assertRaisesRegex(ValueError, "причину"):
            ledger.apply(s, dict(action="choose", id=winner))
        ledger.apply(s, dict(action="choose", id=winner, reason="Знаменатель совпадает"))
        self.assertEqual(ledger.table(s)[0]["status"], "resolved")
        self.assertIn("Знаменатель совпадает", ledger.changes(s, 1)[0])
        detail = ledger.facts(s, "торможение")
        self.assertEqual(detail["summary"]["claim_count"], 2)
        self.assertEqual(detail["summary"]["keys"][0]["accepted"]["ref"], "d1")
        self.assertTrue(detail["related"])
        self.assertEqual(detail["related"][0]["evidence"][0]["ref"], "d1")
        ledger.apply(s, dict(action="retract", id=other["id"]))
        self.assertEqual(ledger.table(s)[0]["status"], "supported")
        self.assertIn("отозвано", ledger.changes(s, 1)[0])

    def test_aliases_mentions_and_graph(self):
        s = self.store
        s.ask(1, "Второй", [("a", "VTA 65%\nVTA → NAc"), ("b", "ventral tegmental area 55%"),
                            ("c", "NAc 65 %")])
        ledger.record(s, "VTA", "доля", "65%", "d2", "65%")
        ledger.record(s, "ventral tegmental area", "доля", "55%", "d3", "55%")
        ledger.record(s, "NAc", "доля", "65 %", "d4", "65 %")
        ledger.record(s, "VTA", "связь", "NAc", "d2", "VTA → NAc")
        edge = ledger.graph(s)["edges"][0]
        self.assertEqual((edge["source"], edge["target"]), ("vta", "nac"))
        self.assertTrue(ledger.graph(s, edge["id"])["found"])
        self.assertIn("<svg", facts_view.page(s))
        alias = "ventral tegmental area"
        ledger.apply(s, dict(action="merge", alias=alias, canonical="vta", reason="Сокращение"))
        self.assertEqual(Book(s.memory).inspect("VTA", "доля")["status"], "conflict")
        ledger.apply(s, dict(action="split", alias=alias, reason="Проверка"))
        self.assertEqual(Book(s.memory).inspect("VTA", "доля")["status"], "supported")
        ledger.record(s, "VTA", "доля", "55%", "d3", "55%", as_written=alias)
        self.assertEqual(Book(s.memory).inspect("VTA", "доля")["status"], "conflict")

    def test_numbers_and_literal_quotes_only(self):
        s = self.store
        s.ask(1, "Другой формат", [("a", "VTA 65,5%"), ("b", "VTA 65.5 %"),
                                    ("c", "Введение\nVTA 89%\nКонтроль")])
        ledger.record(s, "VTA", "доля", "65,5%", "d2", "65,5%")
        ledger.record(s, "VTA", "доля", "65.5 %", "d3", "65.5 %")
        self.assertEqual(ledger.table(s)[0]["status"], "supported")
        report = Report("Доли", (Section("Обзор", '<src ref="d4">Данные</src> '
                                          '<src ref="d4" q="89%">Значение</src>'),))
        second = self.versions.save(report, "two", "Изменение", self.refs)
        self.assertEqual(list(facts_run.blocks(s, second)), [
            dict(block="Значение", ref="d4", quote="89%", paragraph="VTA 89%")])

    def test_abstract_date_and_escaping(self):
        s = self.store
        s.save_paper("s1.1", dict(id="x", title="Title", url="https://example.org", full=False,
                                  abstract="<script>Bad()</script> VTA 65%", year="2020-06-11"))
        ledger.record(s, "VTA", "доля", "65%", "d2", "65%")
        fact = ledger.table(s)[0]["facts"][0]
        self.assertEqual((fact["confidence"], fact["observed_day"]), (.6, "2020-06-11"))
        self.assertIn("&lt;script&gt;Bad()", facts_view.page(s))
        self.assertNotIn("<script>Bad()", facts_view.page(s))

    async def test_opt_in_and_only_new_blocks(self):
        s = self.store
        model = Model()
        await facts_run.run(s, model, self.v)
        self.assertEqual(model.requests, [])
        self.assertIn("Включить учёт фактов", facts_view.page(s))
        self.assertIn('"X-Knit":"1"', facts_view.page(s))
        blocks = list(facts_run.blocks(s, self.v))
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["quote"], self.text)
        def record(**fields):
            return dict(name="record_fact", id="tool", args=dict(self.args, **fields))
        model = Model(record(), record(quote=self.text), dict(name="find_facts", id="read",
                       args={"subject": "торможение"}), "Готово")
        result = await facts_run.run(s, model, self.v, enabled=True)
        self.assertEqual(result["outcome"], "ok", result)
        self.assertEqual(len(result["rejected"]), 1)
        self.assertEqual(len(result["recorded"]), 1)
        self.assertEqual(result["cost_rub"], 1.)
        self.assertNotIn("хабенула", model.requests[0][-1]["content"])
        self.assertEqual(s.db.execute("SELECT DISTINCT caller FROM model_calls").fetchall(), [("facts",)])
        self.assertEqual(await facts_run.run(s, Model(), self.v, enabled=True), result)
        second = self.versions.save(self.v.report, "two", "Вторая версия", self.refs)
        self.assertEqual(list(facts_run.blocks(s, second)), [])
        s.ask(1, "Вложение", [(self.name, "Вторая версия")])
        self.assertTrue(ledger.changes(s, 1))
        await facts_run.run(s, Model(), second, enabled=True)
        self.assertEqual(ledger.changes(s, 2), [])

    async def test_fixture_record_and_human_choice_survive_reopening(self):
        s = self.store
        attempt = dict(name="record_fact", id="tool", args=dict(self.args, quote=self.text))
        result = await facts_run.run(s, Model(attempt, "Готово"), self.v, enabled=True)
        self.assertEqual(result["outcome"], "ok")
        self.assertEqual(ledger.changes(s, self.v.number), [])
        s.ask(1, "Репликация", [("replication", "Торможение — 6 %.")])
        second = ledger.record(s, **dict(self.args, ref="d2", quote="6 %", value="6 %"))
        self.assertEqual(second["status"], "conflict")
        self.assertIn("расхождение", ledger.changes(s, self.v.number)[0])
        ledger.apply(s, dict(action="choose", id=second["id"], reason="Есть контроль нагрева"))
        with closing(Store(self.path, s.book)) as reopened:
            self.assertIn("Есть контроль нагрева", ledger.changes(reopened, self.v.number)[0])
            self.assertIn("Выбрано человеком", facts_view.page(reopened, enabled=True))
            self.assertEqual(Versions(reopened).get(), self.v)

    async def test_timeout_and_budget_do_not_change_report(self):
        result = await facts_run.run(self.store, Model(None), self.v, enabled=True, seconds=.01)
        self.assertEqual(result["outcome"], "timeout")
        result = await facts_run.run(self.store, Model(), self.v, enabled=True, steps=0)
        self.assertEqual(result["outcome"], "budget")
        self.assertEqual(self.versions.get(), self.v)
