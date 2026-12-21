# SPDX-License-Identifier: AGPL-3.0-only
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from knit.report import brand


class BrandTest(unittest.TestCase):
    def test_assets_and_local_help(self):
        with tempfile.TemporaryDirectory() as folder:
            public = Path(folder) / "public"
            brand.install(public)
            for theme in ("light", "dark"):
                logo = ET.parse(public / f"logo_{theme}.svg")
                self.assertIsNotNone(logo.find("./*[@id='wordmark']"))
                self.assertEqual(logo.getroot().get("aria-label"), "Knit")
            icon = ET.parse(public / "favicon.svg")
            self.assertEqual(icon.getroot().get("viewBox"), "0 0 64 64")
            self.assertIsNone(icon.find("./*[@id='wordmark']"))
            self.assertIsNotNone(icon.find("./*[@id='mark']"))
            self.assertIn("# Knit", (Path(folder) / "chainlit_ru-Knit.md").read_text())
