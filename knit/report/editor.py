# SPDX-License-Identifier: AGPL-3.0-only
"""One bounded editor transaction. Only the final message can publish a draft."""
import asyncio
import json
import re
import time
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from . import claims, findings, journal, spend, report_size
from .markup import ADDRESS, canonical_body, escape_source, parse
from .bibliography import heading
from .versions import Report, Section, Versions

PROMPTS = Path(__file__).with_name("prompts")
TOOLS = json.loads((PROMPTS / "editor-tools.json").read_text(encoding="utf-8"))


def size(text):
    return (len(text.encode()) + 2) // 3


def prompt(name):
    return (PROMPTS / f"editor-{name}.md").read_text(encoding="utf-8").strip()


def inputs(store, report, triggers, threshold, preview=2000):
    blocks, refs, works = [], set(triggers), []
    for ref in triggers:
        text, exchange = store.source(ref)
        role = next(role for address, role, _ in exchange if address == ref)
        if role == "assistant" and exchange.replaces:
            refs.add(exchange.replaces)
            blocks.append(f"[ответ {exchange.replaces} заменён на {ref}]")
        blocks.append(f"[{ref} {'пользователь' if role == 'user' else 'ассистент'}]\n{escape_source(text)}")
        for num, name in store.db.execute("""
            SELECT num,coalesce(title,name) FROM chat_documents LEFT JOIN chat_papers USING(book,num)
            WHERE book=? AND message=? ORDER BY num""", (store.book, ref)):
            refs.add(f"d{num}")
            works.append(name.casefold())
            body, material = store.source(f"d{num}")
            meta = material.metadata
            excerpt = body
            if preview:
                if meta.get("title"):
                    excerpt = meta.get("abstract") or "Аннотации нет. Полный текст доступен через open_source."
                elif len(body) > preview:
                    excerpt = body[:preview]+"…"
            blocks.append(f"[d{num}] {escape_source(heading(meta))} (≈ {size(body)} токенов)\n"
                          + escape_source(excerpt))
    blocks.extend(claims.editor_notes(store, triggers))
    rendered = report.render()
    visible = {s.id for s in report.sections}
    if size(rendered) > threshold:
        new = "\n".join(blocks).casefold()
        for num, title in store.db.execute("SELECT num,title FROM chat_papers WHERE book=?", (store.book,)):
            if title and title.casefold() in new:
                refs.add(f"d{num}")
                works.append(title.casefold())
        visible.clear()
        parts = ["# " + report.title]
        for s in report.sections:
            linked = {f.ref for f in parse(s.body, store.source)[1]}
            names = re.findall(r'\b[A-ZА-ЯЁ][\w-]+(?: et al\.?)?[, (]+\d{4}', s.body)
            if refs & linked or any(w in s.body.casefold() for w in works) or any(
                    name.casefold() in new for name in names):
                visible.add(s.id)
                body = s.body
            else:
                body = f"[{size(s.body)} токенов, начало] " + re.sub(r"<[^>]+>", "", s.body)[:160]
            parts.append(f"## [{s.id}] {s.title}\n{body}")
        rendered = "\n\n".join(parts)
    current = report_size.measure(report, report_size.conversation(store.db, store.book, triggers=triggers, report_id=store.report_id))
    if not report.sections:
        current = report_size.Size(current.chat, 0, 0)
    blocks.append(current.instruction())
    messages = [dict(role="system", content=(PROMPTS / "editor.md").read_text(encoding="utf-8")),
                dict(role="user", content=rendered + "\n\n# Новый обмен\n" + "\n\n".join(blocks))]
    return messages, visible, sorted(refs)


