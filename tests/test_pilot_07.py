# SPDX-License-Identifier: AGPL-3.0-only
import unittest

from knit.bench import run
from knit.dev_cases import MODES, cases, run_case, run_scenarios
from knit.scenarios import play


class DevChains(unittest.TestCase):
    def test_all_six_chains_score_perfectly_in_both_modes(self):
        self.assertEqual([case["name"] for case in cases()],
                         ["add_and_ask", "fail_and_recover", "budget_stop",
                          "version_change", "retry", "no_answer"])
        reports = run_scenarios()
        self.assertEqual(len(reports), 2 * len(cases()))
        self.assertEqual({report["mode"] for report in reports}, set(MODES))
        for report in reports:
            checks = report["checks"]
            self.assertGreater(checks["total"], 0)
            self.assertEqual(checks["passed"], checks["total"])
            self.assertEqual(checks["accuracy"], 1.0)
            self.assertGreaterEqual(report["elapsed_ms"], 0)
            self.assertTrue(report["results"])

    def test_budget_chain_drops_every_step_after_exhaustion(self):
        # boundary: the budget op ends playback; later steps never run
        case = next(c for c in cases() if c["name"] == "budget_stop")
        results = play(case["steps"], mode="baseline")
        self.assertEqual([row["status"] for row in results],
                         ["added", "answer", "budget_exhausted"])
        self.assertEqual(len(results), 3)

    def test_old_version_text_is_invisible_after_a_version_change(self):
        # boundary: search only sees current versions, so the replaced body
        # of the same source can no longer be cited
        results = play([
            dict(op="add", name="черновик", body="первая редакция"),
            dict(op="add", name="черновик", body="вторая редакция"),
            dict(op="ask", question="первая редакция"),
        ], mode="baseline")
        self.assertEqual([row["version"] for row in results[:2]], [1, 2])
        self.assertEqual(results[2]["answer"], "Недостаточно данных.")
        self.assertEqual(results[2]["citations"], [])

    def test_no_answer_chain_refuses_without_citations(self):
        case = next(c for c in cases() if c["name"] == "no_answer")
        results = play(case["steps"], mode="baseline")
        self.assertEqual(results[1]["status"], "answer")
        self.assertEqual(results[1]["answer"], "Недостаточно данных.")
        self.assertEqual(results[1]["citations"], [])

    def test_invalid_mode_raises_valueerror(self):
        # error: the search engine rejects an unknown mode outright
        case = next(c for c in cases() if c["name"] == "add_and_ask")
        with self.assertRaises(ValueError):
            run_case(case, mode="nope")


class BenchScenarios(unittest.TestCase):
    def test_run_keeps_turns_hashes_scenarios_and_zero_cost(self):
        names = [case["name"] for case in cases()]
        for mode in MODES:
            with self.subTest(mode=mode):
                report = run(mode)
                self.assertEqual(report["mode"], mode)
                self.assertEqual(report["provider_cost_usd"], 0)
                self.assertTrue(report["sha256"])
                self.assertTrue(report["turns"])
                # exactly the six dev chains, played in this run's mode
                self.assertEqual(len(report["scenarios"]), len(cases()))
                self.assertEqual([entry["mode"] for entry in report["scenarios"]],
                                 [mode] * len(cases()))
                self.assertEqual([entry["name"] for entry in report["scenarios"]],
                                 names)
                for entry in report["scenarios"]:
                    self.assertTrue(entry["results"])
                    self.assertEqual(entry["checks"]["accuracy"], 1.0)
                    self.assertGreaterEqual(entry["elapsed_ms"], 0)


if __name__ == "__main__":
    unittest.main()