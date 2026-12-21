# SPDX-License-Identifier: AGPL-3.0-only
"""Reader views for a single saved report. All resources are local."""
from functools import cache
from html import escape
from pathlib import Path

from markdown_it import MarkdownIt

from .timing import duration
from .markup import Citations, http_url, local_time, parse, reader_text

_LOGO = Path(__file__).with_name("brand").joinpath("knit.svg").read_text(encoding="utf-8")

CITATION_JS = """
(() => {
  function reveal(target) {
    if (!target?.closest(".knit-report")) return;
    const chapter = target.querySelector(":scope > details.chapter");
    if (chapter) chapter.open = true;
    for (let box = target.closest("details"); box; box = box.parentElement.closest("details")) {
      box.open = true;
    }
  }

  document.addEventListener("click", event => {
    const report = event.target.closest(".knit-report");
    if (!report || event.defaultPrevented) return;
    const control = event.target.closest("button[data-expand]");
    if (control) {
      report.querySelectorAll("section details").forEach(box => {
        box.open = control.dataset.expand === "all";
      });
      return;
    }
    const link = event.target.closest('a[href^="#"]');
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey) return;
    // The native hash targets an individual quote, including on reload and Back.
    // Open all ancestors synchronously, then centre it after native navigation.
    const target = document.getElementById(link.hash.slice(1));
    reveal(target);
    if (target) requestAnimationFrame(() => target.scrollIntoView({block:"center"}));
  });

  function openHash() {
    const target = document.getElementById(location.hash.slice(1));
    reveal(target);
    if (target?.closest(".knit-report")) target.scrollIntoView({block:"center"});
  }
  window.addEventListener("hashchange", openHash);
  openHash();

  window.addEventListener("beforeprint", () => {
    document.querySelectorAll(".knit-report details:not([open])").forEach(box => {
      box.dataset.printOnly = "";
      box.open = true;
    });
  });
  window.addEventListener("afterprint", () => {
    document.querySelectorAll(".knit-report details[data-print-only]").forEach(box => {
      box.open = false;
      delete box.dataset.printOnly;
    });
  });
})();
"""


def _link_attrs(href, citations, chat_link):
    if href not in citations.links:
        url = http_url(href)
        return {"href": url, "target": "_blank", "rel": "noopener noreferrer"} if url else {}
    item, target, key, quote = citations.links[href]
    attrs = {"href": "#" + target, "class": "citation", "data-ref": item.ref, "id": key}
    if item.ref.startswith("s"):
        attrs.update({"title": "сообщение в чате", "aria-label": "Сообщение в чате",
                      "data-anchor": item.anchor()})
        path = chat_link(item.ref) if chat_link else None
        if path and path.startswith("/") and not path.startswith("//") and "#knit-" in path:
            attrs.update(href=f"{path}~{item.anchor()}", target="_blank", rel="noopener noreferrer")
    elif quote:
        attrs["data-quote"] = f"quote-{quote}"
        attrs["href"] = f"#quote-{quote}"
    return attrs


def _render(version, source, demo, chat_link=None):
    """Render the saved text without raw HTML or remote images."""
    md = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")
    citations = Citations(source, for_html=True)
    title = escape(reader_text(version.report.title, source))
    parts = [f'<article class="knit-report"><h1>{title}</h1>']
    if demo:
        parts.append('<p class="notice">Демонстрационный отчёт. Работы и численные данные вымышлены.</p>')
    if version.report.sections:
        parts.append('<div class="toc" role="navigation" aria-label="Оглавление"><b>Оглавление</b><ol>')
        for section in version.report.sections:
            parts.append(f'<li><a href="#{escape(section.id)}">{escape(citations.text(section.title))}</a></li>')
        parts.append('</ol><div class="fold-controls">'
                     '<button type="button" data-expand="all">Развернуть всё</button>'
                     '<button type="button" data-expand="none">Свернуть всё</button></div></div>')
    for section in version.report.sections:
        body, _ = parse(section.body, source, citations=citations)
        tokens = md.parse(body)
        for block in tokens:
            for token in block.children or ():
                if token.type == "link_open":
                    token.attrs = _link_attrs(token.attrGet("href"), citations, chat_link)
        parts.append(f'<section id="{escape(section.id)}"><details class="chapter" open>'
                     f'<summary><h2>{escape(citations.text(section.title))}</h2></summary>')
        # Only a real top-level heading starts the final disclosure. A sample in
        # a code fence or block quote must not split the surrounding Markdown.
        split = next((i for i, t in enumerate(tokens) if t.type == "heading_open"
                      and t.level == 0 and t.tag == "h3"
                      and tokens[i+1].content.strip() == "Подробности"), None)
        parts.append(md.renderer.render(tokens[:split], md.options, {}))
        if split is not None:
            parts.append('<details class="more"><summary>Подробности</summary>')
            parts.append(md.renderer.render(tokens[split+3:], md.options, {}))
            parts.append('</details>')
        parts.append("</details></section>")
    if citations.papers or citations.messages:
        parts.append(_sources(citations, chat_link))
    parts.append("</article>")
    return "\n".join(parts)


