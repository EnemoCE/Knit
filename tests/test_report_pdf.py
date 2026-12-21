# SPDX-License-Identifier: AGPL-3.0-only
import io
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

from knit.report.pdf import PDFUnavailable, pdf_bytes


@patch("knit.report.pdf.shutil.which", return_value="/usr/bin/chromium")
class PrintTest(unittest.TestCase):
    @patch.dict(os.environ, KNIT_API_KEY="test-secret")
    def test_isolated_print_and_cleanup(self, browser):
        content = b"%PDF-1.4\nexample\n%%EOF\n"
        paths = []

        def print_page(args, **kwargs):
            self.assertTrue(kwargs["check"])
            self.assertGreater(kwargs["timeout"], 0)
            self.assertNotIn("KNIT_API_KEY", kwargs["env"])
            self.assertNotIn("--no-sandbox", args)
            self.assertIn("--no-pdf-header-footer", args)
            page = Path(unquote(urlsplit(args[-1]).path))
            paths.append(page)
            html = page.read_text(encoding="utf-8")
            self.assertIn("Кириллица", html)
            self.assertLess(html.index("default-src 'none'"), html.index("<script>"))
            self.assertIn(f"--user-data-dir={page.parent / 'profile'}", args)
            output = next(arg.split("=", 1)[1] for arg in args if arg.startswith("--print-to-pdf="))
            Path(output).write_bytes(content)

        with patch("knit.report.pdf.subprocess.run", side_effect=print_page):
            for _ in range(2):
                self.assertEqual(pdf_bytes("<head><script></script></head>Кириллица"), content)
        self.assertNotEqual(*paths)
        self.assertFalse(any(page.parent.exists() for page in paths))

    def test_fallback(self, browser):
        browser.return_value = None
        with self.assertRaisesRegex(PDFUnavailable, "Печать"):
            pdf_bytes("<head></head>")
        browser.return_value = "chromium"
        for error in (subprocess.TimeoutExpired("chrome", 60), subprocess.CalledProcessError(1, "chrome"),
                      OSError(), None):
            with self.subTest(error=error), patch("knit.report.pdf.subprocess.run", side_effect=error):
                with self.assertRaisesRegex(PDFUnavailable, "Печать"):
                    pdf_bytes("<head></head>")

    def test_truncated_pdf(self, browser):
        def print_page(args, **kwargs):
            output = next(arg.split("=", 1)[1] for arg in args if arg.startswith("--print-to-pdf="))
            Path(output).write_bytes(b"%PDF-1.4")

        with patch("knit.report.pdf.subprocess.run", side_effect=print_page):
            with self.assertRaisesRegex(PDFUnavailable, "Печать"):
                pdf_bytes("<head></head>")


@unittest.skipUnless(os.getenv("KNIT_TEST_PDF") == "1", "Optional local check with Chrome and pypdf")
class BrowserTest(unittest.TestCase):
    def test_searchable_pdf(self):
        from pypdf import PdfReader

        html = """<!doctype html><html lang="ru"><head>
            <style>@media print {button {display:none} tr {break-inside:avoid}}</style>
            </head><body><h1>Проверка</h1><p>Версия 1 · 21.12.2026</p>
            <table><tr><td>Ларсен</td><td>41 %</td></tr></table>
            <a href="#src">↗ 1·5</a><p id="src">Источники</p><button>Печать</button>
            <script>document.body.innerText = 'Удалено'</script></body></html>"""
        pdf = PdfReader(io.BytesIO(pdf_bytes(html)))
        text = pdf.pages[0].extract_text()
        for term in ("Проверка", "Версия 1", "21.12.2026", "Ларсен", "41 %", "Источники"):
            self.assertIn(term, text)
        self.assertNotIn("Печать", text)
        self.assertTrue(pdf.pages[0].get("/Annots"))
