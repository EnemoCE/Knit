# SPDX-License-Identifier: AGPL-3.0-only
"""Three independent research questions before the long calibration."""
import asyncio
import os
from contextlib import closing
from pathlib import Path

from knit.report.chat import answer, model_client
from knit.report.papers import EuropePMC
from knit.report.store import Store
from .limits import Budget, spent

QUESTIONS = [
    "Какие есть данные о роли латеральной хабенулы в торможении дофаминовых нейронов у крысы? Сравни первичные работы, методы и выборки.",
    "В каких первичных работах на крысах сравнивали выброс дофамина в ядре и оболочке прилежащего ядра при пищевом подкреплении? Нужны измерения и числа.",
    "Что показывают первичные исследования о роли дофамина в выборе между лёгкой и затратной наградой у крыс? Какие там размеры выборок и величины эффектов?",
]


async def quiet(text):
    pass


async def check(folder, i, question):
    with closing(Store(folder / f"check-{i}.sqlite", "preflight")) as s:
        if not s.history(1):
            s.ask(s.new_session(), question)
        if len(s.history(1)) < 2:
            last = s.db.execute("SELECT trace_id FROM model_calls ORDER BY rowid DESC LIMIT 1").fetchone()
            client = model_client()
            client.extra_body["provider"] = {"order": ["xiaomi", "deepinfra"], "allow_fallbacks": False}
            _, error = await answer(s, 1, "s1.1", client, quiet, papers=EuropePMC(),
                                    guard=Budget(s.db, 75), trace_id=last[0] if last else None)
            if error:
                raise RuntimeError(error)
        counts = dict(s.db.execute("SELECT name,count(*) FROM tool_calls "
                                   "WHERE error IS NULL GROUP BY name"))
        print(i, counts, spent(s.db), flush=True)
        return all(counts.get(name) for name in ("search_papers", "open_paper"))


async def run(folder):
    os.environ["KNIT_STAGE"] = "t9-calibration"
    results = await asyncio.gather(*(check(folder, i, q) for i, q in enumerate(QUESTIONS, 1)),
                                   return_exceptions=True)
    if not all(r is True for r in results):
        raise RuntimeError(f"Проверьте поиск и чтение статей до калибровки: {results}")


if __name__ == "__main__":
    asyncio.run(run(Path("runs/calibration")))
