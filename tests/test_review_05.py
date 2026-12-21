# SPDX-License-Identifier: AGPL-3.0-only
import unittest
from knit.dashboard import usage_totals

class Usage(unittest.TestCase):
    def test_fallback(self):
        events = [None, {"usage": {"x": 2, "flag": True}}, {"usage": {"x": 3}}]
        self.assertEqual(usage_totals([{"usage": {}, "events": events}]), {"x": 5})

    def test_summary(self):
        row = {"usage": {"x": 4}, "events": [{"usage": {"x": 3}}]}
        self.assertEqual(usage_totals([row]), {"x": 4})
