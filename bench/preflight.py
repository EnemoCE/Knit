# SPDX-License-Identifier: AGPL-3.0-only
"""Three independent research questions before the long calibration."""
import asyncio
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


async def run(folder):
    with closing(Store(folder / "check.sqlite", "preflight")) as s:
        client = model_client()
        for i, question in enumerate(QUESTIONS, 1):
            ref = f"s{i}.1"
            history = s.history(i)
            if not history:
                assert s.new_session() == i
                s.ask(i, question)
            if len(history) < 2:
                _, error = await answer(s, i, ref, client, quiet, papers=EuropePMC(),
                                        guard=Budget(s.db, 300))
                if error:
                    raise RuntimeError(error)
            counts = dict(s.db.execute("SELECT name,count(*) FROM tool_calls "
                                       "WHERE user_ref=? AND error IS NULL GROUP BY name", (ref,)))
            print(i, counts, spent(s.db), flush=True)
            if not all(counts.get(name) for name in ("search_papers", "open_paper")):
                raise RuntimeError("Проверьте поиск и чтение статей до калибровки")


if __name__ == "__main__":
    asyncio.run(run(Path("runs/calibration")))
