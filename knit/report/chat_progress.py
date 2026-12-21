# SPDX-License-Identifier: AGPL-3.0-only
"""Live progress belongs to one notebook session and never enters model history."""
import asyncio
import logging
import time
from contextlib import asynccontextmanager, suppress

_active = {}


def current(book, number):
    state = _active.get((book, number))
    return state.label() if state else None


class Progress:
    def __init__(self):
        self.started = time.monotonic()
        self.searches = self.opened = 0
        self.writing = False

    def tool(self, name, result):
        self.writing = False
        if isinstance(result, dict) and result.get("error"):
            return
        if name in ("search", "search_papers"):
            self.searches += 1
        elif name in ("open", "open_paper", "open_page"):
            self.opened += 1

    def label(self):
        elapsed = int(time.monotonic() - self.started)
        parts = ["Готовлю ответ" if self.writing else
                 "Изучаю источники" if self.searches or self.opened else "Жду ответ модели"]
        if self.searches:
            parts.append(f"поисков {self.searches}")
        if self.opened:
            parts.append(f"открыто материалов {self.opened}")
        parts.append(f"{elapsed // 60}:{elapsed % 60:02}")
        return " · ".join(parts)


async def _ticker(message, state):
    try:
        # Keep the indicator separate from the streamed reply, including across tool calls.
        message.content = state.label()
        await message.send()
        while True:
            await asyncio.sleep(2)
            message.content = state.label()
            await message.update()
    except Exception as exc:
        logging.getLogger(__name__).warning("Статус чата недоступен (%s)", type(exc).__name__)


@asynccontextmanager
async def track(book, number, message):
    key = book, number
    state = _active[key] = Progress()
    task = asyncio.create_task(_ticker(message, state))
    try:
        yield state
    finally:
        _active.pop(key, None)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        with suppress(Exception):
            await message.remove()


def duplicate(store, session, text, files):
    if files or not current(store.book, session):
        return False
    last = store.history(session)[-1:]
    return bool(last and last[0][1] == "user" and last[0][2].strip() == text.strip()
                and not store.materials(last[0][0]))
