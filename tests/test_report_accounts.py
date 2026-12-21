# SPDX-License-Identifier: AGPL-3.0-only
"""In-process requests only. No external SMTP, web server, model, or live journals."""
import os
import secrets
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from knit.report import accounts, web, wishes
from knit.report.accounts import views
from knit.report.sidebar import History
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions

BASE = "http://localhost"
ADMIN = "owner@example.test"
EMAIL = "reader@example.test"
PASSWORD = "a temporary password"


class AccountsTest(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "legacy.sqlite"
        env = patch.dict(os.environ, KNIT_DB=str(self.path), KNIT_BOOK="mine", KNIT_AUTH="1",
                         KNIT_ADMIN_EMAIL=ADMIN, KNIT_SMTP_HOST="",
                         CHAINLIT_AUTH_SECRET=secrets.token_urlsafe(40))
        env.start()
        self.addCleanup(env.stop)
        self.app = FastAPI()
        web.install(self.app)
        self.index = views.install(self.app)
        history = History()

        @self.app.get("/threads")
        async def threads():
            from types import SimpleNamespace
            result = await history.list_threads(SimpleNamespace(first=10, cursor=None),
                                                SimpleNamespace(search=""))
            return result.data

        @self.app.get("/threads/{thread}")
        async def show(thread: str):
            return await history.get_thread(thread)

        @self.app.get("/preferences")
        def preferences():
            with closing(Store()) as store:
                return wishes.read(store, general=True)

        self.admin = self.client()
        self.reader = self.client()

    def client(self):
        return TestClient(self.app, base_url=BASE, follow_redirects=False, headers={"origin": BASE})

    def login(self, client, email, password=PASSWORD):
        response = client.post("/login", data={"email": email, "password": password})
        self.assertEqual(response.status_code, 303, response.text)
        self.assertIn("HttpOnly", response.headers["set-cookie"])

    def setup_users(self):
        self.assertTrue(self.index.bootstrap(PASSWORD))
        self.login(self.admin, ADMIN)
        self.reader.post("/register", data={"email": EMAIL, "password": PASSWORD})
        _, _, link = self.index.links()[0]
        self.assertIn(link, self.admin.get("/admin").text)
        self.assertIn("Теперь можно", self.reader.post("/verify", data={
            "token": link.split("#")[1], "password": PASSWORD}).text)
        self.login(self.reader, EMAIL)
        self.assertNotIn(link, self.admin.get("/admin").text)
        return next(row for row in self.index.users() if row["email"] == EMAIL)

    def seed(self, path, book, name, cost):
        with closing(Store(path, book)) as store:
            n = store.new_session(name)
            store.ask(n, name)
            store.local_reply(n, "Ответ")
            Versions(store).save(Report(name, (Section("Тема", "Данные"),)), "first", "", ["s1.1","s1.2"])
            wishes.save(store, name, general=True)
            with store.db:
                store.db.execute("""INSERT INTO model_calls(book,caller,stage,user_ref,cost_rub,balance_rub)
                                 VALUES(?,'chat','chat','s1.1',?,123456)""", (store.book, cost))

    def test_isolation_in_both_directions_including_admin_and_legacy_data(self):
        self.seed(self.path, "mine", "legacy-chat", 14)
        row = self.setup_users()
        self.assertEqual(self.reader.get("/threads").json(), [])
        book = self.reader.get("/knit/status").json()["book"]
        self.assertNotEqual(book, "mine")
        self.seed(self.index.path(row), book, "private-chat", 29)
        for client, own, other, name, hidden, total in (
                (self.admin, "mine", book, "legacy-chat", "private-chat", 14),
                (self.reader, book, "mine", "private-chat", "legacy-chat", 29)):
            self.assertEqual([x["id"] for x in client.get("/threads").json()], [name])
            self.assertIsNone(client.get("/threads/" + hidden).json())
            self.assertIn(name, client.get("/threads/" + name).text)
            self.assertEqual(client.get("/preferences").json(), name)
            self.assertIn(name, client.get("/report/" + own).text)
            for suffix in ("", "/1", "?format=pdf", "?format=md", "?format=tags"):
                self.assertEqual(client.get("/report/" + other + suffix).status_code, 404)
            self.assertEqual(client.get("/dashboard/" + other).status_code, 404)
            self.assertEqual(client.get("/dashboard").status_code, 200)
            spending = client.get("/knit/spending?thread=" + name).text
            self.assertIn(f"{total},00", spending)
            self.assertNotIn("123", spending)
        self.assertEqual(self.reader.get("/admin").status_code, 403)
        status = self.admin.get("/admin").text
        self.assertIn("29.00", status)
        self.assertNotIn("private-chat", status)

    def test_facts_and_claims_are_private_even_with_identical_row_ids(self):
        from knit.report import claims
        row = self.setup_users()
        other = self.reader.get("/knit/status").json()["book"]
        for path, book, text in [(self.path, "mine", "Моя заметка"),
                                 (self.index.path(row), other, "Другая заметка")]:
            with closing(Store(path, book)) as s:
                ref = s.ask(s.new_session(), "Запиши идею: " + text)
                self.assertEqual(claims.note(s, ref, text, "idea")["id"], 1)
        headers = {"x-knit":"1"}
        mine = "/report/mine/facts"
        theirs = "/report/" + other + "/facts"
        data = {"action":"revoke", "id":"1"}
        self.assertEqual(self.reader.get(mine).status_code, 404)
        self.assertEqual(self.admin.post(theirs, headers=headers, json=data).status_code, 404)
        self.assertEqual(self.admin.post(mine, json=data).status_code, 403)
        self.assertIn("Другая заметка", self.reader.get(theirs).text)
        self.assertNotIn("Моя заметка", self.reader.get(theirs).text)
        with patch.object(web.queue, "update_decisions") as update:
            self.admin.post(mine, headers=headers, json={"action":"enable"})
            self.assertEqual(self.admin.post(mine, headers=headers, json=data).status_code, 200)
            update.assert_not_called()
        self.assertNotIn("Моя заметка", self.admin.get(mine).text)
        self.assertIn("Другая заметка", self.reader.get(theirs).text)
        self.assertIn("Включить учёт фактов", self.reader.get(theirs).text)

    def test_gate_scope_and_server_side_logout(self):
        with self.assertRaises(PermissionError):
            Store()
        for path in ("/report/mine?format=pdf", "/knit/status", "/threads", "/admin", "/dashboard"):
            self.assertEqual(self.reader.get(path).status_code, 401)
        self.assertEqual(self.reader.get("/").headers["location"], "/login")
        # A no-referrer policy would produce Origin: null on native form POST.
        self.assertEqual(self.reader.get("/login").headers["referrer-policy"], "same-origin")
        with self.assertRaises(WebSocketDisconnect):
            with self.reader.websocket_connect("/ws/socket.io"):
                self.fail("anonymous websocket")
        self.assertEqual(self.reader.post("/login", headers={"origin": "http://example.test"}).status_code, 403)
        self.assertEqual(self.reader.get("/register", headers={"host": "bad.test"}).status_code, 403)
        self.assertTrue(self.index.bootstrap(PASSWORD))
        self.login(self.admin, ADMIN)
        copy = self.client()
        copy.cookies.update(self.admin.cookies)
        self.assertIn(ADMIN, self.admin.get("/account").text)
        self.admin.post("/logout")
        self.assertEqual(copy.get("/threads").status_code, 401)
        self.assertEqual(self.reader.get("/threads", headers={"cookie": "access_token=invalid"}).status_code, 401)

    def test_registration_verification_reset_revocation_and_salt(self):
        args = dict(email=EMAIL, password=PASSWORD)
        with self.assertLogs("knit.report.accounts", "INFO") as logs:
            new = self.reader.post("/register", data=args)
        token = self.index.links()[0][2].split("#")[1]
        self.assertNotIn(token, repr(logs.output))
        self.assertNotIn(PASSWORD, repr(logs.output))
        self.assertIsNone(self.index.login(EMAIL, PASSWORD))
        self.assertFalse(self.index.activate(token, "someone else password"))
        self.assertTrue(self.index.activate(token, PASSWORD))
        self.assertFalse(self.index.activate(token, PASSWORD))
        self.assertEqual(new.text, self.reader.post("/register", data=args).text)
        self.assertTrue(self.index.bootstrap(PASSWORD))
        with self.index.db() as db:
            dump = "\n".join(db.iterdump())
            self.assertNotIn(PASSWORD, dump)
            self.assertNotIn(token, dump)
            self.assertEqual(db.execute("SELECT count(DISTINCT password) FROM accounts").fetchone()[0], 2)
        self.login(self.reader, EMAIL)
        first = self.reader.post("/recover", data={"email": EMAIL})
        other = self.reader.post("/recover", data={"email": "unknown@example.test"})
        self.assertEqual(first.text, other.text)
        self.assertEqual(self.index.links(), [])
        token = self.index.request(EMAIL, "recover")
        self.assertTrue(self.index.activate(token, "new temporary password"))
        self.assertEqual(self.reader.get("/knit/status").status_code, 401)
        self.assertIsNone(self.index.login(EMAIL, PASSWORD))
        self.login(self.reader, EMAIL, "new temporary password")

    def test_expiry_admin_controls_and_invitations(self):
        row = self.setup_users()
        token = self.index.request(EMAIL, "recover")
        with patch("knit.report.accounts.time.time", return_value=10**10):
            self.assertFalse(self.index.activate(token, PASSWORD))
        def action(name, client=self.admin):
            return client.post("/admin", data={"uid":row["uid"], "email":EMAIL, "action":name}).status_code
        self.assertEqual(action("promote", self.reader), 403)
        self.assertEqual(action("block"), 303)
        self.assertEqual(self.reader.get("/threads").status_code, 401)
        self.assertIsNone(self.index.login(EMAIL, PASSWORD))
        self.assertEqual(action("unblock"), 303)
        self.assertFalse(self.index.activate(token, PASSWORD))
        self.assertEqual(action("promote"), 303)
        self.login(self.reader, EMAIL)
        self.assertEqual(self.reader.get("/admin").status_code, 200)
        self.assertEqual(action("recover"), 303)
        self.assertNotIn("/reset#", self.reader.get("/admin").text)
        self.admin.post("/admin", data={"action":"invite", "email":"new@example.test"})
        self.assertIn("Создать пароль", self.admin.get("/admin").text)

    def test_no_first_admin_by_email_and_limits_persist(self):
        self.assertIsNone(self.index.request(ADMIN, "register", PASSWORD))
        self.assertIsNone(self.index.login(ADMIN, PASSWORD))
        with patch.dict(os.environ, KNIT_ADMIN_EMAIL=EMAIL):
            again = accounts.Accounts()
            self.assertEqual(next(again.users())["email"], ADMIN)
        for action in ("login", "register"):
            for _ in range(8):
                self.assertTrue(self.index.limit("local", EMAIL, action))
            self.assertFalse(again.limit("other", EMAIL, action))
        with patch.dict(os.environ, CHAINLIT_AUTH_SECRET=""):
            with self.assertRaises(RuntimeError):
                accounts.Accounts()
        with patch.dict(os.environ, KNIT_AUTH="0"), closing(Store()) as local:
            self.assertEqual(local.book, "mine")

    def test_smtp_only_with_mock_transport(self):
        with patch.dict(os.environ, KNIT_SMTP_HOST="smtp.test", KNIT_SMTP_FROM="service@example.test"), \
                patch("knit.report.accounts.views.smtplib.SMTP") as smtp:
            self.index.demo = False
            self.assertFalse(self.index.bootstrap(PASSWORD))
            self.reader.post("/register", data={"email": ADMIN, "password": PASSWORD})
            session = smtp.return_value
            session.starttls.assert_called_once()
            mail = session.send_message.call_args.args[0]
            self.assertIn("/verify#", mail.get_content())
            self.assertNotIn(PASSWORD, mail.get_content())
            self.assertEqual(self.index.links(), [])
