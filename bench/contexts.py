# SPDX-License-Identifier: AGPL-3.0-only
"""Read only the completed calibration. No report, private chat or answer key here."""
import json
import re
import sqlite3
from contextlib import closing

from knit.report.papers import EuropePMC
from .limits import StopRun


def load_dialog(folder):
    messages, first, papers, candidates = {}, {}, [], {}
    uri = (folder/"journal.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        exchanges = db.execute("SELECT n,session,ref,trace_id FROM exchanges "
                               "WHERE done_ms IS NOT NULL ORDER BY n").fetchall()
        if [row[0] for row in exchanges] != list(range(1, 21)):
            raise StopRun("Для М1 нужны ровно 20 завершённых обменов калибровки")
        for n, session, ref, trace in exchanges:
            question, = db.execute("SELECT text FROM chat_messages WHERE ref=?", (ref,)).fetchone()
            messages[ref] = question
            pieces = []
            for finish, raw, address in db.execute("""
                    SELECT finish_reason,response,reply_ref FROM model_calls
                    WHERE trace_id=? AND caller='chat' AND error IS NULL ORDER BY rowid""", (trace,)):
                if finish == "tool_calls":
                    pieces.append(json.loads(raw)["content"])
                elif address:
                    messages[address] = "".join(pieces) + raw
            if len(messages) != 2*n:
                raise StopRun(f"Потерян ответ {n}")
            if session == 1:
                first = messages.copy()
            for name, output in db.execute("""
                    SELECT name,output FROM tool_calls WHERE trace_id=? ORDER BY started_ms,rowid""", (trace,)):
                data = json.loads(output)
                if name == "open_paper" and data.get("ref"):
                    papers.append(data)
                elif name == "search_papers" and isinstance(data, list):
                    for hit in data:
                        if hit.get("full") and hit.get("pmcid"):
                            candidates.setdefault(hit["id"], hit)
    opened = {p["url"] for p in papers}
    return first, messages, papers, [h for h in candidates.values() if h["url"] not in opened]


def transcript(messages):
    return "\n\n".join(f"[{ref}] {text}" for ref, text in messages.items())


def article_text(text):
    # Correspondence addresses in full-text articles are irrelevant to M1.
    return re.sub(r"[\w.%+-]+@[\w.-]+\.[a-zA-Z]{2,}", "[контакт удалён]", text)


def size(tok, text):
    return len(tok.encode(text, add_special_tokens=False).ids)


def targets(base):
    """Do not count the same context twice if a target is already reached."""
    last = base
    for factor in (2,4):
        value = min(base*factor,800_000)
        if value > last:
            yield f"articles-{factor}x", value
            last = value


async def contexts(folder, tok, cache):
    first, messages, papers, hits = load_dialog(folder)
    yield "session", transcript(first)
    text = transcript(messages)
    yield "full-chat", text
    # Retain the same articles, repetitions and order as in the measurement.
    for p in papers:
        text += f"\n\n[{p['ref']}] {article_text(p['text'])}"
    yield "articles", text
    cache.mkdir(exist_ok=True, parents=True)
    source = EuropePMC()
    source.hits.update({h["id"]: h for h in hits})
    pool = iter(hits)
    extras = ""
    base = size(tok, text)
    available = base
    for method, target in targets(base):
        while available < target:
            hit = next(pool, None)
            if hit is None:
                raise StopRun("Не хватило открытых статей из выдачи для дополнительного контекста")
            if not re.fullmatch(r"PMC[0-9]+", hit["pmcid"]):
                continue
            path = cache / (hit["pmcid"] + ".txt")
            if not path.exists():
                article = await source.open_paper(hit["id"])
                if not article["full"]:
                    continue
                path.write_text(article["body"], encoding="utf-8")
            chunk = f"\n\n[{hit['id']}] {hit['title']} {hit['url']}\n" + article_text(path.read_text(encoding="utf-8"))
            extras += chunk
            available += size(tok,chunk)
        # Only the appended distractors may end partway through an article.
        lo, hi = 0, len(extras)
        while lo < hi:
            mid = (lo+hi+1)//2
            if size(tok, extras[:mid]) <= target-base:
                lo = mid
            else:
                hi = mid-1
        candidate = text+extras[:lo]
        while size(tok,candidate) > target:
            candidate = candidate[:-8]
        yield method, candidate
