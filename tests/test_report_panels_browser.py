# SPDX-License-Identifier: AGPL-3.0-only
"""KNIT_TEST_BROWSER=1: Chrome, real account gate, report routes and SQLite.

Only the surrounding Chainlit shell and the models are substitutes. The
browser uses a fresh profile and talks to a loopback-only temporary server.
"""
import asyncio
from contextlib import closing, contextmanager
import os
from pathlib import Path
import secrets
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
import uvicorn

from knit.report import chat, editor, findings, pdf, report_queue, reports, web
from knit.report.accounts import views
from knit.report.sources import Sources
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions
from tests.test_report_editor import Model


@contextmanager
def serve(app):
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off", ws="none"))
        worker = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            for _ in range(500):
                if server.started:
                    break
                time.sleep(.01)
            else:
                raise RuntimeError("Test server failed to start")
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            worker.join(timeout=5)


# Use an outer test driver to keep control across navigations and iframe reloads.
DRIVER = """
<!doctype html><meta charset="utf-8"><title>starting</title>
<iframe width="360" height="680"></iframe>
<script>
const frame = document.querySelector("iframe");
const check = (v, why) => {if (!v) throw Error(why)};
const wait = async (fn, label) => {
  document.title=label;
  for(let n=0;n<200;n++) {
    if(fn()) return;
    await new Promise(resolve=>setTimeout(resolve,50));
  }
  throw Error("timeout "+label);
};
const $ = selector => frame.contentDocument.querySelector(selector);
const prompts = [];
let accept = true;
const load = async path => {
  await new Promise(resolve=>{frame.onload=resolve; frame.src=path;});
  frame.contentWindow.confirm = text => {prompts.push(text);return accept};
  frame.contentWindow.alert = text => {throw Error(text)};
};
(async () => {
  const login = await fetch("/login", {method:"POST",body:new URLSearchParams({
    email:"owner@example.test",password:"browser test password"
  })});
  check(login.redirected && login.ok, "sign in");
"""
END = """
})().then(()=>document.title="passed").catch(e=>document.title="failed "+e.message);
</script>
"""

SHELL = """
<!doctype html><meta charset="utf-8">
<style>
*{box-sizing:border-box}body{margin:0}aside{width:260px;display:flex;flex-direction:column;height:95vh}
[data-sidebar=content]{flex:1;overflow:auto}
</style>
<div><button id="readme-button">Readme</button></div>
<aside><div data-sidebar="content"><div id="thread-history"><a href="/thread/one">Чат</a></div></div></aside>
"""


