# SPDX-License-Identifier: AGPL-3.0-only
"""No network. Pinning, redirects, provider fixtures, and a journal round trip."""
import asyncio
import json
import os
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from knit.report import journal
from knit.report.papers import QueryError
from knit.report.sources import Sources, Web, pages, tools
from knit.report.store import Store

ENV = {"KNIT_ALLOW_REMOTE": "1", "KNIT_BASE": "https://provider.test/v1",
       "KNIT_API_KEY": "test-key-not-for-journal", "KNIT_MODEL": "test"}
HTTP = httpx.AsyncClient


class SourceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ENV, clear=True))
        self.enterContext(patch("knit.report.llm.load_env"))
        self.enterContext(patch("knit.report.spend.check"))

    def transport(self, handler):
        transport = httpx.MockTransport(handler)
        self.enterContext(patch("httpx.AsyncClient", side_effect=lambda **kw: HTTP(transport=transport, **kw)))

    def dns(self, *addresses):
        answers = [(None, None, None, "", (ip, 443)) for ip in addresses]
        return self.enterContext(patch.object(asyncio.get_running_loop(), "getaddrinfo", return_value=answers))

    async def test_disabled_all_and_remote_switch(self):
        self.assertEqual(tools.schema(Sources([])), [])
        s = Sources({"web": False, "example.org": True, "other.org": False, "arxiv": True})
        self.assertEqual(s.names, ("example.org", "arxiv"))
        self.assertEqual(tools.schema(s)[0]["function"]["parameters"]["properties"]["source"]["enum"],
                         ["any", "example.org", "arxiv"])
        s = Sources(["openalex"])
        with self.assertRaises(QueryError):
            await s.search("x", "web")
        os.environ["KNIT_ALLOW_REMOTE"] = "0"
        self.assertEqual(tools.schema(s), [])
        with self.assertRaises(QueryError):
            await s.search("x")
        with self.assertRaises(QueryError):
            await Web().search("x")
        with self.assertRaises(QueryError):
            await pages.read_page("https://example.org")

    async def test_any_uses_only_enabled_and_one_failure_is_isolated(self):
        s = Sources(["europepmc", "arxiv"])
        pmc = s.providers["europepmc"]
        pmc.search_papers = AsyncMock(return_value=[dict(id="MED:1", url="https://europepmc.org/article/MED/1")])
        pmc.open_paper = AsyncMock(return_value=dict(id="MED:1", body="Text", full=True))
        s.providers["arxiv"].search = AsyncMock(side_effect=TimeoutError)
        hits = await s.search("a OR b")
        self.assertEqual(hits[0]["source"], "europepmc")
        self.assertEqual((await s.open("MED:1"))["body"], "Text")
        pmc.search_papers.assert_awaited_once_with("a OR b", 10)
        with self.assertRaises(QueryError):
            await s.open_page("https://example.org/")
        with self.assertRaises(QueryError):
            await s.open("MED:2")

    async def test_arxiv(self):
        atom = httpx.Response(200, text="""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <id>http://arxiv.org/abs/2401.12345v2</id><title>Results</title><published>2024-01-03</published>
          <author><name>Test Author</name></author><summary>My abstract</summary></entry></feed>""")
        s = Sources(["arxiv"])
        with patch("knit.report.sources.arxiv.fetch", return_value=("", atom)) as get:
            result = await s.search("all:transformer")
        self.assertEqual(httpx.URL(get.call_args.args[0]).params["search_query"], "all:transformer")
        self.assertEqual(result[0]["authors"], "Test Author")
        self.assertEqual(result[0]["year"], "2024")
        with patch("knit.report.sources.arxiv.read_page", return_value=dict(
                url="https://arxiv.org/html/2401.12345v2", body="Full text")):
            paper = await s.open(result[0]["id"])
            self.assertTrue(paper["full"])
            self.assertEqual(paper["body"], "Full text")
        with patch("knit.report.sources.arxiv.read_page", side_effect=TimeoutError):
            fallback = await s.open(result[0]["id"])
            self.assertFalse(fallback["full"])
            self.assertEqual(fallback["abstract"], "My abstract")

    async def test_openalex(self):
        doc = dict(id="https://openalex.org/W123", title="A paper", publication_year=2024,
                   authorships=[dict(author=dict(display_name="Author"))], doi="https://doi.org/10.1/test",
                   abstract_inverted_index={"test": [1, 2], "A": [0]},
                   open_access=dict(oa_url="https://example.org/paper"))
        response = httpx.Response(200, json=dict(results=[doc]))
        s = Sources(["openalex"])
        with patch("knit.report.sources.openalex.fetch", return_value=("", response)):
            found = await s.search("γδ")
        article = await s.open(found[0]["id"])
        self.assertEqual(article["abstract"], "A test test")
        self.assertEqual(article["doi"], "10.1/test")
        self.assertFalse(article["full"])
        self.assertEqual(article["url"], "https://example.org/paper")

    async def test_web_domain_and_journal(self):
        def handler(request):
            payload = json.loads(request.content)
            self.assertNotIn("Private chat", request.content.decode())
            self.assertEqual(payload["messages"][-1]["content"], "новости")
            self.assertEqual(payload["tools"][0]["parameters"]["allowed_domains"], ["example.org"])
            self.assertEqual(payload["tools"][0]["parameters"]["max_uses"], 1)
            citations = [dict(type="url_citation", url_citation=dict(title="Found", url=url, content="Snippet"))
                         for url in ("https://sub.example.org/doc", "https://badexample.org", "file:///test")]
            return httpx.Response(200, json=dict(model="provider-id", usage=dict(cost=1.5, prompt_tokens=21,
                                  server_tool_use=dict(web_search_requests=1)),
                                  choices=[dict(message=dict(annotations=citations))]))
        self.transport(handler)
        s = Sources(["example.org"])
        store = Store(":memory:")
        self.addCleanup(store.close)
        session = store.new_session()
        ref = store.ask(session, "Private chat")
        parent = journal.metadata("abc", [], temperature=1, max_tokens=1024, started_ms=1)
        show = AsyncMock()
        async def run(name, **args):
            value = await tools.execute(store, s, ref, dict(name=name, args=args, id=name), show, parent, "x")
            return json.loads(value["content"])
        hits = await run("search", source="example.org", query="новости")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["url"], "https://sub.example.org/doc")
        with patch("knit.report.sources.web.read_page", return_value=dict(
                url=hits[0]["url"], body="Full document", full=True)) as page:
            doc = await run("open_page", url=hits[0]["url"])
            page.assert_awaited_once_with(hits[0]["url"], "example.org")
        self.assertEqual(doc["ref"], "d1")
        self.assertIn("Full document", store.source("d1")[0])
        self.assertEqual((await run("open", id="d1"))["ref"], "d1")
        self.assertEqual(show.await_count, 3)
        row = store.db.execute("SELECT caller,model,cost_rub,request,trace_id FROM model_calls").fetchone()
        self.assertEqual(row[:3], ("search", "provider-id", 1.5))
        self.assertNotIn("Private chat", row[3])
        self.assertEqual(row[4], "abc")
        self.assertNotIn(ENV["KNIT_API_KEY"], "\n".join(store.db.iterdump()))
        self.assertEqual(store.db.execute("SELECT sum(cost_rub) FROM tool_calls").fetchone()[0], 1.5)

    async def test_address_rules(self):
        for url in ("ftp://example.org", "file:///root", "https://a@example.org", "https://localhost",
                    "https://name.local/", "https://[fe80::1%25en0]/"):
            with self.subTest(url=url), self.assertRaises(QueryError):
                pages.target(url)
        for ip in ("127.0.0.1", "10.0.1.1", "169.254.169.254", "0.0.0.0", "224.1.2.3",
                   "::1", "fc00::1", "::ffff:192.168.1.2", "64:ff9b::a00:1", "2002:7f00:1::"):
            with self.subTest(ip=ip):
                self.dns("8.8.8.8", ip)
                with self.assertRaises(QueryError):
                    await pages.pinned(httpx.URL("https://example.org"))
        self.dns("8.8.8.8")
        local = SimpleNamespace(family=socket.AF_INET, address="8.8.8.8")
        with patch("psutil.net_if_addrs", return_value={"local": [local]}), self.assertRaises(QueryError):
            await pages.pinned(httpx.URL("https://example.org"))

    async def test_pin_preserves_hostname_and_does_not_reresolve(self):
        dns = self.dns("8.8.8.8")
        def respond(request):
            self.assertEqual(request.url.host, "8.8.8.8")
            self.assertEqual(request.headers["host"], "example.org")
            self.assertEqual(request.extensions["sni_hostname"], "example.org")
            return httpx.Response(200, headers={"content-type":"text/html"},
                                  stream=httpx.ByteStream(b"<title>Page</title><script>not text</script>"
                                                          b"<p>X</p><p>Y</p>"))
        self.transport(respond)
        doc = await pages.read_page("https://example.org")
        self.assertEqual(dns.await_count, 1)
        self.assertEqual((doc["title"], doc["body"]), ("Page", "X\n\nY"))

    async def test_redirect_rechecks_dns_and_domain(self):
        dns = self.dns()
        dns.side_effect = [[(None, None, None, "", (ip, 443))] for ip in ("8.8.8.8", "127.0.0.1")]
        requests = []
        def respond(request):
            requests.append(request)
            return httpx.Response(302, headers={"location": "/private"})
        self.transport(respond)
        with self.assertRaises(QueryError):
            await pages.read_page("https://example.org")
        self.assertEqual(len(requests), 1)
        self.dns("8.8.8.8")
        self.transport(lambda request: httpx.Response(301, headers={"location": "https://other.example/"}))
        with self.assertRaises(QueryError):
            await pages.read_page("https://example.org", "example.org")

    async def test_size_timeout_and_encoding(self):
        self.dns("8.8.8.8")
        for headers in ({"content-type": "text/plain"}, {"content-encoding":"gzip"}):
            self.transport(lambda r: httpx.Response(200, headers=headers, stream=httpx.ByteStream(b"abc")))
            with patch.object(pages, "MAX_BYTES", 2), self.assertRaises(QueryError):
                await pages.read_page("https://example.org")
        self.transport(lambda r: asyncio.sleep(10))
        with patch.object(pages, "TIMEOUT", .01), self.assertRaises(TimeoutError):
            await pages.read_page("https://example.org")
