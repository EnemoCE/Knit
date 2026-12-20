# SPDX-License-Identifier: AGPL-3.0-only
import unittest
from urllib.parse import urlencode
from unittest.mock import patch
from knit.web import WebApp, WebError, Memory

class Ask(unittest.TestCase):
    def ask(self, **extra):
        app = WebApp(":memory:")
        data = dict(action="ask", question="<Курс>", token=app.token)
        data.update(extra)
        body = urlencode(data).encode()
        headers = {"Host": "127.0.0.1:8765", "Content-Length": str(len(body))}
        return app.render_page(app.process(headers, body))

    def test_empty(self):
        with patch.object(Memory, "put", side_effect=AssertionError):
            html = self.ask()
        self.assertIn("&lt;Курс&gt;", html)
        self.assertNotIn("Сохранено:", html)

    def test_invalid(self):
        for args in ({"token": "bad"}, {"text": "extra"}, {"question": ""}):
            with self.assertRaises(WebError):
                self.ask(**args)