def validate_tables(body):
    """Catch a Markdown table outside a source block before the model commits it."""
    outside = re.sub(r"<src\s[^>]*>.*?</src>", "", body, flags=re.S)
    outside = re.sub(r"^```.*?^```[^\n]*", "", outside, flags=re.S | re.M)
    if re.search(r"^.*\|.*\n[ \t]*\|?[ \t]*:?-+:?[ \t]*\|[ \t]*:?-+", outside, re.M):
        raise ValueError("Таблица без общей ссылки. Оберните таблицу одним тегом src. Для материала укажите один адрес и цитату q.")


def validate_text(text, source):
    # Only the attributes on a valid opening tag are private to the editor.
    visible = re.sub(r'<src\b(?:[^">]|"[^"]*")*>', "", text)
    for address in set(re.findall(rf"\b{ADDRESS}\b", visible)):
        try:
            source(address)
        except ValueError:
            continue
        raise ValueError(f"В тексте стоит служебный адрес {address}. "
                         "Назови работу по авторам и году; адрес оставь только в ref")


def auto_summary(before, after):
    old = {s.id:s for s in before.sections}
    new = {s.id for s in after.sections}
    parts = []
    for label, names in [
        ("Добавлены разделы", [s.title for s in after.sections if s.id not in old]),
        ("Изменены разделы", [s.title for s in after.sections if s.id in old and old[s.id] != s]),
        ("Удалены разделы", [s.title for s in before.sections if s.id not in new]),
    ]:
        if names:
            parts.append(label + " · " + ", ".join(names))
    if before.title != after.title:
        parts.append("Обновлён заголовок")
    return ". ".join(parts) or "Изменён порядок разделов"


class Draft:
    def __init__(self, versions, report, visible):
        self.versions, self.title = versions, report.title
        self.sections, self.visible = list(report.sections), visible
        self.pending = set()
        self.serial = 0
        self.last_new = None

    def snapshot(self):
        return Report(self.title, tuple(replace(s, id="new") if s.id.startswith("draft-") else s
                                        for s in self.sections))

    def apply(self, name, args, *, replay=False):
        if name == "open_source":
            text, exchange = self.versions.open_source(args["ref"])
            return dict(text=escape_source(text), exchange=[(a, r, escape_source(t)) for a, r, t in exchange],
                        status=exchange.status, replaced_by=exchange.replaced_by, replaces=exchange.replaces)
        if name == "finish":
            summary = " ".join(args["summary"].split())
            if not summary:
                raise ValueError("Нужен непустой итог")
            if self.pending:
                raise ValueError("Остались отклонённые правки. Исправь только их и повтори finish.")
            return dict(summary=summary)
        if name == "set_title":
            if not replay:
                validate_text(args["title"],self.versions.source)
            self.title = Report(args["title"].strip(), ()).title
            return dict(title=self.title)
        key = args["id"]
        ids = [s.id for s in self.sections]
        if key != "new" or name != "write_section":
            if key not in ids:
                raise ValueError(f"Нет раздела {key}")
            pos = ids.index(key)
            if name == "read_section":
                self.visible.add(key)
                section = self.sections[pos]
                return dict(title=section.title, body=section.body)
            if key not in self.visible:
                raise ValueError(f"Сначала read_section({key})")
        if name == "delete_section":
            self.sections.pop(pos)
            return dict(deleted=key)
        if name != "write_section":
            raise ValueError("Нет такого инструмента")
        section = Section(args["title"].strip(), args["body"].strip(), key)
        if not section.body:
            raise ValueError("Пустой раздел")
        Report(self.title, (section,))
        if not replay and key == "new" and findings.is_findings(section.title) and not findings.options(self.versions.store)[0]:
            return dict(skipped="Раздел выключен в настройках.")
        if not replay:
            findings.validate(section, self.versions.store)
        body, fragments = canonical_body(section.body, self.versions.source, require_quotes=not replay)
        section = replace(section, body=body)
        validate_tables(section.body)
        if not replay:
            validate_text(section.title, self.versions.source)
            validate_text(section.body, self.versions.source)
        if key == "new":
            after = args.get("after") or (self.last_new if self.last_new in ids else None)
            if after and after not in ids:
                raise ValueError(f"Нет раздела {after}. Доступны {ids}")
            self.serial += 1
            key = f"draft-{self.serial}"
            self.sections.insert(ids.index(after)+1 if after else len(ids), replace(section, id=key))
            self.visible.add(key)
            self.last_new = key
        else:
            self.sections[pos] = section
        self.quote_matches = [dict(method=f.match, sha256=f.quote_checksum) for f in fragments if f.match != "source"]
        return dict(written=key)

    def call(self, store, ref, call, parent, model):
        name, args = call["name"], call["args"]
        started = time.time_ns() // 1_000_000
        target = (name, args.get("title") if args.get("id") == "new" else args.get("id"))
        error = None
        try:
            result = self.apply(name, args)
            self.pending.discard(target)
            if "written" in result:
                self.pending.discard((name,result["written"]))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            error = str(exc)
            result = dict(error=error)
            if name in ("write_section", "delete_section", "set_title"):
                self.pending.add(target)
        meta = {k: parent[k] for k in ("trace_id", "temperature", "max_tokens", "prompt_sha")}
        with store.db:
            journal.insert(store.db, "tool_calls", book=store.book, user_ref=ref, name=name,
                           input=journal.pack(args), output=journal.pack(result), model=model,
                           span_id=uuid4().hex, parent_id=parent["span_id"], kind="tool",
                           tool_call_id=call["id"], started_ms=started, error=error,
                           elapsed_ms=time.time_ns()//1_000_000-started, cost_rub=0,
                           outcome=("rejected" if target in self.pending else "error") if error else "ok",
                           state_read=journal.pack({"source": args.get("ref"), "section": args.get("id")}),
                           state_written=journal.pack({**{k:v for k,v in result.items() if k in ("written","deleted") or (name == "set_title" and k == "title")},
                                                       **({"quotes": self.quote_matches} if "written" in result and self.quote_matches else {})}),
                           **meta)
        return dict(role="tool", tool_call_id=call["id"], content=journal.pack(result))


