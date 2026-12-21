# SPDX-License-Identifier: AGPL-3.0-only
from contextlib import closing
import sqlite3
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from knit.report.bibliography import backfill
from knit.report.editor import inputs
from knit.report.store import Store
from knit.report.versions import Report


class Papers(IsolatedAsyncioTestCase):
    async def test_metadata_migration_without_source_changes(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/"journal.sqlite"
            with closing(sqlite3.connect(path)) as db:
                db.execute("CREATE TABLE chat_papers(book,paper_id,url,title,full,num INTEGER)")
            with closing(Store(path)) as store:
                store.new_session()
                q = store.ask(1,"Вопрос", [("тест.md","Файл")])
                a = store.local_reply(1,"Ответ")
                paper = dict(id="MED:42",title="Название",authors="Smith J.",year="2021",
                             journal="Science",doi="10.1234/42",url="https://europepmc.org/article/MED/42",
                             full=True,abstract="Аннотация",body="Только полный текст")
                store.save_paper(q,paper)
                text,exchange=store.source("d2")
                self.assertEqual(exchange.metadata["doi"],paper["doi"])
                self.assertEqual(store.source(q)[1].metadata["role"],"user")
                self.assertEqual(store.source("d1")[1].metadata["name"],"тест.md")
                store.db.execute("UPDATE chat_papers SET authors=NULL,year=NULL,doi=NULL,abstract=NULL")
                fake = AsyncMock()
                fake.hits={paper["id"]:paper}
                self.assertEqual(await backfill(store,fake),(1,1))
                self.assertEqual(await backfill(store,fake),(0,0))
                fake.search_papers.assert_awaited_once()
                self.assertEqual(store.source("d2")[0],text)
                payload=inputs(store,Report("Тема",()),[q,a],6000)[0][-1]["content"]
                self.assertIn("[d2] Smith J (2021). Название. Science.",payload)
                self.assertIn("Аннотация",payload)
                self.assertNotIn("Только полный текст",payload)
