# SPDX-License-Identifier: AGPL-3.0-only
"""Chainlit's built-in thread history backed only by the Knit journal."""
import asyncio
import hashlib
import json
import logging
import os
import time
import traceback
import uuid
from contextlib import closing
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

from chainlit.context import context_var
from chainlit.config import config, public_dir, config_translation_dir

from chainlit.data.base import BaseDataLayer
from chainlit.types import PageInfo, PaginatedResponse
from chainlit.user import PersistedUser
from fastapi import HTTPException

from . import brand, accounts
from .cite import chat_text
from .store import Store
from .token_count import token_label

WORK_LABEL = "Исследование"
USER = "local"
OPEN_TIMEOUT = 20
# Socket.IO checks the owner before establishing the Chainlit session and
# immediately requests the same history on connection_successful. Hand the
# result to that callback once, scoped to this connection, never across users.
_handoff = ContextVar("knit_history_handoff", default=None)
log = logging.getLogger(__name__)


def opening_error(operation, exc):
    """Report the failure site without logging user text or provider payloads."""
    frames = traceback.extract_tb(exc.__traceback__)
    where = " > ".join(f"{Path(f.filename).name}:{f.lineno}" for f in frames[-5:])
    log.error("Knit chat %s failed (%s) %s", operation, type(exc).__name__, where)
    reason = ("время ожидания истекло" if isinstance(exc, asyncio.TimeoutError)
              else "ошибка загрузки истории")
    return f"Не удалось открыть чат: {reason}. Обновите страницу."


def failed_thread(thread_id, author, text):
    # Socket.IO's connection_successful does not render exceptions from get_thread.
    # Return only a synthetic error step. Never write it into the notebook.
    now = datetime.now(timezone.utc).isoformat()
    result = thread((thread_id, None, "Ошибка загрузки", now.split("+")[0]), author)
    result["metadata"] = {"open_error": True}
    result["steps"].append(dict(id=str(uuid.uuid4()), threadId=thread_id, type="assistant_message",
                                name="Knit", output=text, createdAt=now, isError=True, metadata={}))
    return result


def identifier_for_request():
    return accounts.owner().subject if accounts.enabled() else USER


def setup_sidebar():
    public = Path(public_dir)
    brand.install(public)
    config.ui.description = "Knit — исследовательская тетрадь с поиском по литературе"
    config.ui.custom_meta_image_url = "/public/logo_light.svg"
    config.ui.custom_meta_url = "https://github.com/EnemoCE/Knit"
    script = "\n".join(
        Path(__file__).with_name(filename).read_text(encoding="utf-8")
        for filename in ("collapse.js","findings.js","nav.js","header.js"))
    if accounts.enabled():
        script += "\n" + (Path(__file__).parent / "accounts" / "nav.js").read_text(encoding="utf-8")
    (public / "knit-header.js").write_text(script, encoding="utf-8")
    config.ui.default_sidebar_state = "open"
    config.ui.custom_js = "/public/knit-header.js?v=" + hashlib.sha256(script.encode()).hexdigest()[:12]
    # Chainlit 2.12 ships no Russian translation. Its default confirmation
    # incorrectly says that creating a new chat will erase the existing one.
    lang = config.load_translation("en-US")
    lang["navigation"]["newChat"] = dict(button="Новый чат", dialog=dict(
        title="Начать новый чат?", description="Текущий чат останется в списке слева.",
        tooltip="Новый чат"))
    lang["common"]["actions"].update(cancel="Отмена", confirm="Подтвердить", reset="Вернуть как было")
    history = lang["threadHistory"]
    history["sidebar"].update(title="Чаты", empty="Чаты не найдены",
                              filters=dict(search="Поиск", placeholder="Поиск по чатам…"),
                              timeframes=dict(today="Сегодня", yesterday="Вчера",
                                              previous7days="За неделю", previous30days="За месяц"))
    history["sidebar"]["actions"].update(open="Открыть панель", close="Свернуть панель")
    lang["chat"]["settings"].update(title="Настройки Knit", customize="Отчёт и модели")
    history["thread"]["menu"]["rename"] = "Переименовать"
    history["thread"]["actions"]["rename"] = dict(
        title="Переименовать чат", description="Введите новое название.",
        form=dict(name=dict(label="Название", placeholder="Название чата")),
        success="Название изменено", inProgress="Сохраняем")
    lang["chat"]["messages"]["status"].update(using=" ", used=" ")
    lang["chat"]["input"]["placeholder"] = "Напишите сообщение…"
    lang["chat"]["watermark"] = "Модель может ошибаться. Проверяйте важные сведения."
    config.ui.language = "ru-Knit"
    (Path(config_translation_dir) / "ru-Knit.json").write_text(
        json.dumps(lang, ensure_ascii=False), encoding="utf-8")


