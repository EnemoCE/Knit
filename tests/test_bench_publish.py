# SPDX-License-Identifier: AGPL-3.0-only
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bench import publish
from knit.report.store import Store


class Publish(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root/"report"
        self.run = self.folder/"pilot/m2"
        self.run.mkdir(parents=True)
        self.page = self.folder/"README.md"
        self.page.write_text("# Knit\n\nИсходный вывод\n")

    def test_in_place_and_staleness(self):
        args = ["bench.publish","--folder",str(self.folder)]
        with patch("sys.argv",args+["--write"]):
            publish.main()
            first = self.page.read_text()
            publish.main()
            self.assertEqual(self.page.read_text(),first)
        with patch("sys.argv",args+["--check"]):
            publish.main()
            (self.folder/"SIZE.md").touch()
            with self.assertRaises(SystemExit):
                publish.main()
        self.assertIn("Исходный вывод",first)
        self.assertIn("Опубликованных ответов пока нет",first)
        with self.assertRaises(ValueError):
            publish.update(first+publish.START, "Таблица")

    def test_group_by_trace_and_check_consistency(self):
        rows = []
        for i in range(3):
            grade = dict(verdict="correct" if i else "partial", agree=i!=1)
            rows.append(dict(protocol="report-m2",dataset_sha256="set",step=f"q{i}",repeat="1",case="reward-long",
                             method="report-only",passed=int(i!=0),trace_id=str(i//2),ms=3000 if i==2 else 1000,
                             actual=json.dumps(grade)))
        path = self.run/"questions.csv"
        with path.open("w",newline="") as file:
            csv.DictWriter(file,fieldnames=rows[0]).writeheader()
            csv.DictWriter(file,fieldnames=rows[0]).writerows(rows)
        (self.run/"answers.json").write_text(json.dumps(dict(results=[
            dict(method="report-only", context_tokens=401, cost_rub=1.5)])))
        (self.run/"summary.md").write_text("Размер по видимому тексту — 601 знаков из 1,000 (60,1 %).")
        result = publish.build(self.folder)
        self.assertIn("401 | 2/3 (66,7 %) | 1/3 (33,3 %) | 2/3 (66,7 %) | 2,00 | 1,50",result)
        self.assertIn("60,1 %",result)
        self.assertIn("часть измерений",result)
        with path.open("a",newline="") as file:
            csv.DictWriter(file,fieldnames=rows[0]).writerow(rows[0])
        with self.assertRaisesRegex(ValueError,"повтор"):
            publish.build(self.folder)

    def test_read_only_journal_spend(self):
        path = self.root/"journal.sqlite"
        db = Store(path)
        with db.db:
            db.db.execute("INSERT INTO model_calls(caller,stage,cost_rub,request,response) "
                          "VALUES('reader','pilot-m2',2.45,'личный вопрос','личный ответ')")
        db.close()
        prior = path.read_bytes()
        result = publish.build(self.folder,[path,path])
        self.assertIn("pilot-m2 | 1 | 2,45",result)
        self.assertNotIn("личный",result)
        self.assertEqual(prior,path.read_bytes())