async def step(store, client, messages, info, state, ref):
    start = time.monotonic()
    elapsed = lambda: round((time.monotonic()-start)*1000)
    usage, calls, text = {}, [], ""
    model = client.model_name
    first = finish = combined = error = None
    try:
        if store.track_spend:
            spend.check()
        async for part in client.astream(messages, tools=TOOLS):
            meta = part.response_metadata
            usage.update(meta.get("raw_usage") or {})
            finish = meta.get("finish_reason") or finish
            model = meta.get("model_name") or model
            if first is None and (part.text or part.tool_call_chunks):
                first = elapsed()
            text += part.text
            if part.tool_call_chunks:
                combined = part if combined is None else combined + part
        if combined is not None:
            calls = combined.tool_calls
        if finish in ("length", "content_filter"):
            error = finish
        elif (combined and combined.invalid_tool_calls) or (not calls and (
                finish == "tool_calls" or not text.strip() or "<tool_call>" in text)):
            error = "invalid_response"
    except spend.BudgetReached:
        error = "budget"
        usage = {"cost": 0}
        raise
    except asyncio.CancelledError:
        error = "cancelled"
        raise
    except Exception as exc:
        error = type(exc).__name__
    finally:
        output = journal.pack(dict(content=text, tool_calls=calls)) if calls else text
        store.finish(int(ref[1:].split(".")[0]), ref, model, messages, output, usage, elapsed(),
                     error, caller="editor", ttft_ms=first, finish_reason=finish, meta=info,
                     state_read=state, tools=TOOLS)
    if error:
        raise RuntimeError(error)
    return text.strip(), calls, model