def label(ref, files=()):
    labels = [name for _, name, _ in files]
    return "\n\n" + " · ".join(labels) if labels else ""


def session_for(store, thread_id):
    row = store.db.execute("SELECT session FROM chat_threads WHERE book=? AND id=?",
                           (store.book, thread_id)).fetchone()
    return row[0] if row else None


def thread(row, author=None):
    uid, number, name, created = row
    author = author or identifier_for_request()
    return dict(id=uid, createdAt=created.replace(" ", "T") + "Z", name=name,
                userId=author, userIdentifier=author, steps=[], elements=[], tags=[],
                metadata={"number": number})


def tool_content(name, args, result, model=None):
    if name == "note":
        if result.get("error"):
            return "Заметка не сохранена", result["message"]
        from .claims import KINDS
        return "Сохранено в памяти", KINDS[result["kind"]]
    if name in ("search_papers","search"):
        title = "Поиск: " + args.get("query", "")
        if name == "search":
            source = args.get("source","any")
            found = str(len(result)) if isinstance(result,list) else "сбой"
            title = f"Поиск · {source} · {found} · " + args.get("query","")
        lines = []
        for p in result if isinstance(result, list) else []:
            count = token_label(p.get("abstract") or "", model, p.get("abstract_chars"))
            label = f"- [{p['title']}]({p['url']})"
            if p.get("year"):
                label += f" · {p['year']}"
            lines.append(label + (f" · аннотация {count}" if count else ""))
        text = "\n".join(lines)
    elif not result.get("ref"):
        title = "Не удалось открыть статью " + args.get("id", "")
        text = ""
    else:
        title = "Открыта статья: " + result.get("title", args.get("id", ""))
        if name in ("open","open_page"):
            title = "Открыто · " + (result.get("source") or "материал") + " · " + result.get("title","")
        text = "Полный текст" if result.get("full") else "Аннотация"
        count = token_label(result.get("text") or "", model, result.get("text_chars"))
        if count:
            text += " · " + count
    return title, (result.get("message") if isinstance(result, dict) else None) or text or "Нет результатов"


def _current(book, number):
    from .chat_progress import current
    return current(book, number)


def _tools(store, thread_id, ref, *, pending=False):
    # Pick exactly one chat call. Joining all calls on a trace would multiply
    # every tool by the number of intermediate requests in the same answer.
    column = "user_ref" if pending else "reply_ref"
    call = store.db.execute(f"""
        SELECT trace_id,model FROM model_calls
        WHERE book=? AND {column}=? AND caller='chat' ORDER BY rowid DESC LIMIT 1
    """, (store.book, ref)).fetchone()
    if not call:
        return
    trace, model = call
    tools = store.db.execute("""
        SELECT span_id,name,input,output,created FROM tool_calls
        WHERE book=? AND trace_id=? AND name IN ('search_papers','open_paper','search','open','open_page','note')
        ORDER BY started_ms,rowid
    """, (store.book, trace))
    group = None
    for span, name, args, output, created in tools:
        when = created.replace(" ", "T") + "Z"
        if group is None:
            group = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{thread_id}/{trace}/work"))
            yield dict(id=group, threadId=thread_id, type="tool", name=WORK_LABEL,
                       output="", defaultOpen=False, createdAt=when, metadata={"icon":"list"})
        title, body = tool_content(name, json.loads(args), json.loads(output), model)
        yield dict(id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{thread_id}/{span}")),
                   threadId=thread_id, parentId=group, type="tool", name=title,
                   output=body, defaultOpen=False, createdAt=when, metadata={})


