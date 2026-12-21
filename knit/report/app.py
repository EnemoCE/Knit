# SPDX-License-Identifier: AGPL-3.0-only
"""Run from the repository root with chainlit run knit/report/app.py."""
import asyncio
import os
import secrets
import sys
from contextlib import closing
from pathlib import Path
from weakref import WeakValueDictionary

import chainlit as cl
from chainlit.config import config

# Chainlit adds the script directory to sys.path, not the repository root.
if __package__ != "knit.report":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from knit.report.chat import answer, local_question, model_client, notebook_answer
from knit.report import spend, accounts, chat_progress
from knit.report import report_queue, model_options, bibliography, settings, reports
from knit.report.llm import RemoteDisabled, load_env
from knit.report.cite import chat_text
from knit.report.store import Store
from knit.report.sources import Sources
from knit.report.sidebar import (History, USER, WORK_LABEL, failed_thread,
                                 label, opening_error, session_for, setup_sidebar, tool_content)
from knit.report.titles import generate_title

if config.run.host not in ("127.0.0.1", "localhost", "::1"):
    raise RuntimeError("Вход без пароля разрешён только на localhost")
load_env()
accounts.origin.public()
if not accounts.enabled():
    os.environ.setdefault("CHAINLIT_AUTH_SECRET", secrets.token_urlsafe(48))
setup_sidebar()
from chainlit.server import app as server
from knit.report import web
web.install(server)
if accounts.enabled():
    from knit.report.accounts.views import install
    install(server)
os.environ.setdefault("KNIT_STAGE", "chat")
config.features.edit_message = False
config.ui.name = "Knit"
if config.features.spontaneous_file_upload:
    config.features.spontaneous_file_upload.accept = {
        "text/plain": [".txt", ".md"], "text/markdown": [".md"],
        "application/octet-stream": [".txt", ".md"],
    }
locks = WeakValueDictionary()


if not accounts.enabled():
    @cl.header_auth_callback
    async def login(headers):
        return cl.User(identifier=USER)


@cl.data_layer
def data_layer():
    return History()


def attachments(elements):
    files = []
    for item in elements:
        name = Path(item.name).name
        if not item.path or Path(name).suffix.lower() not in (".md", ".txt"):
            raise ValueError
        text = Path(item.path).read_bytes().decode("utf-8-sig")
        if not text.strip():
            raise ValueError
        files.append((name, text))
    return files


async def offer_regeneration(address, message_id, steps):
    action = cl.Action(name="regenerate", label="Сгенерировать заново",
                       icon="refresh-cw", payload={"ref": address, "steps": steps})
    await action.send(for_id=message_id)
    cl.user_session.set("regenerate", action)


_backfills = {}


def refresh_citations():
    if os.getenv("KNIT_ALLOW_REMOTE") != "1":
        return
    book = accounts.owner().book if accounts.enabled() else None
    task = _backfills.get(book)
    if task is None or task.cancelled():
        _backfills[book] = asyncio.create_task(bibliography.refresh())


@cl.on_chat_start
async def start():
    refresh_citations()
    with closing(Store()) as store:
        await model_options.show_settings(store)
        await model_options.refresh_catalog()
        await model_options.show_settings(store)


async def resumed_actions(thread):
    if thread["metadata"].get("pending_ref"):
        from knit.report.sidebar import refresh_pending
        thread = await refresh_pending(thread)
        if not thread:
            return
    if cl.context.session.thread_id != thread["id"]:
        return
    with closing(Store()) as store:
        last = store.history(thread["metadata"]["number"])[-2:]
        steps = thread["steps"]
        if (len(last) == 2 and last[0][1] == "user" and last[-1][1] == "assistant"
                and local_question(last[0][2]) is None
                and steps and steps[-1]["type"] == "assistant_message"):
            i = max((i for i, step in enumerate(steps) if step["type"] == "user_message"), default=None)
            if i is None:
                return
            await offer_regeneration(last[-1][0], steps[-1]["id"],
                                     [step["id"] for step in steps[i+1:] if step["type"] == "tool"])


async def resume_after_load(thread):
    # Chainlit publishes the saved messages only after the resume callback returns.
    await asyncio.sleep(0)
    if cl.context.session.thread_id != thread["id"]:
        return
    try:
        refresh_citations()
        await asyncio.gather(resumed_actions(thread), resume_settings(thread))
    except Exception as exc:
        opening_error("resume extras", exc)
        if cl.context.session.thread_id == thread["id"]:
            await cl.Message(content="Не удалось загрузить все функции чата. Обновите страницу.").send()


async def resume_settings(thread):
    await model_options.refresh_catalog()
    if cl.context.session.thread_id == thread["id"]:
        with closing(Store()) as store:
            store.report_id = reports.for_session(store, thread["metadata"]["number"]) or store.book
            await model_options.show_settings(store)


@cl.on_chat_resume
async def resume(thread):
    metadata = thread.get("metadata") or {}
    if isinstance(metadata, dict) and metadata.get("open_error"):
        return
    if not isinstance(metadata, dict) or not metadata.get("number"):
        reason = opening_error("resume", ValueError("Missing chat number"))
        thread.update(failed_thread(thread["id"], thread["userIdentifier"], reason))
        return
    task = asyncio.create_task(resume_after_load(thread))
    title_tasks.add(task)
    task.add_done_callback(title_tasks.discard)


@cl.action_callback("regenerate")
async def regenerate(action):
    with closing(Store()) as store:
        number = session_for(store, cl.context.session.thread_id)
        async with locks.setdefault((store.book, number), asyncio.Lock()):
            last = store.history(number)[-2:]
            if (len(last) != 2 or last[-1][0] != action.payload["ref"]
                    or last[-1][1] != "assistant" or local_question(last[0][2]) is not None):
                await cl.Message(content="Обновите чат. Заменить можно только последний ответ.").send()
                return
            try:
                client = model_client(model_options.choice(store).assistant)
            except (KeyError, RuntimeError, ValueError):
                await cl.Message(content="Проверьте доступ к модели в .env.").send()
                return
            await respond(store, number, last[0][0], client, action)


