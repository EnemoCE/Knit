# SPDX-License-Identifier: AGPL-3.0-only
"""Chainlit settings and persistence. Benchmarks keep their configured model."""
import asyncio
import json
import os
import time

from . import llm, settings, wishes

_catalog = []
_loaded = 0
_lock = asyncio.Lock()
FOLLOW = "Как у ассистента"


def storage(store):
    store.db.execute("CREATE TABLE IF NOT EXISTS model_preferences(book TEXT PRIMARY KEY, choices TEXT NOT NULL)")
    row = store.db.execute("SELECT choices FROM model_preferences WHERE book=?", (store.book,)).fetchone()
    return json.loads(row[0]) if row else {}


def choice(store):
    return settings.read(storage(store), os.getenv("KNIT_MODEL","mimo-v2.6-pro"))


def update(store, values):
    data = storage(store)
    if values.get("reset_model"):
        settings.reset(data)
    else:
        assistant = (values.get("custom_assistant") or "").strip() or values["model_assistant"]
        editor = (values.get("custom_editor") or "").strip() or values["model_editor"]
        for value in (assistant, editor):
            if any(c.isspace() for c in value) and value != FOLLOW:
                raise ValueError("В идентификаторе модели не должно быть пробелов.")
            if len(value) > 256 or value.startswith("sk-") or value == os.getenv("KNIT_API_KEY"):
                raise ValueError("Введите идентификатор модели, не ключ.")
        settings.save(data, assistant, None if editor == FOLLOW else editor)
    if "findings_enabled" in values:
        data["findings_enabled"] = bool(values["findings_enabled"])
    if "findings_count" in values:
        count = values["findings_count"]
        if type(count) not in (int, float) or not 1 <= count or not float(count).is_integer():
            raise ValueError("Укажите положительное целое число выводов.")
        data["findings_count"] = int(count)
    settings.widget_save(data, values)
    if "wishes" in values:
        wishes.save(store,data.pop("wishes",""),general=True)
    with store.db:
        store.db.execute("INSERT OR REPLACE INTO model_preferences(book,choices) VALUES(?,?)",
                         (store.book, json.dumps(data)))
    return [value for value in {data.get("assistant"),data.get("editor")}
            if value and _catalog and settings.unknown(value, _catalog)]


async def refresh_catalog():
    global _catalog, _loaded
    async with _lock:
        if _loaded > time.monotonic():
            return
        try:
            _catalog = await asyncio.to_thread(llm.models)
            _loaded = time.monotonic()+1800
        except (RuntimeError, ValueError, KeyError, OSError):
            _loaded = time.monotonic()+60


def tab(store):
    from chainlit.input_widget import Tab, TextInput, Select, Switch
    saved = choice(store)
    ids = list(dict.fromkeys([saved.assistant, saved.editor, os.getenv("KNIT_MODEL","mimo-v2.6-pro"), *_catalog]))
    return Tab(id="models",label="Модель",inputs=[
        Select(id="model_assistant", label="Модель ассистента", values=ids, initial_value=saved.assistant,
               description=f"Сейчас отвечает {saved.assistant}"),
        TextInput(id="custom_assistant", label="Или свой ID ассистента", initial=""),
        Select(id="model_editor", label="Модель редактора отчёта", values=[FOLLOW,*ids],
               initial_value=FOLLOW if saved.follow_assistant else saved.editor),
        TextInput(id="custom_editor",label="Или свой ID редактора",initial=""),
        Switch(id="reset_model", label="Вернуть по умолчанию", initial=False,
               description="Применится при сохранении настроек.")
    ])


async def show_settings(store):
    import chainlit as cl
    from chainlit.input_widget import NumberInput, Select, Switch, Tab, Tags, TextInput
    from .report_queue import preferences

    opts = preferences(store)
    data = storage(store)
    init = settings.widget_values(data)
    choices = {"после каждого ответа": "1", "после каждых 2 ответов": "2",
               "после каждых 3 ответов": "3", "после каждых 5 ответов": "5"}
    initial = str(opts["batch"])
    if initial not in choices.values():
        choices[f"после каждых {initial} ответов"] = initial
    report = Tab(id="report", label="Отчёт", inputs=[
        Switch(id="offer", label="Предлагать вести отчёт в новых чатах", initial=bool(opts["offer"]),
               description="После первого ответа Knit спросит, вести ли отчёт по этому разговору"),
        Select(id="batch", label="Частота обновления отчёта", items=choices, initial_value=initial,
               description="Реже — дешевле, но отчёт отстаёт от разговора"),
        Switch(id="findings_enabled", label="Наблюдения и выводы в отчёте",
               initial=data.get("findings_enabled", True)),
        NumberInput(id="findings_count", label="Максимальное число выводов",
                    initial=data.get("findings_count", 10)),
        TextInput(id="wishes",label="Пожелания ко всем отчётам",initial=wishes.read(store,general=True),multiline=True,
                  placeholder="Например, поясняй термины и выноси числа в таблицы")
    ])
    options = [Switch(id=settings.source_id(key),label=settings.SOURCE_LABELS.get(key,key),
                      initial=on,description="Около 1,40 ₽ за поиск плюс токены модели" if key=="web" else None)
               for key,on in settings.sources_read(data).items()]
    options += [Tags(id="domains",label="Свои сайты",initial=init["domains"],
                     description="Введите домен и нажмите Enter. Поиск по своим сайтам платный."),
                Switch(id="reset_sources",label="Вернуть исходный список",initial=False,
                       description="Ассистент ищет только во включённых источниках")]
    tabs = [report, tab(store), Tab(id="sources", label="Источники поиска", inputs=options)]
    await cl.ChatSettings(tabs).send()