async def refresh_pending(thread):
    """Follow a resumed question without starting a second model call or overwriting a new turn."""
    from chainlit.context import context

    pending = thread["metadata"].get("pending_ref")
    if not pending:
        return
    number, thread_id = thread["metadata"]["number"], thread["id"]
    session = context.session
    socket_id = session.socket_id
    task = session.current_task
    status = thread["steps"][-1]
    # Chainlit emits the initial resume_thread *after* on_chat_resume returns.
    await asyncio.sleep(0.5)
    while (session.thread_id == thread_id and session.socket_id == socket_id
           and session.current_task is task):
        try:
            if identifier_for_request() != thread["userIdentifier"]:
                return
            with closing(Store()) as store:
                if session_for(store, thread_id) != number:
                    return
                rows = store.db.execute("""
                    SELECT ref,role FROM chat_messages WHERE book=? AND session=?
                    ORDER BY num DESC LIMIT 2""", (store.book, number)).fetchall()
                if not rows:
                    return
                if rows[0] == (pending, "user"):
                    active = _current(store.book, number)
                elif rows[0][1] == "assistant" and rows[1:] == [(pending, "user")]:
                    active = None
                else:
                    return
            if not active:
                updated = await History().get_thread(thread_id)
                if (session.thread_id != thread_id or session.socket_id != socket_id
                        or session.current_task is not task or not updated
                        or updated["userIdentifier"] != thread["userIdentifier"]):
                    return
                last_user = next((step["id"] for step in reversed(updated["steps"])
                                  if step["type"] == "user_message"), None)
                if last_user != str(uuid.uuid5(uuid.NAMESPACE_URL, f"{thread_id}/{pending}")):
                    return
                if updated["steps"] != thread["steps"]:
                    await context.emitter.resume_thread(updated)
                    if not updated["metadata"].get("pending_ref"):
                        return updated
                return
            if status["output"] != active:
                status = dict(status, output=active)
                await context.emitter.update_step(status)
        except PermissionError:
            return  # Revoked during generation.
        await asyncio.sleep(2)