def setup(store):
    store.db.execute("""CREATE TABLE IF NOT EXISTS editor_runs(
        report_id TEXT, book TEXT AS (report_id) VIRTUAL, operation TEXT, triggers TEXT, outcome TEXT, summary TEXT, trace_id TEXT,
        steps INTEGER DEFAULT 0, cost_rub REAL DEFAULT 0, elapsed_ms INTEGER DEFAULT 0,
        version INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(report_id, operation))""")


def restore(store, draft, operation, base):
    """Replay only tool outputs already accepted at the same report revision."""
    chain = []
    seen = set()
    while operation:
        if operation in seen:
            return False
        seen.add(operation)
        rows = store.db.execute("""SELECT m.state_read,t.name,t.input,m.span_id FROM model_calls m
            LEFT JOIN tool_calls t ON t.parent_id=m.span_id AND t.book=m.book AND t.outcome='ok'
            WHERE m.book=? AND m.parent_id=? AND m.caller='editor'
            ORDER BY m.rowid,t.rowid""", (store.book,operation)).fetchall()
        if not rows:
            return False
        state = json.loads(rows[0][0])
        if state.get("version") != base:
            return False
        operation = state.get("resumed_from")
        chain.append(rows)
    changed = False
    for rows in reversed(chain):
        last = None
        for _, name, args, span in rows:
            if last != span:
                draft.last_new = None
                last = span
            if name in ("write_section","delete_section","set_title","read_section"):
                draft.apply(name,json.loads(args),replay=True)
                changed = changed or name != "read_section"
    return changed


def _source_tail(store, draft, operation, triggers, base, repeat_base, messages, client, wishes):
    """Reuse only a failed outgoing request whose complete tool history is still valid."""
    last = store.db.execute("""
        SELECT m.error,m.model,m.temperature,m.max_tokens,m.state_read,m.request,m.tools FROM model_calls m
        JOIN editor_runs r ON r.operation=m.parent_id
        WHERE m.book=? AND m.caller='editor' AND r.report_id=? AND r.operation=?
          AND r.triggers=? AND r.outcome IN ('error','timeout')
        ORDER BY m.rowid DESC LIMIT 1
    """, (store.book,store.report_id,operation,journal.pack(triggers))).fetchone()
    if not last or last[1:4] != (client.model_name,client.temperature,(client.extra_body or {}).get("max_tokens")):
        return []
    if last[0] not in {"OpenAIConnectionError","APIConnectionError","ReadError","ConnectError",
                       "ReadTimeout","APITimeoutError","OpenAITimeoutError","StreamChunkTimeoutError"}:
        return []
    try:
        state, request, tools = map(json.loads,last[4:])
        if (state.get("report_id",store.book) != store.report_id or state["version"] != base
                or state.get("repeat_of",base) != base or state.get("repeat_base",base) != repeat_base
                or state.get("wishes","") != wishes
                or tools != TOOLS or request[:len(messages)] != messages):
            return []
        # Never use the interrupted response. Only paired reads from the request
        # can be carried over. Recheck each source locally, including replacements.
        tail = request[len(messages):]
        history = iter(tail)
        seen = set()
        for turn in history:
            calls = turn["tool_calls"]
            if (turn["role"] != "assistant" or not isinstance(turn["content"],str)
                    or set(turn) != {"role","content","tool_calls"} or not calls):
                return []
            for call in calls:
                token, fn = call["id"], call["function"]
                if (not isinstance(token,str) or not token.strip() or token in seen
                        or call["type"] != "function" or fn["name"] != "open_source"
                        or set(call) != {"id","type","function"} or set(fn) != {"name","arguments"}):
                    return []
                seen.add(token)
                args = json.loads(fn["arguments"])
                if set(args) != {"ref"} or not isinstance(args["ref"],str):
                    return []
                result = draft.apply("open_source",args)
                if next(history,None) != dict(role="tool", tool_call_id=token, content=journal.pack(result)):
                    return []
        return tail
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        return []


