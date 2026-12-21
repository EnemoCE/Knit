# SPDX-License-Identifier: AGPL-3.0-only
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from contextlib import closing

from knit.report import model_options as m
from knit.report.store import Store


class Persistence(unittest.TestCase):
    @patch.dict(os.environ, KNIT_MODEL="mimo")
    @patch.object(m, "_catalog", ["mimo", "editor"])
    def test_select_persist_warn_and_reset(self):
        with TemporaryDirectory() as d:
            with closing(Store(d+"/db")) as store:
                self.assertEqual(m.update(store,dict(custom_assistant="other",model_editor="editor")),["other"])
            with closing(Store(d+"/db")) as store:
                self.assertEqual(m.choice(store).assistant,"other")
                self.assertEqual(m.choice(store).editor,"editor")
                m.update(store,dict(reset_model=True))
                self.assertEqual(m.choice(store).assistant,"mimo")
                self.assertTrue(m.choice(store).follow_assistant)