class History(BaseDataLayer):
    async def get_user(self, identifier):
        if identifier == identifier_for_request():
            return PersistedUser(id=identifier, identifier=identifier, createdAt="1970-01-01T00:00:00Z")

    async def create_user(self, user):
        return await self.get_user(user.identifier)

    async def get_thread_author(self, thread_id):
        try:
            return await asyncio.wait_for(asyncio.to_thread(self._author, thread_id), OPEN_TIMEOUT)
        except Exception as exc:
            opening_error("author", exc)
            return None

    @staticmethod
    def _author(thread_id):
        with closing(Store()) as store:
            return identifier_for_request() if session_for(store, thread_id) else None

    async def list_threads(self, pagination, filters):
        with closing(Store()) as store:
            rows = store.threads()
        if filters.search:
            rows = [r for r in rows if filters.search.casefold() in r[2].casefold()]
        if pagination.cursor:
            start = next((i + 1 for i, r in enumerate(rows) if r[0] == pagination.cursor), 0)
            rows = rows[start:]
        page = rows[:pagination.first]
        author = identifier_for_request()
        return PaginatedResponse(PageInfo(len(rows) > len(page), page[0][0] if page else None,
                                          page[-1][0] if page else None),
                                 [thread(row, author) for row in page])

    async def get_thread(self, thread_id):
        started = time.monotonic()
        context = context_var.get(None)
        handoff = _handoff.get()
        try:
            if (context and handoff and context.session.thread_id == thread_id
                    and not context.session.has_first_interaction):
                cached = handoff.pop(thread_id, None)
                if cached and started - cached[0] < 5 and cached[1]["userIdentifier"] == identifier_for_request():
                    return cached[1]
            # to_thread propagates Gate's account context. Open and close all
            # SQLite handles in that worker, including on client timeout.
            result = await asyncio.wait_for(asyncio.to_thread(self._read_thread, thread_id), OPEN_TIMEOUT)
            if result and result["userIdentifier"] != identifier_for_request():
                return None
            log.info("Knit chat history %s in %.2fs", "loaded" if result else "unavailable",
                     time.monotonic() - started)
        except PermissionError as exc:
            opening_error("authentication", exc)
            return None
        except Exception as exc:
            text = opening_error("history", exc)
            try:
                result = failed_thread(thread_id, identifier_for_request(), text)
            except PermissionError:
                return None
        if not context and result:
            _handoff.set({thread_id: (time.monotonic(), result)})
        return result

    @staticmethod
    def _read_thread(thread_id):
        with closing(Store()) as store:
            row = next((r for r in store.threads() if r[0] == thread_id), None)
            if not row:
                return None
            result = thread(row)
            dates = dict(store.db.execute(
                "SELECT ref,created FROM chat_messages WHERE book=? AND session=?", (store.book, row[1])))
            # A label needs only attachment names, not the contents of every file.
            names = {}
            for ref, name in store.db.execute("""
                SELECT d.message, d.name FROM chat_documents d
                JOIN chat_messages m ON m.book=d.book AND m.ref=d.message
                LEFT JOIN chat_papers p ON p.book=d.book AND p.num=d.num
                WHERE d.book=? AND m.session=? AND p.num IS NULL ORDER BY d.num""",
                (store.book, row[1])):
                names.setdefault(ref, []).append(name)
            messages = store.history(row[1])
            for ref, role, text in messages:
                if role == "assistant":
                    text = chat_text(text, store)
                    result["steps"].extend(_tools(store, thread_id, ref))
                result["steps"].append(dict(
                    id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{thread_id}/{ref}")),
                    threadId=thread_id, type=f"{role}_message",
                    name="Вы" if role == "user" else "Knit", createdAt=dates[ref].replace(" ", "T")+"Z",
                    output=text + ("\n\n" + " · ".join(names[ref]) if ref in names else ""), metadata={}))
            if messages and messages[-1][1] == "user":
                ref = messages[-1][0]
                result["metadata"]["pending_ref"] = ref
                result["steps"].extend(_tools(store, thread_id, ref, pending=True))
                status = _current(store.book, row[1])
                result["steps"].append(dict(
                    id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{thread_id}/{ref}/status")),
                    threadId=thread_id, type="assistant_message", name="Knit",
                    createdAt=dates[ref].replace(" ", "T")+"Z", metadata={},
                    output=status or "Ответ не сохранён. Можно повторить вопрос."))
            return result

    async def update_thread(self, thread_id, name=None, user_id=None, metadata=None, tags=None):
        # First interaction may be rejected by the app. Only store.ask creates visible history.
        if user_id is None and name is not None:
            if not name.strip():
                raise HTTPException(400, "Нужно название чата")
            with closing(Store()) as store:
                store.rename(thread_id, name)

    async def upsert_feedback(self, feedback):
        key = feedback.id or str(uuid.uuid4())
        with closing(Store()) as store, store.db:
            store.db.execute("INSERT OR REPLACE INTO chat_feedback VALUES(?,?,?,?,?)",
                             (key, store.book, feedback.forId, feedback.value, feedback.comment))
        return key

    async def delete_feedback(self, feedback_id):
        with closing(Store()) as store, store.db:
            store.db.execute("DELETE FROM chat_feedback WHERE id=? AND book=?", (feedback_id, store.book))
        return True

    async def delete_thread(self, thread_id):
        raise HTTPException(405, "Сообщения сохраняются для ссылок отчёта")

    async def get_favorite_steps(self, user_id):
        return []

    # Store writes messages and materials itself. Chainlit's UI steps
    # and transient attachment previews must never create a second journal.
    async def _ignore(self, *args, **kwargs):
        pass

    create_step = update_step = delete_step = _ignore
    create_element = get_element = delete_element = _ignore
    close = build_debug_url = _ignore
