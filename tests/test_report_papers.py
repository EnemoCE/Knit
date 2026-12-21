# SPDX-License-Identifier: AGPL-3.0-only
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

import httpx

from knit.report.papers import CardPapers, EuropePMC


class Sources(unittest.IsolatedAsyncioTestCase):
    async def test_real_format_without_network(self):
        backend = EuropePMC()
        row = dict(id="42", source="MED", title="Rat", abstractText="<i>Paper</i>",
                   pmcid="PMC42", isOpenAccess="Y")
        backend._get = AsyncMock(side_effect=[
            httpx.Response(200, json={"resultList": {"result": [row]}}),
            httpx.Response(200, text="<article><body><p>Full <i>text</i></p></body></article>")])
        hit, = await backend.search_papers("D2 rat")
        self.assertEqual(hit["abstract"], "Paper")
        self.assertEqual((await backend.open_paper(hit["id"]))["body"], "Full text")
        with self.assertRaises(ValueError):
            await backend.search_papers("s1.2 d5")
        self.assertEqual(backend._get.await_count, 2)

    async def test_card(self):
        path = Path(__file__).resolve().parents[1] / "eval/dialogs/cards/reward-flip-01.json"
        backend = CardPapers(json.loads(path.read_text(encoding="utf-8"))["sources"])
        hit, = await backend.search_papers("Имамура", limit=1)
        self.assertEqual(hit["id"], "A3")
        self.assertIn("33 %", (await backend.open_paper("A3"))["abstract"])