def fragment_html(version, source, *, demo=False):
    """Bind CITATION_JS once in a host panel. Chat links carry the exact data-anchor."""
    return _render(version, source, demo)


def _sources(citations, chat_link):
    parts = ['<div id="sources">']
    if citations.papers:
        parts.append('<h2>Литература</h2><ol>')
        for ref, n in citations.papers.items():
            before, title, url, after = citations.paper(ref)
            link = (f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">'
                    f'{escape(title)}</a>') if url else escape(title)
            parts.append(f'<li><div id="paper-{n}" tabindex="-1"><strong>[{n}]</strong> '
                         f'{escape(before)}{link}{escape(after)}</div>')
            if quotes := citations.quotes.get(ref):
                parts.append(f'<details><summary>Цитируемые места ({len(quotes)})</summary>')
                for i, quote in quotes:
                    parts.append(f'<p id="quote-{i}">{escape(quote)} '
                                 f'<a href="#cite-{i}" aria-label="Вернуться к тексту">↩</a></p>')
                parts.append('</details>')
            parts.append('</li>')
        parts.append('</ol>')
    if citations.messages:
        parts.append('<h2>Из разговора</h2><ol>')
        for ref, n in citations.messages.items():
            who, text = citations.message(ref)
            link = chat_link(ref) if chat_link else None
            back = ""
            if link and (link.startswith("/") and not link.startswith("//") or http_url(link)):
                back = (f' · <a href="{escape(link)}" target="_blank" rel="noopener noreferrer">'
                        'К сообщению в чате</a>')
            quotes = citations.quotes.get(ref, [])
            extra = "".join(f'<p>{escape(q)}</p>' for _, q in quotes if q not in text)
            parts.append(f'<li id="message-{n}" tabindex="-1"><strong>{escape(who)}</strong>{back}'
                         f'<p>{escape(text)}</p>{extra}</li>')
        parts.append('</ol>')
    return "".join(parts) + "</div>"


def _local(created):
    return local_time(created).strftime("%d.%m.%Y %H:%M")


def _elapsed(version):
    value = duration(version.elapsed_ms)
    return f" · Подготовка за {value}" if value else ""


def _versions(history, current, source):
    links = []
    for v in reversed(history):
        selected = ' aria-current="page"' if v.number == current else ""
        cost = f"{v.cost_rub:.2f}".replace(".", ",")
        change = reader_text(v.change, source)
        causes = f"Реплик: {len(v.triggers)}" if v.triggers else ""
        links.append(f'<a href="?version={v.number}"{selected}><b>Версия {v.number}</b>'
                     f'<small>{_local(v.created)}</small>{escape(change)}'
                     f'<small>{causes + " · " if causes else ""}{cost} ₽{_elapsed(v)}</small></a>')
    return '<nav aria-label="Версии"><h2>Версии</h2>' + "".join(links) + "</nav>"


def page_html(version, history, source, *, demo=False, chat_link=None, history_panel=None):
    """Standalone snapshot. History is ordered from the earliest to the latest version."""
    source = cache(source)
    article = _render(version, source, demo, chat_link)
    number = version.number
    title = escape(reader_text(version.report.title, source))
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Версия {number} · Knit</title><style>{_STYLE}</style></head>
<body><header>{_LOGO}<span>Отчёт</span>
<button type="button" onclick="window.print()">Печать</button>
<a href="?version={number}&amp;format=pdf">Скачать PDF</a></header>
<div class="layout"><main>
<div class="meta">Версия {number} · {_local(version.created)}{_elapsed(version)}</div>
{article}
</main>{history_panel or _versions(history, number, source)}</div><script>{CITATION_JS}</script></body></html>"""


_STYLE = """
*{box-sizing:border-box}
body{margin:auto;padding:0 4vw;max-width:1220px;color:#232638;background:white;
 font:17px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;overflow-wrap:anywhere}
