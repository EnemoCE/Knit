# SPDX-License-Identifier: AGPL-3.0-only
import hashlib
import unittest
from knit.report.markup import canonical_body, fragment, parse


class QuoteAlignment(unittest.TestCase):
    def test_exact_and_normalized_offsets(self):
        text = 'Итог. Объём **выборки**\u00a0— 42 «записи». Конец.'
        item = fragment("d1", text, 'объем выборки - 42 "записи"')
        self.assertEqual(item.text, text[6:-8])
        self.assertEqual(text[item.offset:item.offset+item.length], item.text)
        self.assertEqual(item.match, "normalized")
        self.assertEqual(item.quote_checksum, hashlib.sha256(item.text.encode()).hexdigest())
        self.assertEqual(fragment("d1", text, item.text).match, "exact")

    def test_canonicalize_escaped_and_multiple_sources(self):
        source = 'Объём "выборки" — 42 записи & архив.'
        raw = '<src ref="d2 d3">Обзор</src> <src ref="d1" q="объем «выборки» - 42 записи &amp; архив.">Итог</src>'
        get = lambda ref:(source, [])
        body, refs = canonical_body(raw,get)
        self.assertIn('&quot;выборки&quot;',body)
        self.assertEqual(refs[-1].text, source)
        self.assertEqual(parse(body,get)[1][-1].match,'exact')

    def test_typo_not_paraphrase_or_changed_number(self):
        text = "Сначала участникам предложили провести исследование на 58 примерах."
        typo = text.replace("исследование","иследование")
        self.assertEqual(fragment("d1",text,typo).match,"fuzzy")
        for q in (text.replace("58","57"), "Участникам дали выборку из 58 примеров.",
                  text.replace("провести", "не провести"), text.replace("на","до")):
            with self.assertRaises(ValueError):
                fragment("d1", text, q)
        with self.assertRaisesRegex(ValueError, "Ближайшие"):
            fragment("d1", text+" "+text,typo)
        with self.assertRaises(ValueError):
            fragment("d1", "Слово и СЛОВО", "слово")
