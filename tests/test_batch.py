import unittest
from knit import budget, eval_metrics as m
from knit.memory import Memory
from knit.flat_baseline import FlatBaseline


class Batch(unittest.TestCase):

    def test_limit(self):
        b=budget.Budget(max_tool_calls=1)
        b.check_all()
        b.record_tool_call()

        with self.assertRaises(budget.BudgetExceeded):
            b.check_all()

    def test_ranks(self):
        self.assertEqual(
            m.recall_at_k(["a","b"],["x","a"],2),
            0.5
        )
        self.assertEqual(
            m.mrr(["a"],["b","a"]),
            0.5
        )
        self.assertEqual(
            m.hit_rate_at_k(["a"],["b","a"],1),
            0
        )

    def test_flat(self):
        mem=Memory(":memory:","demo")
        self.addCleanup(mem.close)

        mem.put("A","Orion 500")
        mem.put("A","Orion 700")

        b=FlatBaseline(max_context_chars=14)
        b.load_from_memory(mem)

        self.assertIn("Orion 700",b.flat_text)
        self.assertNotIn("500",b.flat_text)
        self.assertLessEqual(len(b.flat_text),14)
        self.assertFalse(b.ask("Orion").refused)