header{display:flex;align-items:center;padding:20px 0;border-bottom:1px solid #e1e3ee;gap:12px}
header svg{width:84px;margin-right:8px}
header span{font-size:15px;color:#64687c;border-left:1px solid #dddfea;padding-left:18px}
a{color:#5045ca;text-underline-offset:.2em}
header a,button{padding:9px 16px;border:1px solid #d6d9e6;border-radius:9px;
 font-family:inherit;font-size:14px;line-height:1.35;font-weight:600;
 color:inherit;background:white;cursor:pointer;text-decoration:none}
button{margin-left:auto}
header a{color:white;background:#554bd8;border-color:#554bd8}
button:hover,nav a:hover{background:#f5f5fb}
header a:hover{background:#4238be}
.layout{display:grid;grid-template-columns:minmax(0,1fr) 236px;gap:6%;padding:48px 0 80px}
.meta,nav h2{color:#62677d;font-size:14px;font-weight:600;margin:0}
.meta{color:#087468}
h1,h2,h3{letter-spacing:-.025em;line-height:1.24;text-wrap:balance}
h1{font-size:clamp(28px,3.3vw,40px);margin:12px 0 32px}
h2{font-size:1.45em;margin:1.5em 0 .65em}
h3{font-size:1.12em;margin:1.4em 0 .7em}
p{margin:.75em 0;text-wrap:pretty}
pre,code{white-space:pre-wrap;background:#f5f6fa;font-size:.92em}
pre,blockquote{margin:1em 0;padding:.6em 1em}
blockquote{border-left:3px solid #00ae99}
.notice{color:#765313;border-left:3px solid #dca539;padding-left:1em;font-size:.9em}
.toc{font-size:.92em;line-height:1.55;margin:1.5em 0;break-inside:avoid}
.toc ol{padding-left:1.5em;margin:.35em 0}
.toc li::marker{color:#62677d}
section,.citation{scroll-margin-top:1.5em}
.fold-controls{display:flex;flex-wrap:wrap;gap:.45em 1.2em;margin-top:.7em}
.fold-controls button{margin:0;padding:.3em 0;border:none;color:#5045ca;font-size:.92em}
.chapter>summary{display:flex;align-items:baseline;gap:.6em;cursor:pointer;margin:1.6em 0 .85em}
.chapter>summary::-webkit-details-marker{display:none}
.chapter>summary::before{content:"";width:.46em;height:.46em;flex:none;
 border:solid #686381;border-width:0 2px 2px 0;transform:translateY(-.16em) rotate(-45deg)}
.chapter[open]>summary::before{transform:translateY(-.24em) rotate(45deg)}
.chapter>summary:hover,.chapter>summary:hover::before{color:#5045ca;border-color:#5045ca}
.chapter>summary h2{margin:0}
table{width:100%;border-collapse:collapse;font-size:.87em;line-height:1.45}
th,td{text-align:left;vertical-align:top;padding:.65em;border:1px solid #d8dced}
th{background:#f0f1fc;color:#333964}
.citation{white-space:nowrap;font-size:.8em;font-weight:600;padding:.06em .32em;
 border-radius:.3em;text-decoration:none;background:#efedff}
.citation:hover{background:#dbd8ff}
nav{align-self:start;position:sticky;top:24px;max-height:85vh;overflow:auto;font-size:14px;line-height:1.45}
nav h2{padding:0 14px 14px}
nav a{display:block;color:inherit;text-decoration:none;border-radius:10px;padding:12px 14px}
nav b{display:block}
nav small{display:block;color:#62677d;font-size:12px;margin:.3em 0}
nav [aria-current]{background:#f0f0fd}
nav [aria-current] b,#sources strong{color:#5045ca}
#sources{margin-top:42px;border-top:2px solid #dde0ee}
#sources ol{list-style:none;padding:0;font-size:.9em}
#sources li{padding:.8em 0;color:#62677d;scroll-margin-top:2em}
#sources p{white-space:pre-wrap;margin:.2em 0;color:#34374b}
#sources summary,.more summary{cursor:pointer;color:#5045ca;font-weight:600;margin-top:.4em}
#sources details p{padding:.5em 1em;margin:.4em 0;border-left:3px solid #c6c1ff}
#sources :target,.citation:target{background:#f2f1ff;outline:4px solid #f2f1ff}
#sources details p:target{background:#fff5cb;outline:none;border-color:#e0ac30;scroll-margin:2em}
@media screen and (max-width:850px){
 .layout{display:block;padding:28px 0}
 nav{margin-top:2em;position:static;max-height:none}
 body{font-size:16px}
 header span{display:none}
 header svg{width:67px}
 header a,button{padding:8px 10px}
 table{display:block;overflow-x:auto}
 th,td{min-width:110px}
}
@page{size:A4;margin:16mm 17mm 17mm;
 @bottom-right{content:counter(page) " / " counter(pages);font:9pt Arial,sans-serif;color:#62677d}
}
@media print{
 body{padding:0;font:11pt/1.45 Arial,sans-serif;print-color-adjust:exact}
 header{padding:0 0 7pt;gap:8pt}
 header svg{width:48pt}
 header span,.meta{font-size:9pt}
 button,header a,nav,.fold-controls,.chapter>summary::before{display:none}
 .chapter>summary{display:block;list-style:none;margin:1.1em 0 .45em}
 summary{break-after:avoid;list-style:none}
 .layout{display:block;padding:10pt 0 0}
 .toc{font-size:9pt;margin:8pt 0;line-height:1.35}
 h1{font-size:20pt;margin:5pt 0 12pt}
 h2{font-size:14pt;margin:1.2em 0 .45em}
 h3{margin:1em 0 .5em}
 h1,h2,h3,h4,thead{break-after:avoid}
 tr,#sources li{break-inside:avoid}
 thead{display:table-header-group}
 td,th{padding:.5em}
 #sources{margin-top:16pt;break-inside:avoid}
 #sources li{padding:.45em 0}
 details::details-content{content-visibility:visible}
 #sources :target,#sources details p:target,.citation:target{background:none;outline:none}
 p{orphans:3;widows:3}
}
"""
