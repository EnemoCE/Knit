# SPDX-License-Identifier: AGPL-3.0-only
from dataclasses import replace
import unittest

from knit.report import claims, editor, findings, model_options
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions
from tests.test_report_editor import Model, write


FIRST = '- <src ref="s1.2 d1">Две выборки</src> отличаются.'
SECOND = '2. <src ref="s1.1">Проверьте период.</src>'
BOTH = FIRST + "\n" + SECOND


class Findings(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.s = Store(":memory:")
        self.addCleanup(self.s.close)
        self.s.new_session()
        self.refs = [self.s.ask(1, "Сравнить?", [("Источник", "Статистика")]),
                     self.s.local_reply(1, "Первая группа больше")]
        self.v = Versions(self.s)

    def publish(self, body=BOTH, name="first"):
        return self.v.save(Report("Доклад", (Section(findings.TITLE, body),)), name, "Обновление", self.refs)

    def test_strict_writes_and_old_reports(self):
        for body in (FIRST + "\n* Без ссылки", "Нет списка", "- Не хватает ссылки\n" + SECOND):
            with self.assertRaisesRegex(ValueError, "пункт"):
                self.publish(body)
            self.assertFalse(self.v.history())
            self.assertFalse(claims.rows(self.s, "proposed"))
        version = self.publish()
        old = Section(findings.TITLE, FIRST + '\n- <src ref="s2.2">Старый</src>\n- Без источника')
        legacy = replace(version, report=Report("Доклад", (old,)))
        items = findings.items(legacy, self.s.source, strict=False)
        self.assertEqual(items[1]["text"], "Старый")
        self.assertEqual([len(item["fragments"]) for item in items], [2,0,0])

    def test_decisions_apply_only_to_displayed_proposals(self):
        self.publish()
        shown = [i["id"] for i in findings.pending(self.s, 1)]
        self.assertEqual(len(shown), 2)
        self.assertFalse(claims.rows(self.s))
        self.assertFalse(self.s.memory.history(claims.SOURCE))
        for ids, selected in ((shown[:1], []), (shown, [43]), (shown, [True]), (None, [])):
            with self.assertRaises(ValueError):
                findings.decide(self.s, 1, ids, selected)
        self.publish(BOTH.replace("s1.2 d1", "d1 s1.2"), "next")
        with self.assertRaises(ValueError):
            findings.decide(self.s, 1, shown, shown)
        findings.decide(self.s, 2, shown, shown[:1])
        row, = claims.rows(self.s)
        self.assertEqual((row["author"], row["kind"], row["section"], row["version"]),
                         ("model", "finding", "sec-2", 2))
        self.assertEqual(row["refs"], ["d1","s1.2"])
        self.assertEqual(row["text"], "Две выборки отличаются.")
        memory = "\n".join(row[2] for row in self.s.memory.current())
        self.assertIn(row["text"], memory)
        self.assertNotIn("Проверьте", memory)
        self.assertEqual(claims.rows(self.s, "rejected")[0]["text"], "Проверьте период.")
        self.publish(name="again")
        self.assertFalse(findings.pending(self.s, 3))
        self.assertEqual(claims.rows(self.s), [row])

    def test_removed_item_cannot_be_accepted(self):
        self.publish()
        old = [i["id"] for i in findings.pending(self.s, 1)]
        self.publish(FIRST, "next")
        shown = [i["id"] for i in findings.pending(self.s, 2)]
        self.assertEqual(shown, old[:1])
        with self.assertRaises(ValueError):
            findings.decide(self.s, 2, old, old)
        findings.decide(self.s, 2, shown, [])
        self.assertFalse(self.s.memory.history(claims.SOURCE))

    async def test_limit_feedback_and_disable(self):
        self.assertEqual(findings.options(self.s), (True, 10))
        for count in (0,-1,1.5,True,"3"):
            with self.assertRaises(ValueError):
                model_options.update(self.s, dict(reset_model=True, findings_count=count))
        model_options.update(self.s, dict(reset_model=True, findings_count=1))
        def section(body):
            call = write(body)
            call["args"]["title"] = findings.TITLE
            return call
        model = Model(section(BOTH), section("- Ссылка пропала"),
                      section('- <src ref="d1" q="Статистика">Две выборки</src> отличаются.'), "Добавлено")
        await editor.edit(self.s, model, self.refs, "edit", wishes="Короче")
        prefs = model.requests[0][1]["content"]
        self.assertIn("Короче", prefs)
        self.assertIn("«Наблюдения и выводы» — 1", prefs)
        self.assertIn("не больше 1", model.requests[1][-1]["content"])
        self.assertIn("пункт 1", model.requests[2][-1]["content"])
        self.assertEqual(len(findings.pending(self.s, 1)), 1)
        model_options.update(self.s, dict(reset_model=True, findings_enabled=False))
        self.assertFalse(findings.pending(self.s, 1))
        model = Model(section(FIRST), write("Резюме"), "Добавлено")
        version = await editor.edit(self.s, model, self.refs, "disabled")
        self.assertIn("«Наблюдения и выводы» — 0", model.requests[0][1]["content"])
        self.assertIn("выключен", model.requests[1][-1]["content"])
        self.assertEqual([s.title for s in version.report.sections], ["Итоги"])
