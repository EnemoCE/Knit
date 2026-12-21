# SPDX-License-Identifier: AGPL-3.0-only
import os
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from knit.report import spend, spend_card


def fragment(**totals):
    return ET.fromstring("<body>" + spend_card.card(totals) + "</body>")


def rows(element):
    return {line.text: line.findtext("span").replace("\xa0", " ")
            for line in element.findall(".//*[@class='cost-line']")}


class SpendCard(unittest.TestCase):
    @patch.dict(os.environ, KNIT_BUDGET_RUB="10000")
    def test_existing_card_and_quality_breakdown(self):
        journal = dict(total_rub=107.4, reserve_rub=0, balance_rub=1092.6, stages={
            "chat": dict(cost_rub=40.3, conversation_rub=38.2, editor_rub=2.1),
            "t9-calibration": dict(cost_rub=50), "pilot-m1": dict(cost_rub=17.1)})
        chat = dict(chat=4.11, assistant=4.10, editor=0, title=.01)
        body = fragment(**spend.card(journal, chat))
        self.assertEqual([node.tag for node in body], ["details", "details", "div"])
        self.assertFalse(body.findall(".//details[@open]"))
        self.assertEqual(rows(body)["Потрачено всего"], "107,40 ₽")
        self.assertEqual(rows(body)["На счёте осталось"], "1 092,60 ₽")
        self.assertEqual(rows(body[0].find("details")), {"проверки качества": "67,10 ₽",
                         "Калибровка": "50,00 ₽", "Длинный контекст": "17,10 ₽"})
        self.assertEqual(rows(body[1]), {"Этот чат": "4,11 ₽", "ответы": "4,10 ₽", "название": "0,01 ₽"})

    def test_search_is_already_in_total_and_chat(self):
        body = fragment(total=6, conversations=6, search=1.5, chat=dict(chat=3, assistant=2, search=1))
        self.assertEqual(rows(body[0].find("details")), {"разговоры": "6,00 ₽",
                         "ответы и названия": "4,50 ₽", "поиск": "1,50 ₽"})
        self.assertEqual(rows(body[1]), {"Этот чат": "3,00 ₽", "ответы": "2,00 ₽", "поиск": "1,00 ₽"})
        self.assertEqual(rows(body)["Потрачено всего"], "6,00 ₽")

    def test_empty_and_unknown_are_distinct(self):
        body = fragment(total=0, chat=dict(chat=0), balance=None)
        self.assertEqual(rows(body), {"Потрачено всего": "0,00 ₽", "Этот чат": "0,00 ₽",
                                      "На счёте осталось": "—"})
        self.assertFalse(body.findall(".//details"))

    def test_limit_and_extra_rounding(self):
        self.assertFalse(fragment(total=4999.99, limit=10000, extra=0).findall("p"))
        for percent in (50, 80, 100):
            body = fragment(total=percent * 100, limit=10000, extra=.0101)
            self.assertEqual([p.text.replace("\xa0", " ") for p in body.findall("p")],
                             ["возможно, списано ещё до 0,02 ₽", f"использовано {percent} % предела в 10 000 ₽"])

    def test_no_interpreted_metadata_or_private_values(self):
        body = fragment(total=1, tests=1, stages={"<img onerror='x'>": 1}, balance="<script>",
                        chat=dict(chat=float("nan")), request="secret")
        self.assertFalse(body.findall(".//img"))
        self.assertNotIn("secret", "".join(body.itertext()))
        self.assertEqual(rows(body)["На счёте осталось"], "—")
        self.assertEqual(rows(body)["Этот чат"], "—")
