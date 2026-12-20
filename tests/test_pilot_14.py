# SPDX-License-Identifier: AGPL-3.0-only
"""Задача 14 «Веб-интерфейс»: knit.web на стандартной библиотеке.

Тестируются функции WebApp.process/render_page без запуска постоянного
сервера: защита POST (токен, проверка Host, лимит 256 КБ), загрузка
текста Markdown по имени без путей, экранирование HTML, версии и статус
цитат режима system.
"""
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from knit import web
from knit.memory import Memory

HOST_HEADER = "127.0.0.1:8765"
TOKEN = "tok-123"


def post_body(**fields):
    """Тело POST в form-urlencoded виде."""
    return urlencode(fields).encode("utf-8")


def headers_for(body, host=HOST_HEADER):
    return {"Host": host, "Content-Length": str(len(body))}


class WebPostGuards(unittest.TestCase):
    """Защита POST: Host, токен, лимит 256 КБ — с кодами ошибок."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "web.sqlite"
        self.app = web.WebApp(self.db, host="127.0.0.1", port=8765,
                              token=TOKEN)

    def test_wrong_host_token_and_missing_length_are_rejected(self):
        body = post_body(name="отки.md", text="отки имеют много перепонок",
                         question="что такое отки?", token=TOKEN)
        # Чужой Host отклоняется (защита от DNS-rebinding).
        with self.assertRaises(web.WebError) as ctx:
            self.app.process(headers_for(body, host="evil.example"), body)
        self.assertEqual(ctx.exception.status, 403)
        # Неверный токен отклоняется.
        bad = post_body(name="отки.md", text="текст",
                        question="вопрос?", token="не-тот")
        with self.assertRaises(web.WebError) as ctx:
            self.app.process(headers_for(bad), bad)
        self.assertEqual(ctx.exception.status, 403)
        # Полностью отсутствующий токен — тоже 403.
        no_token = post_body(name="отки.md", text="текст",
                              question="вопрос?")
        with self.assertRaises(web.WebError) as ctx:
            self.app.process(headers_for(no_token), no_token)
        self.assertEqual(ctx.exception.status, 403)
        # Без Content-Length сервер не может ограничить тело — 411.
        with self.assertRaises(web.WebError) as ctx:
            self.app.process({"Host": HOST_HEADER}, body)
        self.assertEqual(ctx.exception.status, 411)

    def test_body_limit_256kb_boundary(self):
        # Запасённое тело ровно на 1 байт больше лимита — 413.
        big = post_body(name="отки.md", text="а" * (web.MAX_BODY + 1),
                        question="вопрос?", token=TOKEN)
        with self.assertRaises(web.WebError) as ctx:
            self.app.process(headers_for(big), big)
        self.assertEqual(ctx.exception.status, 413)
        # Завышенный Content-Length при малом теле тоже отсекается.
        with self.assertRaises(web.WebError) as ctx:
            self.app.process({"Host": HOST_HEADER,
                             "Content-Length": str(web.MAX_BODY + 1)}, b"x")
        self.assertEqual(ctx.exception.status, 413)
        # Граница: ровно MAX_BODY байт проходит фильтр размера,
        # а дальше падает уже на валидации полей (400), не на лимите.
        prefix = b"name=otki.md&text=&question=&token=tok-123&pad="
        exact = prefix + b"a" * (web.MAX_BODY - len(prefix))
        self.assertEqual(len(exact), web.MAX_BODY)
        with self.assertRaises(web.WebError) as ctx:
            self.app.process(
                {"Host": HOST_HEADER,
                 "Content-Length": str(len(exact))}, exact)
        self.assertEqual(ctx.exception.status, 400)

    def test_name_rejects_paths_and_validation_errors(self):
        # Имя файла без путей: любые разделители и «..» — ошибка 400.
        for bad in ("../evil.md", "dir/file.md", "a\\b.md", "", "   ",
                    "..", "a/../../etc/passwd"):
            body = post_body(name=bad, text="текст",
                             question="вопрос?", token=TOKEN)
            with self.assertRaises(web.WebError) as ctx:
                self.app.process(headers_for(body), body)
            self.assertEqual(ctx.exception.status, 400)
        # Пустой вопрос, слишком длинный вопрос и пустой текст — тоже 400.
        for fields in (dict(name="отки.md", text="текст", question="",
                            token=TOKEN),
                       dict(name="отки.md", text="текст",
                            question="а" * (web.MAX_QUESTION + 1),
                            token=TOKEN),
                       dict(name="отки.md", text="   ",
                            question="вопрос?", token=TOKEN)):
            body = post_body(**fields)
            with self.assertRaises(web.WebError) as ctx:
                self.app.process(headers_for(body), body)
            self.assertEqual(ctx.exception.status, 400)


class WebUploadFlow(unittest.TestCase):
    """Загрузка Markdown по имени и поиск system: версии, статусы."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "web.sqlite"
        self.app = web.WebApp(self.db, host="127.0.0.1", port=8765,
                              token=TOKEN)

    def post(self, name, text, question):
        body = post_body(name=name, text=text, question=question,
                         token=TOKEN)
        return self.app.process(headers_for(body), body)

    def test_upload_gives_versions_and_system_citations(self):
        result = self.post("отки.md", "Отки имеют много перепонок",
                           "что такое отки?")
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["version"], 1)
        self.assertEqual(result["name"], "отки.md")
        self.assertEqual(len(result["citations"]), 1)
        citation = result["citations"][0]
        self.assertEqual((citation["source"], citation["version"],
                          citation["line"]), ("отки.md", 1, 1))
        # Вторая версия того же имени поднимает версию в цитатах.
        result2 = self.post("отки.md",
                            "Отки имеют много перепонок\nотки бывают разные",
                            "что такое отки?")
        self.assertEqual(result2["version"], 2)
        self.assertEqual(result2["status"], "found")
        self.assertEqual(result2["citations"][0]["version"], 2)
        # Данные легли в отдельную demo-БД, а не в основную.
        self.assertTrue(self.db.is_file())
        memory = Memory(self.db, web.BOOK)
        try:
            self.assertEqual([name for name, _, _ in memory.current()],
                             ["отки.md"])
        finally:
            memory.close()

    def test_numeric_question_without_numeric_quote_is_insufficient(self):
        # Граница статуса: вопрос про число, а в тексте чисел нет —
        # ответ «недостаточно данных», цитат нет.
        result = self.post("отки.md", "отки имеют много перепонок",
                           "сколько перепонок?")
        self.assertEqual(result["status"], "insufficient_evidence")
        self.assertEqual(result["citations"], [])
        self.assertEqual(result["answer"], "Недостаточно данных.")
        # Статус отображается на странице по-русски.
        page = self.app.render_page(result=result)
        self.assertIn("недостаточно данных", page)
        self.assertIn("Цитат нет", page)

    def test_page_escapes_html_and_hides_nothing(self):
        # Пользовательские данные не должны становиться разметкой.
        # Имя файла обязано быть «без путей» (контракт check_name), поэтому
        # в нём нет «/»: закрывающий тег со слешем имя файла не содержит.
        result = self.post("<script>alert(1).md",
                           "<b>отки</b> имеют много перепонок",
                           "<img src=x onerror=alert>?")
        page = self.app.render_page(result=result)
        self.assertNotIn("<script>", page)
        self.assertNotIn("<b>отки</b>", page)
        self.assertNotIn("<img src=x", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("&lt;b&gt;отки&lt;/b&gt;", page)
        self.assertIn("&lt;img src=x onerror=alert&gt;", page)
        # Загруженный текст дошёл до страницы целиком и экранирован —
        # даже когда статус «недостаточно данных» и цитат system нет.
        self.assertIn("&lt;b&gt;отки&lt;/b&gt; имеют много перепонок",
                      page)
        # Форма отдаёт токен в скрытом поле, страница на русском.
        self.assertIn(f'value="{TOKEN}"', page)
        self.assertIn('<form method="post"', page)
        self.assertIn("Сохранить и найти", page)
        # Страница ошибки тоже экранирует сообщение.
        error_page = self.app.render_page(error="<b>плохо</b>")
        self.assertIn("&lt;b&gt;плохо&lt;/b&gt;", error_page)


if __name__ == "__main__":
    unittest.main()