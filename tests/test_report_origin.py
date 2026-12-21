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
