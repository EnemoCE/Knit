# SPDX-License-Identifier: AGPL-3.0-only
"""knit.report.llm without the network: urlopen is replaced by a fake."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from knit.report import llm

ENV = {"KNIT_BASE": "https://example.test/v1", "KNIT_API_KEY": "k", "KNIT_MODEL": "m",
       "KNIT_ALLOW_REMOTE": "1"}


def fake(payload, seen):
    def urlopen(request, timeout):
        seen.append(request)
        return io.BytesIO(json.dumps(payload).encode())
    return urlopen


class Client(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        cwd = Path.cwd()
        os.chdir(folder.name)
        self.addCleanup(os.chdir, cwd)
        for target in (patch.dict(os.environ, ENV, clear=True), patch.object(llm, "load_env")):
            target.start()
            self.addCleanup(target.stop)

    def test_chat_returns_text_usage_and_sends_bearer(self):
        seen = []
        payload = {"model": "m-1", "usage": {"total_tokens": 7},
                   "choices": [{"message": {"content": "привет"}}]}
        with patch.object(llm, "urlopen", fake(payload, seen)):
            reply = llm.chat([{"role": "user", "content": "hi"}])
        self.assertEqual((reply["text"], reply["model"], reply["usage"]),
                         ("привет", "m-1", {"total_tokens": 7}))
        self.assertEqual(seen[0].full_url, "https://example.test/v1/chat/completions")
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer k")
        self.assertEqual(json.loads(seen[0].data)["model"], "m")

    def test_empty_reply_and_http_error_raise(self):
        empty = {"choices": [{"message": {"content": ""}}]}
        with patch.object(llm, "urlopen", fake(empty, [])):
            with self.assertRaises(llm.LLMError):
                llm.chat([{"role": "user", "content": "hi"}])

        def refuse(request, timeout):
            raise HTTPError(request.full_url, 401, "no", {}, io.BytesIO(b"bad key"))
        with patch.object(llm, "urlopen", refuse):
            with self.assertRaisesRegex(llm.LLMError, "HTTP 401: bad key"):
                llm.chat([{"role": "user", "content": "hi"}])

    def test_missing_settings_raise_before_any_request(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(llm.LLMError):
                llm.chat([{"role": "user", "content": "hi"}], model="m")

    def test_models_are_sorted_and_filtered(self):
        payload = {"data": [{"id": "b-mimo"}, {"id": "a-other"}, {"id": "A-MiMo"}]}
        with patch.object(llm, "urlopen", fake(payload, [])):
            self.assertEqual(llm.models("mimo"), ["A-MiMo", "b-mimo"])


class EnvFile(unittest.TestCase):
    def test_file_fills_gaps_but_real_environment_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("# note\nKNIT_BASE=https://file/v1\nKNIT_MODEL='from-file'\nbroken\n")
            with patch.dict(os.environ, {"KNIT_BASE": "https://real/v1"}, clear=True):
                llm.load_env(path)
                self.assertEqual(os.environ["KNIT_BASE"], "https://real/v1")
                self.assertEqual(os.environ["KNIT_MODEL"], "from-file")


if __name__ == "__main__":
    unittest.main()
