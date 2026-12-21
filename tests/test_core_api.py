# SPDX-License-Identifier: AGPL-3.0-only
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from knit.memory import Memory

try:
    import fastapi
except ModuleNotFoundError as e:
    if e.name != "fastapi":
        raise
    fastapi = None

if fastapi:
    from fastapi.testclient import TestClient

    from knit.api import create_app


class MemoryContract(unittest.TestCase):
    def test_versions(self):
        with closing(Memory(":memory:", "a")) as m:
            self.assertEqual(m.put(name="x", body="a"), 1)
            self.assertEqual(m.put("x", "a"), 1)
            self.assertEqual(m.put("x", "b"), 2)
            m.put("a", "c")
            self.assertEqual(m.history(name="x"), [(1, "a"), (2, "b")])
            self.assertEqual(m.current(), [("a", 1, "c"), ("x", 2, "b")])
            self.assertEqual(m.history("other"), [])


@unittest.skipUnless(fastapi, "Install requirements-api.txt")
class Api(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "db.sqlite"
        self.c = self.client("a")

    def client(self, book):
        return self.enterContext(
            TestClient(create_app(self.path, book), base_url="http://localhost")
        )

    def put(self, name, body):
        r = self.c.put("/v1/sources", json={"name": name, "body": body})
        self.assertEqual(r.status_code, 200)
        return r.json()["version"]

    def fact(self, name, value):
        self.put(name, "intro\nОрион " + value)
        data = {
            "source": name,
            "version": 1,
            "line": 2,
            "subject": "Орион",
            "key": "цена",
            "value": value,
            "day": "2026-01-01",
            "confidence": 0.8,
        }
        return self.c.post("/v1/facts", json=data).json()["id"]

    def search(self, **params):
        return self.c.post("/v1/search", json=dict(question="Орион", **params)).json()

    def test_parallel(self):
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(
                list(pool.map(lambda _: self.put("x", "same"), range(12))), [1] * 12
            )

    def test_sources(self):
        self.put("a/b", "x\ny")
        self.assertEqual(self.put("a/b", "z"), 2)
        self.assertEqual(
            self.c.get("/v1/history", params={"name": "a/b"}).json()[1]["body"], "z"
        )
        self.assertEqual(
            self.c.get(
                "/v1/citation", params={"name": "a/b", "version": 1, "line": 2}
            ).json()["quote"],
            "y",
        )
        self.assertEqual(self.c.get("/v1/history?name=no").status_code, 404)

    def test_isolation(self):
        i = self.fact("a", "100")
        c = self.client("b")
        self.assertEqual(c.get("/v1/sources").json(), [])
        self.assertFalse(c.post(f"/v1/facts/{i}/retract").json()["changed"])
        self.assertIn("100", self.search()["text"])

    def test_decisions(self):
        self.fact("a", "100")
        i = self.fact("b", "200")
        url = "/v1/facts"
        params = {"subject": "Орион", "key": "цена"}
        self.assertEqual(self.c.get(url, params=params).json()["status"], "conflict")
        self.assertEqual(self.search()["items"], [])
        self.assertEqual(
            self.c.post(f"{url}/{i}/choose", json={"reason": "new"}).status_code, 200
        )
        self.assertEqual(self.c.get(url, params=params).json()["value"], "200")
        self.assertIn("200", self.search()["text"])
        self.assertNotIn("100", self.search()["text"])
        self.fact("c", "300")
        self.assertEqual(self.search()["text"], "")
        self.c.post(f"{url}/{i}/retract")
        self.assertEqual(self.c.get(url, params=params).json()["status"], "conflict")

    def test_budget(self):
        self.put("a", "Орион 150")
        self.assertEqual(self.search(char_budget=2)["items"], [])
        self.assertEqual(self.search()["items"][0]["quote"], "Орион 150")

    def test_validation(self):
        r = self.c.post("/v1/search", json={"question": "private", "top_k": True})
        self.assertEqual(r.status_code, 422)
        self.assertNotIn("private", r.text)
        self.assertEqual(
            self.c.put("/v1/sources", json={"name": "a", "body": " "}).status_code, 422
        )
        self.assertEqual(
            self.c.post("/v1/facts/999/choose", json={"reason": "x"}).status_code, 409
        )

    def test_boundaries(self):
        self.assertEqual(
            self.c.get("/health", headers={"Host": "external.example"}).status_code, 400
        )
        self.assertEqual(
            self.c.get(
                "/health", headers={"Origin": "https://external.example"}
            ).status_code,
            403,
        )
        self.assertEqual(self.c.get("/health").headers["cache-control"], "no-store")
