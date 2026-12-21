# SPDX-License-Identifier: AGPL-3.0-only
"""Live editor exercise. Run with python -m bench.editor_probe."""
import asyncio
import json
import re
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from knit.report.chat import model_client
from knit.report.editor import edit
from knit.report.markup import parse
from knit.report.store import Store
from knit.report.versions import Report, Section, Versions


def prepare(store, data):
    store.new_session()
    for block in [*data["sources"].values(), data["exchange"]]:
        q, a = re.split(r"\n\n\[s1\.\d+ ассистент\]\n", block)
        store.ask(1, q.split("\n", 1)[1])
        store.local_reply(1, a)
    report = Report.from_editor(data["report"])
    initial = Report(report.title, tuple(Section(s.title, s.body) for s in report.sections))
    Versions(store).save(initial, "initial", "Исходный отчёт", ["s1.2", "s1.4"])


def checks(store, calls, report):
    def index(name, key, value):
        return next((i for i, (n, args, err) in enumerate(calls)
                     if n == name and args.get(key) == value and not err), None)
    opened = index("open_source", "ref", "s1.4")
    written = index("write_section", "id", "sec-1")
    known = next((s.body.lower() for s in report.sections if s.id == "sec-1"), "")
    text = report.render().lower()
    for section in report.sections:
        parse(section.body, store.source)
    return [opened is not None and written is not None and opened < written,
            all(re.search(pattern, known) for pattern in
                (r"\b2\s*%", r"412", r"20[–—-]30", r"не подтвер|не воспро|опроверг|неподтвер")),
            any(s.id != "sec-1" and "дневн" in (s.title+s.body).lower() and
                re.search(r'<src [^>]+>\s*\|[^<]+\|\s*</src>', s.body) for s in report.sections),
            all(re.search(pattern, text) for pattern in
                ("брукс", "медник", "инерци", "польз|перевеш", "расхожд|расход|спор|разноглас|противореч")),
            True]


async def main():
    data = json.loads(Path("eval/dialogs/editor-probe.json").read_text(encoding="utf-8"))
    with closing(Store("runs/editor-probe.sqlite", uuid4().hex)) as store:
        prepare(store, data)
        version = await edit(store, model_client(), ["s1.5", "s1.6"], uuid4().hex)
        calls = [(name, json.loads(args), err) for name, args, err in store.db.execute(
            "SELECT name,input,error FROM tool_calls WHERE book=? ORDER BY rowid", (store.book,))]
        for name, args, err in calls:
            print(name, json.dumps(args, ensure_ascii=False), err or "OK")
        if not version:
            raise RuntimeError("Редактор не изменил отчёт")
        print(version.report.render())
        print(f"{version.cost_rub:.4f} ₽ · {version.elapsed_ms / 1000:.1f} с")
        for label, ok in zip(data["expect"], checks(store, calls, version.report), strict=True):
            print("[x]" if ok else "[ ]", label)


if __name__ == "__main__":
    asyncio.run(main())
