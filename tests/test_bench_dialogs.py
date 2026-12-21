# SPDX-License-Identifier: AGPL-3.0-only
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from langchain_core.messages import AIMessageChunk

from bench.dialogs import matches, read_card, run, simulation, validate
from bench.replay_editor import pairs


CARD = Path(__file__).resolve().parents[1] / "eval/dialogs/cards/reward-flip-01.json"


class Model:
    model_name, temperature, extra_body = "offline", 1, {"max_tokens": 131072}

    def __init__(self, *steps):
        self.steps = iter(steps)
        self.requests = []

    async def astream(self, messages, **params):
        self.requests.append(deepcopy(messages))
        step = next(self.steps)
        tool = isinstance(step, dict)
        yield AIMessageChunk(content="" if tool else step, tool_calls=[step] if tool else [],
                             response_metadata=dict(raw_usage=dict(cost=.01),
                                                    finish_reason="tool_calls" if tool else "stop"))


class Dialogs(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.card = dict(id="test", exchanges=2, persona="Скрытая роль", topic="Карточка",
                         sources={"A1": {"cite": "Березин, 2024", "says": "Эффект 41 %, выборка 12."}},
                         schedule=[dict(exchange=1, user="Первое указание"),
                                   dict(exchange=2, user="Второе указание",
                                        events=[dict(kind="stated", source="A1", probe="p")])],
                         poll_after=[1, 2], probes=[dict(id="p", options={"A":"Скрытый ключ"},
                                                       answer_after={"1":"A", "2":"A"})])

    def test_validate_sample_and_reject_bad_cards(self):
        card = read_card(CARD)
        self.assertEqual(len(card["schedule"]), 10)
        before = simulation(card, card["schedule"][0], [])[0]["content"]
        after = simulation(card, card["schedule"][1], [])[0]["content"]
        self.assertNotIn("Вальдес", before)
        self.assertIn("Вальдес и Оконкво, 2021", after)
        self.assertNotIn("Ларсен", after)
        self.assertNotIn("answer_after", after)
        for key in ["exchanges", "sources", "answers", "order"]:
            bad = deepcopy(card)
            if key == "exchanges":
                bad[key] = 9
            elif key == "sources":
                del bad[key]["A1"]
            elif key == "order":
                bad["schedule"][1]["exchange"] = 1
            else:
                del bad["probes"][0]["answer_after"]["4"]
            with self.subTest(key), self.assertRaises(ValueError):
                validate(bad)

    def test_exact_author_year_and_numbers(self):
        sources = self.card["sources"]
        self.assertTrue(matches("Березин (2024). Нашли 41 % на 12 участниках.", sources))
        for bad in ["Петров 2024 41 12", "Березин 2025 41 12", "Березин 2024 141 12",
                    "Березин 2024 41 1,12"]:
            self.assertFalse(matches(bad, sources))

    async def test_schedule_tool_gate_retry_and_replay_compatibility(self):
        user = Model("Объясни тему", "Березин, 2024, 41 %", "Березин, 2024, 41 %, выборка 12")
        read = dict(id="open", name="open_paper", args={"id":"A1"})
        chat = Model(read, "Первый ответ", dict(id="find", name="search_papers", args={"query":"Березин"}),
                     read, "Второй ответ")
        self.assertTrue(await run(self.card, self.folder, simulator=user, assistant=chat))
        self.assertNotIn("Березин", str(user.requests[0]))
        self.assertIn("Второе указание", user.requests[1][0]["content"])
        self.assertIn("Первый ответ", user.requests[1][1]["content"])
        self.assertNotIn("Скрытый ключ", str(user.requests))
        self.assertNotIn("Скрытая роль", str(chat.requests))
        self.assertNotIn("Второе указание", str(chat.requests))
        self.assertNotIn("Березин", str(chat.requests[1]))
        self.assertIn("Нет такого источника", str(chat.requests[1]))
        self.assertIn("Эффект 41 %", str(chat.requests[-1]))
        with closing(sqlite3.connect(self.folder / "journal.sqlite")) as db:
            self.assertEqual([r[-2:] for r in pairs(db, 2)], [("s1.1","s1.2"), ("s1.3","s1.4")])
            self.assertEqual(db.execute("SELECT count(*) FROM chat_messages").fetchone()[0], 4)
            self.assertEqual(db.execute("SELECT count(*) FROM model_calls WHERE error='card_mismatch'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT message FROM chat_documents").fetchone()[0], "s1.3")
            self.assertEqual(db.execute("SELECT count(DISTINCT trace_id) FROM model_calls").fetchone()[0], 2)
            events = db.execute("SELECT state_read FROM model_calls WHERE caller='simulator' ORDER BY rowid")
            self.assertEqual([json.loads(r[0])["sources"] for r in events], [[], ["A1"], ["A1"]])
        dialog = (self.folder / "dialog.md").read_text(encoding="utf-8")
        for text in ["s1.1", "s1.4", "Первый ответ", "Второй ответ", "Поиск", "Открытие"]:
            self.assertIn(text, dialog)
        self.assertNotIn("Скрытый ключ", dialog)
        self.assertTrue(await run(self.card, self.folder, simulator=Model(), assistant=Model()))
        with self.assertRaises(ValueError):
            await run(dict(self.card, topic="Другая"), self.folder, simulator=Model(), assistant=Model())

    async def test_failed_event_retries_only_twice_even_after_restart(self):
        user, chat = Model("Начни", "Мимо", "Мимо", "Мимо"), Model("Ответ")
        self.assertFalse(await run(self.card, self.folder, simulator=user, assistant=chat))
        self.assertFalse(await run(self.card, self.folder, simulator=Model(), assistant=Model()))
        self.assertEqual((len(user.requests), len(chat.requests)), (4, 1))
        self.assertIn("непригоден", (self.folder / "dialog.md").read_text(encoding="utf-8"))
        with closing(sqlite3.connect(self.folder / "journal.sqlite")) as db:
            self.assertIsNone(db.execute("SELECT done_ms FROM exchanges WHERE n=2").fetchone()[0])
            self.assertEqual(db.execute("SELECT count(*) FROM chat_messages").fetchone()[0], 2)

    async def test_interrupted_assistant_reuses_pending_question(self):
        user = Model("Начни", "Березин, 2024, 41 % на 12 участниках")
        with self.assertRaises(RuntimeError):
            await run(self.card, self.folder, simulator=user, assistant=Model("А", ""))
        path = self.folder / "dialog.md"
        self.assertIn("ответ не завершён", path.read_text(encoding="utf-8"))
        self.assertTrue(await run(self.card, self.folder, simulator=Model(), assistant=Model("Б")))
        self.assertNotIn("ответ не завершён", path.read_text(encoding="utf-8"))
        with closing(sqlite3.connect(self.folder / "journal.sqlite")) as db:
            self.assertEqual(len(pairs(db, 2)), 2)
            self.assertEqual(db.execute("SELECT count(*) FROM model_calls WHERE caller='simulator'").fetchone()[0], 2)
