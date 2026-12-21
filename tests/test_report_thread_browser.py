# SPDX-License-Identifier: AGPL-3.0-only
"""P24/P27. KNIT_TEST_THREAD=1, Playwright and KNIT_BROWSER. No live model or real data."""
from contextlib import closing
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.request import urlopen

from knit.report.accounts import Accounts
from knit.report.accounts.seed import seed
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions


@unittest.skipUnless(os.getenv("KNIT_TEST_THREAD") == "1", "Optional isolated Chainlit browser check")
class ThreadBrowser(unittest.TestCase):
    def test_seeded_history_after_login_and_reload(self):
        from playwright.sync_api import sync_playwright
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, KNIT_DB=str(root/"db.sqlite"), KNIT_AUTH="1",
            KNIT_PUBLIC_ORIGIN="", KNIT_REGISTRATION="invite", KNIT_ALLOW_REMOTE="0",
            KNIT_ADMIN_EMAIL="admin@example.test", KNIT_SMTP_HOST="", KNIT_API_KEY="",
            CHAINLIT_APP_ROOT=str(root), CHAINLIT_AUTH_SECRET=secrets.token_urlsafe(40)))
        source = root/"prepared.sqlite"
        with closing(Store(source, "demo")) as store:
            n = store.new_session("old")
            store.rename("old", "Перенесённый чат")
            q = store.ask(n, "Первый вопрос")
            a = store.local_reply(n, "Первый ответ")
            for i in range(2, 21):
                store.ask(n, f"Вопрос {i}")
                store.local_reply(n, f"Ответ {i}. " + "Текст обзора. " * 400)
            Versions(store).save(Report("Обзор", (Section("Тема", '<src ref="s1.2">Ответ</src>'),)),
                                 "one", "Первая версия", [q, a])
        index = Accounts()
        email = "teacher@example.test"
        token = index.request(email, "invite")
        seed(index, email, source)
        with index.db() as db:
            row = db.execute("SELECT * FROM accounts WHERE email=?", (email,)).fetchone()
        with closing(Store(index.path(row), row["book"])) as store:
            thread = store.threads()[0][0]
        with closing(socket.socket()) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        # Only the model is synthetic. Keep the actual app, data layer, gate,
        # socket and JS client. A second tab joins after streaming has started.
        app = root/"test_app.py"
        app.write_text("""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path.cwd()))
from knit.report import app
class Client:
    model_name = "test"
    async def astream(self, messages, **kwargs):
        for part in ["Начало ответа", " и конец ответа"]:
            yield SimpleNamespace(text=part,tool_call_chunks=[],response_metadata={"finish_reason":"stop"})
            await asyncio.sleep(4)
async def offline(*args):
    return False
app.model_client = lambda model: Client()
app.generate_title = offline
app.model_options.refresh_catalog = offline
""", encoding="utf-8")
        server = subprocess.Popen([str(Path(sys.executable).with_name("chainlit")), "run",
            str(app), "--host", "127.0.0.1", "--port", str(port), "--headless"],
            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        self.addCleanup(server.wait, timeout=15)
        self.addCleanup(server.terminate)
        for _ in range(100):
            try:
                with urlopen(url+"/login", timeout=1) as r:
                    if r.status == 200:
                        break
            except OSError:
                time.sleep(.15)
        else:
            self.fail("Chainlit did not start")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ["KNIT_BROWSER"],
                                         chromium_sandbox=True, args=["--disable-background-networking"])
            page = browser.new_context().new_page()
            page.set_default_timeout(20000)
            errors = []
            page.on("pageerror", lambda e: errors.append(e.name))
            page.goto(url+"/login")
            page.get_by_text("Регистрация преподавателя").click()
            page.fill("[name=invitation]",token)
            password = secrets.token_urlsafe(18)
            page.fill("[name=password]",password)
            page.fill("[name=confirm_password]",password+"!")
            page.locator("#show-password").click()
            self.assertEqual(page.get_attribute("[name=confirm_password]", "type"), "text")
            page.get_by_text("Зарегистрироваться", exact=True).click()
            self.assertEqual(page.input_value("[name=invitation]"),token)
            page.fill("[name=confirm_password]",password)
            page.get_by_text("Зарегистрироваться", exact=True).click()
            page.fill("[name=email]",email)
            page.fill("[name=password]",password)
            page.locator("form button:not([type=button])").click()
            page.wait_for_url(url+"/")
            page.locator("#chat-input").wait_for()
            for _ in range(2):
                start = time.monotonic()
                page.goto(url+"/thread/"+thread,wait_until="domcontentloaded")
                page.get_by_text("Первый ответ", exact=True).first.wait_for(state="attached")
                page.get_by_text("Ответ 20.", exact=False).first.wait_for(state="attached")
                self.assertLess(time.monotonic()-start,20)
                self.assertEqual(page.locator('[data-step-type="assistant_message"]').count(),20)
            page.locator("#chat-input").fill("Долгий запрос")
            page.locator("#chat-input").press("Enter")
            page.get_by_text("Начало ответа", exact=False).first.wait_for()
            tab = page.context.new_page()
            tab.goto(url+"/thread/"+thread,wait_until="domcontentloaded")
            tab.get_by_text("Готовлю ответ", exact=False).first.wait_for(state="attached")
            tab.locator("#chat-input").fill("Долгий запрос")
            tab.locator("#chat-input").press("Enter")
            page.get_by_text("и конец ответа", exact=False).first.wait_for(state="attached")
            tab.get_by_text("и конец ответа", exact=False).first.wait_for(state="attached")
            with closing(Store(index.path(row), row["book"])) as store:
                self.assertEqual(len(store.history(1)), 42)
                self.assertEqual(store.history(1)[-1][2], "Начало ответа и конец ответа")
            page.goto(url+"/knit/saved/"+thread)
            self.assertIn("Ответ 20.",page.locator("body").inner_text())
            self.assertFalse(errors, errors)
            browser.close()
