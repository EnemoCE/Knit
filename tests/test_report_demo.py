# SPDX-License-Identifier: AGPL-3.0-only
"""Exercise the actual chat tool schema through publication and optional local PDF printing."""
import os
from contextlib import closing
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from chainlit.auth import get_current_user

from knit.report import model_options, report_queue, settings, web, wishes
from knit.report.chat import answer
from knit.report.cite import chat_text
from knit.report.sources import Sources
from knit.report.store import Store
from tests.test_report_editor import Model, write


class Demo(unittest.IsolatedAsyncioTestCase):
    async def test_report_for_existing_chat(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, KNIT_DB=root + "/demo.sqlite",
                                    KNIT_BOOK="demo", KNIT_ALLOW_REMOTE="1"))
        atom = httpx.Response(200, text="""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <id>https://arxiv.org/abs/2401.12345</id><title>Тестовая статья</title>
          <summary>Аннотация</summary></entry></feed>""")
        self.enterContext(patch("knit.report.sources.arxiv.fetch", return_value=("", atom)))
        self.enterContext(patch("knit.report.sources.arxiv._last", 0))
        self.enterContext(patch("knit.report.sources.arxiv.read_page", return_value=dict(
            url="https://arxiv.org/html/2401.12345", body="Полный текст.")))
        self.enterContext(patch("knit.report.spend.check"))
        self.enterContext(patch("knit.report.spend.refresh"))
        with closing(Store()) as s:
            model_options.update(s, dict(reset_model=True, source_arxiv=True, source_web=False,
                                         source_europepmc=False, source_openalex=False, wishes="Короче"))
            papers = Sources(settings.sources_read(model_options.storage(s)))
            self.assertEqual(papers.names, ("arxiv",))
            user = s.ask(s.new_session("existing"), "Найди статью")
            client = Model(dict(name="search", id="a", args=dict(query="test", source="any")),
                           dict(name="open", id="b", args=dict(id="arxiv:2401.12345")),
                           "Ответ [d1].")
            ref, error = await answer(s, 1, user, client, AsyncMock(), papers=papers)
            self.assertIsNone(error)
            self.assertIn("Полный текст.", s.source("d1")[0])
            self.assertNotIn("d1", chat_text(s.source(ref)[0], s))
        with closing(Store()) as s:
            report_queue.configure(s, start=True)
            wishes.save(s, "Покажи метод")
            editor = Model(write('<src ref="d1" q="Полный текст.">Текст.</src>\\n\\n### Подробности\\n\\nМетод'), "Готово")
            await report_queue.drain(s, lambda: editor)
            request = editor.requests[0][1]["content"]
            self.assertLess(request.index("Короче"), request.index("Покажи метод"))
        app = FastAPI()
        app.dependency_overrides[get_current_user] = lambda: "local"
        web.install(app)
        with TestClient(app, base_url="http://localhost") as client:
            state = client.get("/knit/status?thread=existing").json()
            self.assertEqual(state["version"], 1)
            self.assertTrue(state["rebuild"]["available"])
            for view in ("/report/demo?panel=1", "/report/demo/1"):
                page = client.get(view)
                self.assertEqual(page.status_code, 200)
                self.assertIn("paper-1", page.text)
                self.assertIn("Тестовая статья", page.text)
                self.assertIn("Подробности", page.text)
            if os.getenv("KNIT_TEST_PDF") == "1":
                import pymupdf
                data = client.get("/report/demo?version=1&format=pdf").content
                self.assertTrue(data.startswith(b"%PDF"))
                with pymupdf.open(stream=data, filetype="pdf") as doc:
                    self.assertIn("Метод", "".join(p.get_text() for p in doc))
