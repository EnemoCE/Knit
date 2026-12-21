# SPDX-License-Identifier: AGPL-3.0-only
import os
import secrets
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from knit.report import accounts, web
from knit.report.accounts import views, origin

SITE = "https://knit.example.org"
ADMIN = "owner@example.test"


class PublicSite(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        env = patch.dict(os.environ, KNIT_DB=root.name + "/site.sqlite", KNIT_AUTH="1",
                         KNIT_ADMIN_EMAIL=ADMIN, KNIT_SMTP_HOST="", KNIT_PUBLIC_ORIGIN=SITE,
                         CHAINLIT_AUTH_SECRET=secrets.token_urlsafe(40))
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("KNIT_REGISTRATION", None)
        app = FastAPI()
        web.install(app)
        self.index = views.install(app)

        @app.websocket("/ws/socket.io")
        async def socket(ws: WebSocket):
            await ws.accept()
            await ws.send_json([ws.scope["scheme"], accounts.owner().admin])
            await ws.close()

        self.client = TestClient(app, base_url="http://knit.example.org", follow_redirects=False,
                                 headers={"origin": SITE}, client=("127.0.0.1", 1234))

    def test_https_behind_http_proxy(self):
        password = secrets.token_urlsafe(18)
        self.assertTrue(self.index.bootstrap(password))
        c = self.client
        self.assertNotIn("/register", c.get("/login").text)
        self.assertEqual(c.get("/register").status_code, 404)
        self.assertEqual(c.post("/register").status_code, 404)
        self.assertIsNone(self.index.request("new@example.test", "register", password))
        with patch.object(self.index, "limit", wraps=self.index.limit) as limit:
            login = c.post("/login", data=dict(email=ADMIN, password=password),
                           headers={"X-Forwarded-For":"203.0.113.8, 192.0.2.4"})
            self.assertEqual(limit.call_args.args[0], "192.0.2.4")
        self.assertEqual(login.status_code, 303)
        cookies = login.headers.get_list("set-cookie")
        self.assertTrue(cookies and all("Secure" in cookie for cookie in cookies))
        # Simulate the proxy forwarding the browser's HTTPS cookie over loopback HTTP.
        c.headers["cookie"] = "; ".join(cookie.split(";")[0] for cookie in cookies)
        self.assertEqual(c.get("/admin").status_code, 200)
        self.assertEqual(c.get("/knit/status").status_code, 200)
        self.assertEqual(c.post("/knit/wishes", headers={"X-Knit":"1"},content="Кратко").status_code, 200)
        with c.websocket_connect("ws://knit.example.org/ws/socket.io") as ws:
            self.assertEqual(ws.receive_json(), ["wss", True])
        self.assertEqual(c.post("/admin", data=dict(action="invite",email="reader@example.test")).status_code,303)
        self.assertIn(SITE+"/reset#",c.get("/admin").text)
        for headers in ({"host":"foreign.test"},{"origin":"https://foreign.test"},{"origin":"http://knit.example.org"}):
            self.assertEqual(c.get("/login",headers=headers).status_code,403)
            self.assertEqual(c.post("/knit/wishes",headers=headers).status_code,403)
            with self.assertRaises(WebSocketDisconnect) as exc:
                with c.websocket_connect("ws://knit.example.org/ws/socket.io",headers=headers):
                    self.fail("unauthorised websocket")
            self.assertEqual(exc.exception.code, 1008)

    def test_teacher_signup_requires_single_use_invite(self):
        c = self.client
        self.assertIn('href="/teacher"', c.get("/login").text)
        self.assertIn('Регистрация преподавателя', c.get("/teacher").text)
        password = secrets.token_urlsafe(20)
        self.assertTrue(self.index.bootstrap(password))
        reset = self.index.request(ADMIN, "recover")
        email = "teacher@example.test"
        token = self.index.request(email, "invite")

        def submit(invitation):
            return c.post("/teacher", data=dict(invitation=invitation, password=password, confirm_password=password)).text

        for value in (reset, "", "https://foreign.test/reset#" + token):
            self.assertIn("Проверьте пароль", submit(value))
            self.assertIsNone(self.index.login(email, password))
        self.assertIn("Аккаунт создан", submit(SITE+"/reset#"+token))
        self.assertNotIn(token, submit(token))
        self.assertIn("Проверьте пароль", submit(token))
        subject = self.index.login(email, password)
        self.assertFalse(self.index.lookup(subject).admin)
        other = self.index.request("another@example.test", "invite")
        self.assertIn("Аккаунт создан", submit(other))
        self.assertEqual(c.get("/register").status_code, 404)

    def test_password_confirmation_and_visibility(self):
        c = self.client
        with patch.dict(os.environ, KNIT_REGISTRATION="open"):
            for path in ("/teacher", "/reset", "/register", "/login", "/verify"):
                body = c.get(path).text
                self.assertIn('id="show-password" type="button"', body)
                self.assertEqual('name="confirm_password"' in body, path not in ("/login", "/verify"))
        password = secrets.token_urlsafe(20)
        token = self.index.request("reader@example.test", "invite")
        data = dict(token=token, password=password)
        for extra in ({}, {"confirm_password":password+"!"}):
            body = c.post("/reset", data={**data, **extra}).text
            self.assertIn("Пароли не совпадают", body)
            self.assertNotIn(password, body)
            self.assertNotIn(token, body)
        self.assertIn("Пароль сохранён", c.post("/reset", data={**data, "confirm_password":password}).text)
        self.assertIsNotNone(self.index.login("reader@example.test", password))

    def test_local_and_explicit_open(self):
        self.assertEqual(self.client.get("/login", headers={"host":"localhost:8000",
                                                          "origin":"http://localhost:8000"}).status_code,200)
        with patch.dict(os.environ, KNIT_REGISTRATION="open"):
            self.assertIn("/register", self.client.get("/login").text)
            self.assertEqual(self.client.get("/register").status_code, 200)
            token = self.index.request("pending@example.test", "register", "one time password")
        self.assertFalse(self.index.activate(token, "one time password"))

    def test_fail_closed(self):
        for value in ("http://knit.example.org", SITE+"/path", "https://user@site", SITE+"?x", SITE+":99999"):
            with patch.dict(os.environ, KNIT_PUBLIC_ORIGIN=value), self.assertRaises(ValueError):
                origin.public()
        with patch.dict(os.environ, KNIT_AUTH="0"), self.assertRaises(ValueError):
            origin.public()

    def test_account_limit_is_checked_before_model_and_reload(self):
        import asyncio
        from contextlib import closing
        from unittest.mock import Mock
        from knit.report import chat, spend
        from knit.report.store import Store
        from knit.report.accounts import budget

        self.assertEqual(budget.default(), 30000)
        with patch.dict(os.environ, KNIT_USER_BUDGET_RUB="12.05"):
            self.assertEqual(budget.default(),1205)
        for bad in ("NaN","-1","1.234","1e10","inf"):
            with self.assertRaises(ValueError):
                budget.parse(bad)
        self.assertTrue(self.index.bootstrap("one time password"))
        subject = self.index.login(ADMIN, "one time password")
        client = TestClient(self.client.app, base_url="http://localhost", follow_redirects=False,
                            headers={"origin":"http://localhost"})
        self.assertEqual(client.post("/login", data=dict(email=ADMIN, password="one time password")).status_code,303)
        email = "other@example.test"
        self.assertTrue(self.index.activate(self.index.request(email,"invite"), "another password"))
        other = self.index.login(email, "another password")
        uid = other.split(".")[0]
        self.assertFalse(self.index.set_budget(other, uid, "9000"))
        def update(amount):
            return client.post("/admin",data=dict(action="budget",uid=uid,amount=amount)).status_code
        self.assertEqual(update("-1"),400)
        self.assertEqual(update("1,50"),303)
        self.assertIn('value="1.5"',client.get("/admin").text)
        self.assertIsNone(self.index.lookup(subject).budget_kopecks)
        marker = accounts._session.set((self.index,other))
        self.addCleanup(accounts._session.reset,marker)
        with closing(Store()) as store, patch.object(spend,"refresh",return_value={
                "total_rub":1.5,"reserve_rub":0,"balance_rub":None}):
            session = store.new_session()
            ref = store.ask(session,"Вопрос")
            with store.db:
                store.db.execute("INSERT INTO model_calls(book,caller,cost_rub) VALUES(?,'chat',1.50)",(store.book,))
            model = Mock(model_name="dummy", extra_body={}, temperature=1)
            with self.assertRaisesRegex(spend.UserBudgetReached,"Лимит аккаунта исчерпан"):
                asyncio.run(chat.answer(store,session,ref,model,None))
            model.astream.assert_not_called()
            self.assertEqual(update("2"),303)
            spend.check()
            self.assertEqual(update("0"),303)
            with self.assertRaises(spend.UserBudgetReached):
                spend.check()
            self.assertEqual(update(""),303)
            spend.check()

    def test_forwarded_for_ignored_outside_local_proxy(self):
        from starlette.requests import Request
        scope = dict(type="http", headers=[(b"x-forwarded-for",b"203.0.113.1")],
                     client=("192.0.2.1",123))
        self.assertEqual(origin.client_address(Request(scope)), "192.0.2.1")
        with patch.dict(os.environ, KNIT_PUBLIC_ORIGIN=""):
            scope["client"] = ("127.0.0.1",123)
            self.assertEqual(origin.client_address(Request(scope)), "127.0.0.1")
