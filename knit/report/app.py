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
from knit.report import spend
from knit.report.llm import RemoteDisabled, load_env
from knit.report.store import Store
from knit.report.papers import EuropePMC
from knit.report.sidebar import History, USER, label, session_for, setup_sidebar
from knit.report.titles import generate_title

if config.run.host not in ("127.0.0.1", "localhost", "::1"):
    raise RuntimeError("Вход без пароля разрешён только на localhost")
os.environ.setdefault("CHAINLIT_AUTH_SECRET", secrets.token_urlsafe(48))
setup_sidebar()
load_env()
os.environ.setdefault("KNIT_STAGE", "chat")
config.features.edit_message = False
config.ui.name = "Knit"
if config.features.spontaneous_file_upload:
    config.features.spontaneous_file_upload.accept = {
        "text/plain": [".txt", ".md"], "text/markdown": [".md"],
        "application/octet-stream": [".txt", ".md"],
    }
locks = WeakValueDictionary()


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


async def offer_regeneration(address, message_id):
    action = cl.Action(name="regenerate", label="Сгенерировать заново",
                       icon="refresh-cw", payload={"ref": address})
    await action.send(for_id=message_id)
    cl.user_session.set("regenerate", action)


@cl.on_chat_start
async def start():
    with closing(Store()) as store:
        await spend.show_settings(store)


@cl.on_chat_resume
async def resume(thread):
    number = thread["metadata"]["number"]
    with closing(Store()) as store:
        await spend.show_settings(store, number)
        last = store.history(number)[-2:]
        if len(last) == 2 and last[-1][1] == "assistant" and local_question(last[0][2]) is None:
            await offer_regeneration(last[-1][0], thread["steps"][-1]["id"])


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
                client = model_client()
            except (KeyError, RuntimeError, ValueError):
                await cl.Message(content="Проверьте доступ к модели в .env.").send()
                return
            await respond(store, number, last[0][0], client, action)


async def respond(store, session, ref, client, previous=None):
    reply = cl.Message(content="")
    try:
        address, error = await answer(store, session, ref, client, reply.stream_token,
                                      papers=EuropePMC(), show=show_tool,
                                      replace_ref=previous.payload["ref"] if previous else None)
    except spend.BudgetReached as exc:
        await cl.Message(content=str(exc)).send()
        return
    finally:
        await spend.show_settings(store, session)
    if error:
        reply.content = ("Ответ оборвался по лимиту токенов. Уточните вопрос или проверьте KNIT_MAX_TOKENS."
                         if error == "length" else
                         f"Не удалось получить полный ответ (`{error}`). Повторите запрос.")
        await reply.send()
        return
    if previous:
        await previous.remove()
        await cl.Message(content="", id=previous.forId).remove()
    reply.content += label(address)
    await reply.send()
    await offer_regeneration(address, reply.id)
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
            await spend.show_settings(store, session)
            # The native sidebar refetches its first page on first_interaction.
            await cl.context.emitter.emit("first_interaction",
                                          {"thread_id": thread_id, "interaction": "title-ready"})


async def show_tool(name, args, result):
    if name == "search_papers":
        title = "Поиск: " + args.get("query", "")
        text = ("\n".join(f"- [{p['title']}]({p['url']}) · {p['year']} · аннотация {p['abstract_chars']} зн." for p in result)
                if isinstance(result, list) else "")
    elif not result.get("ref"):
        title = "Не удалось открыть статью " + args.get("id", "")
        text = ""
    else:
        title = "Открыта статья: " + result.get("title", args.get("id", ""))
        text = f"{result.get('ref', '')} · " + ("Полный текст" if result.get("full") else "Аннотация")
        text += f" · {result['text_chars']} зн."
    async with cl.Step(name=title, type="tool") as step:
        step.output = (result.get("message") if isinstance(result, dict) else None) or text or "Нет результатов"


@cl.on_message
async def on_message(message):
    try:
        files = attachments(message.elements)
    except (ValueError, OSError):
        await cl.Message(content="Прикрепите непустой файл .txt или .md в UTF-8.").send()
        return
    question = local_question(message.content)
    try:
        client = model_client() if question is None else None
        if client:
            spend.check()
    except spend.BudgetReached as exc:
        await cl.Message(content=str(exc)).send()
        return
    except RemoteDisabled as exc:
        await cl.Message(content=str(exc)).send()
        return
    except (KeyError, RuntimeError, ValueError):
        await cl.Message(content="Проверьте KNIT_BASE, KNIT_API_KEY и KNIT_MODEL в .env.").send()
        return
    with closing(Store()) as store:
        thread_id = cl.context.session.thread_id
        session = session_for(store, thread_id) or store.new_session(thread_id)
        previous = cl.user_session.get("regenerate")
        if previous:
            await previous.remove()
            cl.user_session.set("regenerate", None)
        # Two tabs may resume the same session. Keep each exchange adjacent.
        async with locks.setdefault((store.book, session), asyncio.Lock()):
            ref = store.ask(session, message.content, files)
            message.content += label(ref, store.materials(ref))
            await message.update()
            if question is not None:
                text = notebook_answer(store, question)
                address = store.local_reply(session, text)
                await cl.Message(content=text + label(address)).send()
                return
            await respond(store, session, ref, client)
