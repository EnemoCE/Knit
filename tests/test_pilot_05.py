# SPDX-License-Identifier: AGPL-3.0-only
import unittest

from knit.scenarios import play


class ScenarioPlayback(unittest.TestCase):
    def test_mixed_sequence_records_statuses_and_stops_at_budget(self):
        steps = [
            dict(op="add", name="tetrad", body="кот видит мышь"),
            dict(op="ask", question="кот видит"),
            dict(op="fail"),
            dict(op="ask", question="кот видит"),
            dict(op="budget"),
            dict(op="add", name="поздний", body="не выполнится"),
        ]
        results = play(steps, mode="baseline")
        self.assertEqual([entry["status"] for entry in results],
                         ["added", "answer", "tool_error", "answer",
                          "budget_exhausted"])
        # both ask steps see the stored source, even after the failure
        self.assertEqual(results[1]["answer"], "кот видит мышь")
        self.assertEqual(results[3]["answer"], "кот видит мышь")
        self.assertEqual([hit["quote"] for hit in results[1]["citations"]],
                         ["кот видит мышь"])
        # the failure is logged but never blocks the following step
        self.assertEqual(results[2]["op"], "fail")
        # everything after the budget step is dropped
        self.assertEqual(len(results), 5)
        self.assertEqual(results[4]["step"], 4)

    def test_add_versions_follow_memory_semantics(self):
        results = play([
            dict(op="add", name="doc", body="первая"),
            dict(op="add", name="doc", body="вторая"),
            dict(op="add", name="doc", body="вторая"),  # same body: no bump
        ], mode="baseline")
        self.assertEqual([entry["version"] for entry in results], [1, 2, 2])
        self.assertEqual([entry["status"] for entry in results],
                         ["added", "added", "added"])

    def test_each_play_starts_from_a_clean_notebook(self):
        play([dict(op="add", name="secret", body="пароль")], mode="baseline")
        results = play([dict(op="ask", question="пароль")], mode="baseline")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "answer")
        self.assertEqual(results[0]["answer"], "Недостаточно данных.")
        self.assertEqual(results[0]["citations"], [])


class ScenarioBoundaries(unittest.TestCase):
    def test_empty_steps_returns_empty_list(self):
        self.assertEqual(play([], mode="baseline"), [])

    def test_empty_source_raises_valueerror(self):
        with self.assertRaises(ValueError):
            play([dict(op="add", name=" ", body="текст")], mode="baseline")

    def test_invalid_mode_raises_valueerror(self):
        with self.assertRaises(ValueError):
            play([dict(op="ask", question="кот")], mode="nope")

    def test_unknown_op_raises_valueerror(self):
        with self.assertRaises(ValueError):
            play([dict(op="teleport")], mode="baseline")


if __name__ == "__main__":
    unittest.main()