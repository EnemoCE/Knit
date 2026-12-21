# SPDX-License-Identifier: AGPL-3.0-only
"""Run from the repository root with chainlit run knit/report/app.py."""
import asyncio
import os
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


def label(ref, files=()):
    return "\n\n" + " · ".join([f"`{ref}`"] + [f"`{addr}` {name}" for addr, name, _ in files])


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


@cl.on_chat_start
async def start():
    with closing(Store()) as store:
        actions = [cl.Action(name="resume", payload={"session": n}, label=f"Сессия {n}")
                   for n in store.sessions()]
        hint = "Напишите первое сообщение, чтобы начать новую сессию."
        if actions:
            hint += " Или продолжите одну из предыдущих."
        hint += "\n\nПоиск по материалам без модели — `/тетрадь вопрос`."
        menu = cl.Message(content=f"**{store.book}** · {hint}", actions=actions)
        cl.user_session.set("menu", menu)
        await menu.send()
        await spend.show_settings(store)


async def select(session):
    cl.user_session.set("number", session)
    menu = cl.user_session.get("menu")
    await menu.remove_actions()
    menu.actions = []
    menu.content = f"**Сессия {session}**"
    await menu.update()


@cl.action_callback("resume")
async def resume(action):
    with closing(Store()) as store:
        session = action.payload["session"]
        if cl.user_session.get("number") or session not in store.sessions():
            return
        await select(session)
        await spend.show_settings(store, session)
        for ref, role, text in store.history(session):
            await cl.Message(content=text + label(ref, store.materials(ref)),
                             type=f"{role}_message",
                             author="Вы" if role == "user" else "Knit").send()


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
        session = cl.user_session.get("number")
        if not session:
            session = store.new_session()
            await select(session)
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
            reply = cl.Message(content="")
            try:
                address, error = await answer(store, session, ref, client, reply.stream_token,
                                              papers=EuropePMC(), show=show_tool)
            except spend.BudgetReached as exc:
                await cl.Message(content=str(exc)).send()
                return
            finally:
                await spend.show_settings(store, session)
            if error == "length":
                reply.content = "Ответ оборвался по лимиту токенов. Уточните вопрос или проверьте KNIT_MAX_TOKENS."
            elif error:
                reply.content = f"Не удалось получить полный ответ (`{error}`). Повторите запрос."
            else:
                reply.content += label(address)
            await reply.send()
