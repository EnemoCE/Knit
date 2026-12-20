import unittest
from knit.memory import Memory
from knit.search import answer

class Evidence(unittest.TestCase):
    def ask(self, body):
        m = Memory(":memory:", "test")
        self.addCleanup(m.close)
        m.put("a", body)
        return answer(m, "Сколько колец у планеты?", "system", 1)

    def test_code(self):
        self.assertEqual(self.ask("У планеты ID-47 колец нет")["citations"], [])

    def test_second(self):
        self.assertEqual(self.ask("Колец планеты много\nУ планеты 5 колец")["answer"], "У планеты 5 колец")