@unittest.skipUnless(os.getenv("KNIT_TEST_BROWSER") == "1", "Optional local Chrome check")
class BrowserPanels(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = self.root / "owner.sqlite"
        env = patch.dict(os.environ, KNIT_DB=str(self.db), KNIT_BOOK="mine", KNIT_AUTH="1",
                         KNIT_ADMIN_EMAIL="owner@example.test", KNIT_SMTP_HOST="", KNIT_ALLOW_REMOTE="0",
                         KNIT_PUBLIC_ORIGIN="", CHAINLIT_AUTH_SECRET=secrets.token_urlsafe(40))
        env.start()
        self.addCleanup(env.stop)
        self.app = FastAPI()
        web.install(self.app)
        accounts = views.install(self.app)
        self.assertTrue(accounts.bootstrap("browser test password"))
        with closing(Store(self.db, "mine")) as store:
            self.publish(store, "one", "Обзор", 5)
            self.second = self.publish(store, "two", "Заметки", 2)
            self.third = self.publish(store, "three", "Проект", 1)
        token = accounts.request("other@example.test", "invite")
        self.assertTrue(accounts.activate(token, "another test password"))
        foreign = accounts.lookup(accounts.login("other@example.test", "another test password"))
        with closing(Store(foreign.path, foreign.book)) as store:
            self.foreign = self.publish(store, "secret", "Скрытый", 1)
        self.edits = []
        scripts = "\n".join(Path(web.__file__).with_name(f).read_text(encoding="utf-8")
                            for f in ("collapse.js", "findings.js", "nav.js", "header.js"))

        @self.app.get("/")
        def home():
            return HTMLResponse("Knit")

        @self.app.get("/thread/{thread}")
        def thread_page():
            return HTMLResponse(SHELL + "<script>" + scripts + "</script>")

    def publish(self, store, thread, title, count):
        session = store.new_session(thread)
        key = reports.for_session(store, session)
        versions = Versions(store, key)
        report_queue.configure(store, start=True)
        for n in range(1, count+1):
            text = f"Ответ {n} из {thread}"
            refs = [store.ask(session, f"Вопрос {n}"), store.local_reply(session, text)]
            section = Section("Данные", f'<src ref="{refs[1]}">{text}</src>')
            if thread == "two" and n == count:
                section = Section(findings.TITLE, f'- <src ref="{refs[1]}">Принятый вывод</src>')
            versions.save(Report(title, (section,)), f"op{n}", f"Правка {n}", refs)
        return key

    async def edit(self, store, client, refs, operation, **kwargs):
        self.edits.append((store.report_id, refs))
        versions = Versions(store)
        previous = versions.get().report
        body = "\n".join(f'<src ref="{ref}">{store.source(ref)[0]}</src>' for ref in refs[1::2])
        return versions.save(Report(previous.title, (*previous.sections, Section("Дополнение", body))),
                             operation, "Дополнено", refs)

    def exercise(self, script):
        outer = FastAPI()

        @outer.get("/driver")
        def driver():
            return HTMLResponse(DRIVER + script.replace("FOREIGN_ID", self.foreign) + END)

        outer.mount("/", self.app)
        with patch.object(report_queue, "edit", self.edit), patch.object(editor, "edit", self.edit), \
                patch.object(report_queue, "model_client", return_value=object()), serve(outer) as url:
            output = subprocess.run([
                pdf._browser(), "--headless", "--no-first-run", "--no-default-browser-check",
                "--disable-background-networking", "--disable-component-update", "--disable-sync",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "--virtual-time-budget=30000",
                f"--user-data-dir={self.root/'profile'}", "--dump-dom", url+"/driver"
            ], check=True, timeout=40, capture_output=True, text=True,
                env={k: os.environ[k] for k in ("PATH","HOME","TMPDIR","LANG") if k in os.environ})
        self.assertIn("<title>passed</title>", output.stdout[:350])

    def test_sidebar_switch_and_account_boundaries(self):
        self.exercise("""
          await load("/thread/two");
          await wait(()=>$('#knit-reports .knit-entry') && $('#knit-findings input'),"sidebar and findings");
          for (const id of ["reports","notes","decisions"]) $("#knit-"+id+">summary").click();
          check($("#knit-decisions").open && $("#knit-decisions summary span"),"decisions shell");
          check($("#knit-reports summary span").textContent==="3","three own reports");
          check(!$("#knit-nav").textContent.includes("Скрытый"),"another user's title");
          check((await fetch("/report/FOREIGN_ID/1")).status===404,"another user's URL");
          check($("#thread-history a").getBoundingClientRect().bottom <=
                $("#knit-nav").getBoundingClientRect().top, "chat list blocked");
          check($("#knit-nav").scrollWidth <= $("#knit-nav").clientWidth,"horizontal overflow");
          $("#knit-findings input").click();
          $("#knit-findings [data-save]").click();
          await wait(()=>$("#knit-notes article")?.textContent.includes("Принятый вывод"),"accepted finding");
          check($("#knit-notes article a").href.includes("/2#sec-"),"finding provenance");
          $("#knit-notes article button").click();
          await wait(()=>!$("#knit-notes article"),"revoke");
          $("#knit-report").click();
          $(".knit-picker summary").click();
          await wait(()=>$(".knit-results [data-bind=mine]"),"picker");
          const search=$(".knit-picker input");
          search.value="обз"; search.dispatchEvent(new Event("input"));
          check($(".knit-results").childElementCount===1,"report search");
          prompts.length=0;
          accept=false;
          $(".knit-results [data-bind=mine]").click();
          await wait(()=>prompts.length,"prompt before paid catch-up");
          check(prompts[0].includes("2") && prompts[0].includes("платн"),"paid count");
          const current=await (await fetch("/knit/status?thread=two")).json();
          check(current.version===2 && current.report_id!=="mine","cancel binding");
          accept=true;
          $(".knit-results [data-bind=mine]").click();
          await wait(()=>$(".knit-picker b").textContent==="Обзор","switch report");
          await wait(()=>$("#knit-reports [aria-current]")?.textContent.includes("Чатов: 2"),"two chats");
          await wait(()=>$("#knit-panel iframe").contentDocument?.querySelector("body")?.dataset.version==="6",
                     "report updated");
          const body=$("#knit-panel iframe").contentDocument;
          for(const thread of ["one","two"]) check(body.querySelector('a.citation[href^="/thread/'+thread+'#"]'),
                                                   "reference to "+thread);
        """)
        self.assertEqual(self.edits, [("mine", ["s2.1","s2.2","s2.3","s2.4"])])
        with closing(Store(self.db, "mine")) as store:
            self.assertEqual([reports.for_thread(store, t) for t in ("one","two","three")],
                             ["mine","mine",self.third])
            self.assertEqual(Versions(store, self.second).get().number, 2)
            self.assertEqual(Versions(store, self.third).get().number, 1)
            session = store.new_session()
            model = Model("Ничего не сохранилось")
            ref = store.ask(session, "Какие выводы есть в тетради?")
            _, error = asyncio.run(chat.answer(store, session, ref, model, AsyncMock(), papers=Sources([])))
            self.assertIsNone(error)
            self.assertNotIn("Принятый вывод", str(model.requests[0]))

    def test_version_restore_compare_catchup_and_return(self):
        self.exercise("""
          frame.width=1060;
          await load("/report/mine/5");
          const history = () => $("#knit-history");
          check(history().dataset.base==="5","history");
          $('[data-compare="2,5"]').click();
          await wait(()=>$("#knit-history-diff"),"diff");
          for(const n of [2,5]) check($("#knit-history-diff").textContent.includes("Ответ "+n),"compared text");
          $('[data-restore="2"]').click();
          check(prompts[0].includes("3"),"three cancelled versions");
          await wait(()=>history()?.dataset.base==="6","version six");
          check($(".knit-report").textContent.includes("Ответ 2 из one"),"restored content");
          const link=$("a.citation[data-anchor]");
          check(link.pathname==="/thread/one","source thread");
          const response=await fetch("/knit/source?report_id=mine&anchor="+encodeURIComponent(link.dataset.anchor));
          check((await response.json()).text==="Ответ 2 из one","restored source");
          frame.contentWindow.confirm = ()=>true;
          $('[data-catchup="3"]').click();
          await wait(()=>history()?.dataset.base==="7","catch-up");
          check(!$("[data-catchup]"),"all caught up");
          frame.contentWindow.confirm = ()=>true;
          $('[data-restore="5"]').click();
          await wait(()=>history()?.dataset.base==="8","return to version 5");
          check($(".knit-report").textContent.includes("Ответ 5 из one"),"return text");
        """)
        self.assertEqual(self.edits, [("mine", [f"s1.{n}" for n in range(5, 11)])])
        with closing(Store(self.db, "mine")) as store:
            versions = Versions(store)
            self.assertEqual(len(versions.history()), 8)
            for original, restored in ((2, 6), (5, 8)):
                self.assertEqual(versions.get(original).report, versions.get(restored).report)
                self.assertEqual(versions.get(original).fragments, versions.get(restored).fragments)
