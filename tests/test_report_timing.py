# SPDX-License-Identifier: AGPL-3.0-only
from pathlib import Path
import os
import unittest

from knit.report import render, timing, web
from knit.report.store import Store
from knit.report.versions import Report, Versions


class Timing(unittest.TestCase):
    def setUp(self):
        self.s = Store(":memory:", "mine")
        self.addCleanup(self.s.close)
        self.versions = Versions(self.s)
        self.v = self.versions.save(Report("Проверка", ()), "first", "", [], elapsed_ms=62800)
        web.status(self.s)

    def attempt(self, state, elapsed=2850, errors=()):
        db = self.s.db
        column = "report_id" if "report_id" in {r[1] for r in db.execute("PRAGMA table_info(editor_runs)")} else "book"
        with db:
            db.execute(f"""INSERT INTO editor_runs({column},operation,triggers,outcome,trace_id,elapsed_ms,created)
                              VALUES('mine','next','[]',?,'test',?,datetime('now','-12 seconds'))""",
                       (state,elapsed))
            db.executemany("""INSERT INTO model_calls(book,caller,parent_id,error)
                              VALUES('mine','editor','next',?)""", [(e,) for e in errors])

    def test_duration_on_page_and_in_history(self):
        self.assertEqual(timing.duration(None), "")
        self.assertEqual(timing.duration(0), "")
        self.assertEqual(timing.duration(300), "менее секунды")
        self.assertEqual(timing.duration(62800), "1 мин 3 с")
        self.assertEqual(timing.duration(3661000), "1 ч 01 мин 1 с")
        html = render.page_html(self.v, [self.v], self.s.source)
        self.assertEqual(html.count("Подготовка за 1 мин 3 с"), 2)
        self.assertEqual(web.status(self.s)["timing"]["saved"], "1 мин 3 с")

    def test_running_counts_only_this_report_attempt(self):
        self.attempt("running", errors=[None])
        with self.s.db:
            self.s.db.executemany("""INSERT INTO model_calls(book,caller,parent_id,error)
                VALUES(?,?,?,'APIConnectionError')""", [
                    ("other","editor","next"),("mine","chat","next"),("mine","editor","first")])
        data = timing.status(self.s,1,"running",dict(active=True,error=""))
        self.assertIn("запрос 2", data["stage"])
        self.assertGreaterEqual(data["elapsed_ms"], 11000)
        self.assertEqual(data["saved"], "1 мин 3 с")
        # A stale run from a stopped process cannot drive a perpetual timer.
        state = web.status(self.s)
        self.assertEqual(state["state"], "interrupted")
        self.assertIsNone(state["timing"]["elapsed_ms"])

    def test_connection_retry_and_failure_keep_saved_duration(self):
        self.attempt("error", errors=["ConnectError","APIConnectionError"])
        state = web.status(self.s)
        self.assertIn("Повторный запрос тоже не прошёл",state["rebuild"]["error"])
        self.assertIn("Версия 1 сохранена",state["rebuild"]["error"])
        self.assertEqual(state["timing"]["attempt"],"3 с")
        self.assertEqual(state["timing"]["saved"],"1 мин 3 с")
        self.assertEqual(timing.status(self.s,1,"running",dict(active=False))["stage"],"Повтор после сбоя связи")

    def test_unchanged_and_cancelled(self):
        self.attempt("unchanged",errors=["cancelled"])
        state=web.status(self.s)
        self.assertEqual(state["timing"]["stage"],"Без изменений")
        self.assertFalse(state["rebuild"]["error"])
        for outcome,expected in [("error","остановлено"), ("timeout","истекло")]:
            repeat=dict(active=False,error="")
            timing.status(self.s,None,outcome,repeat)
            self.assertIn(expected,repeat["error"])
            self.assertNotIn("Версия",repeat["error"])


@unittest.skipUnless(os.getenv("KNIT_TEST_BROWSER")=="1", "Optional local Chrome check")
class BrowserTiming(unittest.TestCase):
    def test_stale_get_timeout_and_reconnect(self):
        from tests.test_report_quotes import BrowserQuotes
        root = Path(render.__file__).parent
        scripts = "\n".join((root / f).read_text(encoding="utf-8") for f in ("findings.js","header.js"))
        html = """<!doctype html><html><head><meta charset="utf-8"><title>test</title></head>
        <body><script>
        let pollStatus, timeoutGet, unblock, mode="normal";
        const schedule=window.setTimeout;
        window.setInterval=(callback,ms)=>{ if(ms===3000) pollStatus=callback; };
        window.setTimeout=(callback,ms)=>{ if(ms===8000) timeoutGet=callback; else return schedule(callback,ms); };
        const next={enabled:true,book:"mine",report_id:"mine",version:2,state:"ok",findings:[],
                    rebuild:{available:true,active:false},timing:{saved:"3 с"}};
        const response=state=>({ok:true,status:200,json:async()=>state});
        window.fetch=async (url,options)=>{
          if (url.startsWith("/knit/repeat")) return response({...next,state:"running",
            timing:{elapsed_ms:71300,stage:"Ждём ответ модели · запрос 2"}});
          if (!url.startsWith("/knit/status")) throw Error("unexpected");
          if (mode==="late") return new Promise(resolve=>{unblock=()=>resolve(response(next))});
          if (mode==="hang") return new Promise((resolve,reject)=>{
              options.signal.addEventListener("abort",()=>reject(Error("timeout")));
          });
          return response(next);
        };
        </script><script>""" + scripts + "</script></body></html>"
        BrowserQuotes().check_page(html,"""
          await pause();
          const timer=document.getElementById("knit-timing");
          const status=document.querySelector("#knit-panel header span");
          check(timer.textContent.includes("версии 2"),"saved");
          mode="late";
          pollStatus();
          document.getElementById("knit-retry").click();
          await pause();
          unblock();
          await pause();
          check(timer.textContent.includes("запрос 2"),"stale response");
          check(timer.querySelector("time").textContent.startsWith("01:1"),"live clock");
          mode="hang";
          pollStatus();
          timeoutGet();
          await pause();
          check(timer.hidden && status.textContent.includes("Нет связи"), "offline");
          mode="normal";
          pollStatus();
          await pause();
          check(!timer.hidden && status.textContent==="Версия 2","recovery");
        """)