async def edit(store, client, triggers, operation, *, title="Исследовательский отчёт",
               steps=12, seconds=600, threshold=6000, preview=2000, resume=None, repeat_base=None, wishes="",
               before_request=None, network_retries=1, resume_sources=None):
    setup(store)
    versions = Versions(store)
    db, book = store.db, store.book
    key = store.report_id, operation
    old = db.execute("SELECT triggers,version,outcome FROM editor_runs WHERE report_id=? AND operation=?", key).fetchone()
    if old:
        if old[0] != journal.pack(triggers):
            raise ValueError("Другие реплики для той же операции")
        if old[2] not in ("ok", "unchanged"):
            raise RuntimeError(old[2])
        return versions.get(old[1]) if old[1] else None
    parent = db.execute("""SELECT trace_id,span_id FROM model_calls
        WHERE book=? AND reply_ref=? AND caller='chat' ORDER BY rowid DESC LIMIT 1""",
                        (book, triggers[-1])).fetchone()
    trace, origin = parent or (uuid4().hex, None)
    with db:
        db.execute("""INSERT INTO editor_runs(report_id,operation,triggers,outcome,trace_id)
                      VALUES(?,?,?,'running',?)""", (*key, journal.pack(triggers), trace))
    start = time.monotonic()
    elapsed = lambda: round((time.monotonic()-start)*1000)
    outcome, summary, version, count = "error", "", None, 0
    def cost():
        return db.execute("""SELECT coalesce(sum(cost_rub),0) FROM model_calls
                             WHERE book=? AND caller='editor' AND parent_id=?""", (book,operation)).fetchone()[0]
    try:
        previous = versions.get()
        base = previous.number if previous else 0
        original = previous if repeat_base is None else (versions.get(repeat_base) if repeat_base else None)
        report = original.report if original else Report(title, ())
        include_findings, count_limit = findings.options(store)
        if not include_findings:
            report = Report(report.title, tuple(s for s in report.sections if not findings.is_findings(s.title)))
        messages, visible, sources = inputs(store, report, triggers, threshold, preview)
        limit = prompt("findings").format(count=count_limit if include_findings else 0)
        preferences = "\n".join(filter(None, (wishes.strip(), limit)))
        messages[1]["content"] = ("# Пожелания пользователя к отчёту\n" + escape_source(preferences)
                                  + "\n\n" + messages[1]["content"])
        draft = Draft(versions, report, visible)
        resumed_from = None
        if resume:
            old_inputs = db.execute("SELECT triggers FROM editor_runs WHERE report_id=? AND operation=?",
                                    (store.report_id,resume)).fetchone()
            if old_inputs and old_inputs[0] == journal.pack(triggers) and restore(store,draft,resume,base):
                resumed_from = resume
                snapshot = Report(draft.title,tuple(draft.sections))
                messages.append(dict(role="user",content=prompt("resume")+"\n"+snapshot.render()))
        restored = []
        if resume_sources and repeat_base is not None and not resume:
            restored = _source_tail(store, draft, resume_sources, triggers, base, repeat_base,
                                    messages, client, wishes)
            if restored:
                messages.extend(restored)
                network_retries = 0
        corrected = False
        retries = 0
        for count in range(1, steps+1):
            info = journal.metadata(trace, messages, temperature=client.temperature,
                                    max_tokens=(client.extra_body or {}).get("max_tokens"),
                                    started_ms=round(time.time()*1000), parent_id=operation)
            state = dict(report_id=store.report_id, version=base, sections=sorted(visible), sources=sources,
                         history_messages=len(triggers), chat_span=origin,
                         initial_title=report.title, include_findings=include_findings)
            if wishes:
                state["wishes"] = wishes
            if repeat_base is not None:
                state.update(operation="repeat", repeat_of=base, repeat_base=repeat_base)
            if restored:
                state["sources_from"] = resume_sources
            if resumed_from:
                state["resumed_from"] = resumed_from
            if before_request is not None:
                before_request(messages, {"tools": TOOLS})
            remaining = seconds - (time.monotonic() - start)
            try:
                text, calls, model = await asyncio.wait_for(
                    step(store, client, messages, info, state, triggers[0]), timeout=remaining)
                retries = 0
            except RuntimeError as exc:
                if (str(exc) not in {"APITimeoutError","APIConnectionError","ReadTimeout",
                                     "OpenAIConnectionError","TimeoutError","ConnectError"}
                        or retries >= network_retries or count == steps or time.monotonic()-start+2 >= seconds):
                    raise
                retries += 1
                await asyncio.sleep(2)
                continue
            if time.monotonic()-start >= seconds:
                raise TimeoutError
            if calls:
                messages.append(dict(role="assistant", content=text, tool_calls=[
                    dict(type="function", id=c["id"], function=dict(name=c["name"], arguments=journal.pack(c["args"])))
                    for c in calls]))
                draft.last_new = None
                text = ""
                for call in calls:
                    result = draft.call(store, triggers[0], call, info, model)
                    messages.append(result)
                    if call is calls[-1] and call["name"] == "finish":
                        text = json.loads(result["content"]).get("summary","")
                if not text:
                    if count < steps or draft.pending or draft.snapshot() == report:
                        continue
                    text = auto_summary(report,draft.snapshot())
            snapshot = draft.snapshot()
            summary = " ".join(text.split())
            unchanged = summary.casefold().startswith("без изменений")
            if draft.pending or unchanged != (snapshot == report):
                if not corrected and count < steps:
                    corrected = True
                    if not calls:
                        messages.append(dict(role="assistant",content=text))
                    messages.append(dict(role="user",content=prompt("retry")+"\n"+journal.pack(list(draft.pending))))
                    continue
                outcome = "rejected"
                raise ValueError("Остались отклонённые правки или итог не совпадает с изменениями")
            if repeat_base is not None:
                if not snapshot.sections:
                    raise ValueError("Повтор не создал отчёт")
                # A section removed in the attempt being repeated needs a fresh ID.
                valid = {s.id for s in previous.report.sections} if previous else set()
                snapshot = Report(snapshot.title, tuple(s if s.id in valid else replace(s,id="new")
                                                        for s in snapshot.sections))
                summary = "Повтор обновления. " + summary
            elif unchanged:
                outcome = "unchanged"
                return None
            version = versions.save(snapshot, operation, summary, triggers, cost(), elapsed(), base=base)
            outcome = "ok"
            changed = sorted(versions.diff(base, version.number)) if base else [
                s.id for s in version.report.sections]
            with db:
                db.execute("UPDATE model_calls SET state_written=? WHERE book=? AND span_id=?",
                           (journal.pack(dict(version=version.number, sections=changed)), book, info["span_id"]))
            return version
        outcome = "budget"
        raise RuntimeError("budget")
    except (asyncio.TimeoutError, TimeoutError):
        outcome = "timeout"
        summary = f"Запрос редактора №{count}. Время обновления истекло."
        raise
    except RuntimeError as exc:
        outcome = journal.outcome(str(exc))
        summary = (f"Запрос редактора №{count}. Редактор не успел завершить правки." if str(exc)=="budget"
                   else f"Запрос редактора №{count}. Ошибка обращения к модели ({type(exc).__name__}).")
        raise
    except ValueError as exc:
        summary = f"Запрос редактора №{count}. {exc}"
        raise
    except (Exception, asyncio.CancelledError) as exc:
        summary = f"Запрос редактора №{count}. Обновление прервано ({type(exc).__name__})."
        raise
    finally:
        with db:
            db.execute("""UPDATE editor_runs SET outcome=?,summary=?,steps=?,cost_rub=?,elapsed_ms=?,version=?
                          WHERE report_id=? AND operation=?""",
                       (outcome, summary, count, cost(), elapsed(), version.number if version else None, *key))
