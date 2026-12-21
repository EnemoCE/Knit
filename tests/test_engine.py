import asyncio, json, os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from knit import engine as e


class Engine(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)

        self.enterContext(patch.multiple(
            e, root=root, db=root/"test.sqlite",
            book="a", base="", events=[]
        ))

        self.enterContext(patch.dict(
            os.environ,
            KNIT_RERANK="0",
            KNIT_ALLOW_REMOTE="0"
        ))

        self.http = self.enterContext(
            patch.object(e, "post", side_effect=self.fake)
        )

        self.mem = e.Memory(e.db, e.book)
        self.addCleanup(self.mem.close)
        self.ids = [0]

    def fake(self, url, body, headers=None):
        if url.endswith("/embed"):
            return {
                "embeddings": [
                    [0.,1.] if "Beta" in s else [1.,0.]
                    for s in body["input"]
                ]
            }

        data = json.loads(body["messages"][1]["content"])

        if "facts" in body["messages"][0]["content"]:
            obj = {
                "facts": [
                    [0,"Orion","цена",data[0].split()[-1]],
                    [0,"Orion","цена","999"]
                ]
            }
        else:
            obj = {"answer":"OK","ids":self.ids}

        return {"message":{"content":json.dumps(obj)}}

    def ask(self):
        return asyncio.run(e.ask("Цена Orion?"))

    def add(self):
        self.mem.put("a","Orion цена 500")

    def test_empty(self):
        self.assertIn("Недостаточно",self.ask())
        self.http.assert_not_called()

    def test_index(self):
        self.add()
        self.assertIn("Orion цена 500",self.ask())

    def test_cache(self):
        self.add()
        self.ask()
        self.http.reset_mock()
        self.ask()
        self.assertEqual(self.http.call_count,2)

    def test_update(self):
        self.add()
        self.ask()
        self.mem.put("a","Orion цена 700")
        self.assertIn("a v2 L1-1",self.ask())

    def test_verified_filter(self):
        from knit.research import Book
        self.add()
        self.mem.put("b","Orion цена 700")
        b = Book(self.mem)
        for src, value in [("a","500"),("b","700")]:
            fid = b.confirm(src,1,1,"Orion","цена",value,"2026-01-01",1)
        self.assertEqual(json.loads(e.retrieve("Orion")), [])
        b.choose(fid,"review")
        hits = e.retrieve("Orion")
        self.assertIn("700", hits)
        self.assertNotIn("500", hits)
        b.facts.retract(fid)
        self.assertNotIn("700", e.retrieve("Orion"))

    def test_stale(self):
        self.add()
        self.ask()
        self.mem.put("a","Orion цена 700")
        hits=json.loads(e.retrieve("Orion"))
        self.assertEqual(
            [h["text"] for h in hits],
            ["Orion цена 700"]
        )

    def test_wiki(self):
        self.add()
        self.ask()
        page=next(e.root.rglob("index.md"))
        self.assertIn("500",page.read_text())

    def test_conflict(self):
        self.add()
        self.mem.put("b","Orion цена 700")
        s=self.ask()
        for token in ("расхождение","500","700"):
            self.assertIn(token,s)

    def test_agreement(self):
        self.add()
        self.mem.put("b","Orion цена 500")
        self.assertNotIn("расхождение",self.ask())

    def test_reference(self):
        self.add()
        self.assertIn("a v1 L1-1",self.ask())

    def test_invented(self):
        self.add()
        self.assertEqual(
            e.build("a",1,"Orion цена 500")[0]["facts"],
            [["orion","цена","500"]]
        )

    def test_bad_ids(self):
        self.add()
        for self.ids in ([-1],[1],[True],["0"]):
            self.assertIn("Недостаточно",self.ask())

    def test_abstain(self):
        self.add()
        self.ids=[]
        self.assertIn("Недостаточно",self.ask())

    def test_remote(self):
        e.base="https://example.invalid/v1"
        with self.assertRaisesRegex(ValueError,"Remote disabled"):
            e.llm("test",[])
        self.http.assert_not_called()

    def test_rrf(self):
        self.add()
        self.mem.put("b","Beta")
        hits=json.loads(e.retrieve("Beta Orion цена"))
        self.assertEqual(hits[0]["text"],"Orion цена 500")

    def test_book(self):
        self.add()
        self.ask()
        e.book="other"
        e.root=e.root/"other"
        self.assertIn("Недостаточно",self.ask())
        self.assertEqual(len(self.mem.current()),1)
