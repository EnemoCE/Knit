# SPDX-License-Identifier: AGPL-3.0-only
import unittest
from unittest.mock import patch
from knit import bench

class Benchmark(unittest.TestCase):
    def test_hash(self):
        data = bench.cases()
        original = bench.run("baseline")["sha256"]
        data[0]["gold"][0]["added_version"] = 99
        with patch.object(bench, "cases", return_value=data):
            self.assertNotEqual(original, bench.run("baseline")["sha256"])

    def test_single_mode(self):
        with patch.object(bench, "run_case", wraps=bench.run_case) as run:
            bench.run("baseline")
        self.assertEqual([x.args[1] for x in run.call_args_list], ["baseline"] * 6)
