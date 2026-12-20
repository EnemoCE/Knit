# SPDX-License-Identifier: AGPL-3.0-only
import unittest
from knit.metrics import score
from knit.dev_cases import cases, play

class Scoring(unittest.TestCase):
    def mutate(self, name, **change):
        case = next(c for c in cases() if c["name"] == name)
        rows = play(case["steps"])
        rows[-1].update(change)
        self.assertLess(score(rows, case["gold"])["accuracy"], 1)

    def test_repeat(self):
        self.mutate("retry", version=2)

    def test_wrong_text(self):
        self.mutate("no_answer", answer="ложь")
        self.mutate("add_and_ask", answer="ложь")
