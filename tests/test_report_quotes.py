# SPDX-License-Identifier: AGPL-3.0-only
"""Optional local Chrome regression checks on isolated, synthetic file:// pages."""
from contextlib import closing
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from knit.report import pdf, render
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions


@unittest.skipUnless(os.getenv("KNIT_TEST_BROWSER")=="1", "Optional local Chrome check")
class BrowserQuotes(unittest.TestCase):
    def check_page(self, html, exercise):
        test = """
        <script>
        function check(value, why) { if (!value) throw Error(why); }
        const pause = () => new Promise(resolve => setTimeout(resolve,80));
        (async () => {
        """ + exercise + """
        })().then(() => document.title="passed").catch(error => document.title=error.message);
        </script>"""
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            page = root / "synthetic.html"
            page.write_text(html.replace("</body>", test+"</body>"), encoding="utf-8")
            output = subprocess.run([
                pdf._browser(), "--headless", "--no-first-run", "--no-default-browser-check",
                "--disable-background-networking", "--disable-component-update", "--disable-sync",
                "--host-resolver-rules=MAP * ~NOTFOUND", "--virtual-time-budget=1500",
                f"--user-data-dir={root/'profile'}", "--dump-dom", page.as_uri()
            ], check=True, timeout=30, capture_output=True, text=True,
                env={k: os.environ[k] for k in ("PATH","HOME","TMPDIR","LANG") if k in os.environ})
            self.assertIn("<title>passed</title>", output.stdout[:450])

    def test_exact_quote_return_and_unquoted_reference(self):
        with closing(Store(":memory:")) as s:
            s.new_session()
            s.ask(1, "Что нового?", [("book.md", "Сначала. Затем.")])
            body = ('<src ref="d1" q="Сначала">Один</src> <src ref="d1">В целом</src>\n\n'
                    '### Подробности\n\n<src ref="d1" q="Затем">Два</src>')
            v = Versions(s).save(Report("Работа",(Section("Глава",body),)), "one", "", [])
            html = render.page_html(v, [v], s.source)
        self.check_page(html, """
          const el = id => document.getElementById(id);
          const target = id => check(document.querySelector(":target")===el(id), "target "+id);
          const box = document.querySelector(".more");
          box.open=true;
          el("cite-3").click();
          await pause();
          target("quote-3");
          check(el("quote-3").closest("details").open, "disclosure");
          check(!el("paper-1").matches(":target"), "whole paper");
          box.open=false;
          el("quote-3").querySelector("a").click();
          await pause();
          target("cite-3");
          check(box.open, "return inside details");
          el("cite-1").click();
          await pause();
          target("quote-1");
          el("cite-2").click();
          await pause();
          target("paper-1");
          check(!document.querySelector("#sources details p:target"), "old quote");
        """)

    def test_user_assistant_markdown_and_live_ids(self):
        directory = Path(render.__file__).parent
        scripts = "".join((directory / f).read_text(encoding="utf-8") for f in ("collapse.js","findings.js","header.js"))
        html = """<!doctype html><html><head><meta charset="utf-8"><title>test</title></head>
        <body><div style="overflow:auto;height:160px" id="chat">
        <div data-step-type="user_message"><div id="step-current">
          <div class="message-content"><div class="prose">😀 Два слова. И <strong>Два</strong>    слова.</div></div>
        </div></div>
        <div data-step-type="assistant_message"><div id="step-reply">
          <div class="message-content"><div class="prose">
            <h2>Вводная</h2><p>Первое</p><h2>Разбор</h2>
            <p style="margin-top:550px">Перед <em>точной</em> <a>цитатой</a> и</p><p>после неё.</p>
            <h2>Итог</h2><p style="margin-bottom:500px">Последнее</p>
          </div></div>
        </div></div>
        <div data-step-type="assistant_message"><div class="message-content"><div class="prose">Позже</div></div></div>
        </div>
        <script>
        window.fetch = async url => ({ok:true, json:async()=>url.startsWith("/knit/source")
          ? {step:"history",index:0,role:"user",url:location.href,quote:"**Два** слова",before:"😀 Два слова. И "}
          : {enabled:false}});
        </script><script>""" + scripts + "</script></body></html>"
        self.check_page(html, """
          location.hash = "#knit-history~s1.1:15:13";
          await pause();
          const active = () => Array.from(CSS.highlights.get("knit-quote")||[])[0];
          check(active()?.startContainer.parentNode.tagName==="STRONG","second user occurrence");
          check(active().toString()==="Два    слова","whitespace");
          const reply=document.getElementById("step-reply");
          check(reply.querySelector("p:nth-of-type(2)").hasAttribute("data-knit-folded"),"folding");
          const panel = document.querySelector("#knit-panel iframe");
          const data = {step:"reply", quote:"*точной* [цитатой](https://example.invalid) и\\n\\nпосле"};
          const source = panel.contentWindow;
          window.dispatchEvent(new MessageEvent("message",{source,data,origin:"https://example.invalid"}));
          check(active()?.startContainer.parentNode.tagName==="STRONG","foreign event");
          window.dispatchEvent(new MessageEvent("message",{source,data,origin:location.origin}));

          check(active().toString().replace(/\\s+/g,"")==="точнойцитатойипосле","assistant range");
          check(!document.querySelector(".knit-highlight"),"block highlighted");
          check(document.getElementById("chat").scrollTop>350,"range scroll");
          check(!reply.querySelector("p:nth-of-type(2)").hasAttribute("data-knit-folded"),"reveal");
        """)