async def respond(store, session, ref, client, previous=None):
    store.report_id = reports.for_session(store, session) or ''
    steps = []
    group = None
    publishing = asyncio.Lock()

    async def show_tool(name, args, result):
        nonlocal group
        progress.tool(name, result)
        title, text = await asyncio.to_thread(tool_content, name, args, result, client.model_name)
        async with publishing:
            if group is None:
                group = cl.Step(name=WORK_LABEL, type="tool", default_open=False, icon="list")
                group.parent_id = None
                await group.send()
                steps.append(group.id)
            async with cl.Step(name=title, type="tool", parent_id=group.id, default_open=False) as step:
                step.output = text
                steps.append(step.id)

    # Chainlit normally attaches these to a transient callback step. Restored
    # threads lack that parent and would silently drop the stream and final answer.
    reply = cl.Message(content="")
    indicator = cl.Message(content="")
    indicator.parent_id = reply.parent_id = None

    async def stream(chunk):
        progress.writing = True
        await reply.stream_token(chunk)

    try:
        async with chat_progress.track(store.book, session, indicator) as progress:
            address, error = await answer(
                store, session, ref, client, stream,
                papers=Sources(enabled=settings.sources_read(model_options.storage(store)),
                               model=client.model_name),
                show=show_tool, replace_ref=previous.payload["ref"] if previous else None)
    except spend.BudgetReached as exc:
        await cl.Message(content=spend.message(exc)).send()
        return
    if error:
        reply.content = ("Ответ оборвался по лимиту токенов. Уточните вопрос или проверьте KNIT_MAX_TOKENS."
                         if error == "length" else
                         f"Не удалось получить полный ответ (`{error}`). Повторите запрос или верните модель по умолчанию в настройках.")
        await reply.send()
        return
    if previous:
        for step_id in reversed(previous.payload.get("steps", [])):
            await cl.Step(id=step_id, name="tool", type="tool").remove()
        await previous.remove()
        await cl.Message(content="", id=previous.forId).remove()
    reply.content = chat_text(reply.content, store) + label(address)
    await reply.send()
    await offer_regeneration(address, reply.id, steps)
    store.report_id = reports.for_session(store, session) or ''
    report_queue.schedule(store)
    thread_id = cl.context.session.thread_id
    if not previous:
        # Never block the next message while waiting for the title provider.
        task = asyncio.create_task(update_title(session, thread_id))
        title_tasks.add(task)
        task.add_done_callback(title_tasks.discard)


title_tasks = set()


async def update_title(session, thread_id):
    with closing(Store()) as store:
        try:
            changed = await generate_title(store, session, thread_id)
        except spend.BudgetReached:
            return
        if changed:
            # The native sidebar refetches its first page on first_interaction.
            await cl.context.emitter.emit("first_interaction",
                                          {"thread_id": thread_id, "interaction": "title-ready"})


@cl.on_message
async def on_message(message):
    try:
        files = attachments(message.elements)
    except (ValueError, OSError):
        await cl.Message(content="Прикрепите непустой файл .txt или .md в UTF-8.").send()
        return
    question = local_question(message.content)
    try:
        if question is None:
            spend.check()
        with closing(Store()) as options_store:
            client = model_client(model_options.choice(options_store).assistant) if question is None else None
    except spend.BudgetReached as exc:
        await cl.Message(content=spend.message(exc)).send()
        return
    except RemoteDisabled as exc:
        await cl.Message(content=str(exc)).send()
        return
    except (KeyError, RuntimeError, ValueError):
        await cl.Message(content="Проверьте KNIT_BASE, KNIT_API_KEY и KNIT_MODEL в .env.").send()
        return
    with closing(Store()) as store:
        thread_id = cl.context.session.thread_id
        session = session_for(store, thread_id)
        fresh = session is None
        if fresh:
            session = store.new_session(thread_id)
        if chat_progress.duplicate(store, session, message.content, files):
            await message.remove()
            return
        previous = cl.user_session.get("regenerate")
        if previous:
            await previous.remove()
            cl.user_session.set("regenerate", None)
        # Two tabs may resume the same session. Keep each exchange adjacent.
        async with locks.setdefault((store.book, session), asyncio.Lock()):
            ref = store.ask(session, message.content, files)
            if fresh:
                await cl.context.emitter.emit("first_interaction",
                                              {"thread_id": thread_id, "interaction": "saved"})
            message.content += label(ref, store.materials(ref))
            await message.update()
            if question is not None:
                text = notebook_answer(store, question)
                address = store.local_reply(session, text)
                await cl.Message(content=text + label(address)).send()
                return
            await respond(store, session, ref, client)


@cl.on_settings_update
async def options(values):
    with closing(Store()) as store:
        store.report_id = reports.for_thread(store, cl.context.session.thread_id) or store.book
        try:
            k = float(values["batch"])
            if k not in (1, 2, 3, 5):
                raise ValueError
            unknown = model_options.update(store, values)
            if unknown:
                await cl.Message(content="Модели нет в списке провайдера. Выбор сохранён.").send()
            report_queue.configure(store, batch=int(k), offer=bool(values["offer"]))
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            await cl.Message(content=str(exc) if isinstance(exc, ValueError) and str(exc).startswith(("В иден", "Введ", "Укажите", "Нужен", "Пожелания")) else
                             "Выберите частоту обновления отчёта из списка.").send()
        await model_options.show_settings(store)
