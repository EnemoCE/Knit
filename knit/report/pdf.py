# SPDX-License-Identifier: AGPL-3.0-only
"""Print a self-contained Knit page using a separate, temporary Chrome profile.

KNIT_BROWSER overrides discovery with one absolute executable path.
KNIT_PDF_TIMEOUT sets the print timeout in seconds (default 60).
"""
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


class PDFUnavailable(RuntimeError):
    """The report page can still be printed interactively."""


def _browser():
    if "KNIT_BROWSER" in os.environ:
        path = Path(os.environ["KNIT_BROWSER"])
        if (path.is_absolute() and not path.as_posix().startswith("//")
                and (os.name != "nt" or path.suffix.lower() == ".exe")
                and os.path.isfile(path) and os.access(path, os.X_OK)):
            return str(path)
        raise PDFUnavailable("Проверьте KNIT_BROWSER. Нужен абсолютный путь к исполняемому файлу "
                             "Chrome или Chromium. Можно выбрать «Печать» → PDF.")
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
                 "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                 "/Applications/Chromium.app/Contents/MacOS/Chromium", "chrome.exe"):
        if path := shutil.which(name):
            return path
    raise PDFUnavailable("Chrome или Chromium не найден. Откройте отчёт и выберите «Печать» → PDF.")


def headless_args(root):
    """Use only with a fresh temporary profile, never a user's Chrome profile."""
    args = ["--headless", "--no-first-run", "--no-default-browser-check",
            "--disable-background-networking", "--disable-component-update", "--disable-sync",
            f"--user-data-dir={root / 'profile'}"]
    if sys.platform == "darwin":
        args.append("--use-mock-keychain")
    return args


def _timeout():
    try:
        seconds = float(os.getenv("KNIT_PDF_TIMEOUT", "60"))
        if math.isfinite(seconds) and seconds > 0:
            return seconds
    except ValueError:
        pass
    raise PDFUnavailable("Укажите положительное число секунд в KNIT_PDF_TIMEOUT "
                         "или выберите «Печать» → PDF.")


def _print_html(html):
    # Chrome hides closed details even on paper. Expand the generated disclosure
    # widgets in the snapshot only, without relying on beforeprint JavaScript.
    html = re.sub(r"<details(?=[\s>])", "<details open", html, flags=re.I)

    # Relative app links would disclose the temporary file path in PDF annotations.
    # Match only opening anchors emitted by page_html, never quoted report text.
    def public_href(attr):
        url = attr[1].strip("\"'").lower()
        return attr[0] if url.startswith(("#", "https://", "http://")) else ""

    def anchor(tag):
        return re.sub(r"""\s+href\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""", public_href, tag[0], flags=re.I)

    return re.sub(r"<a\s[^>]*>", anchor, html, flags=re.I)


def pdf_bytes(html: str) -> bytes:
    """Print trusted page_html output, never raw user HTML or URLs. Run off the event loop."""
    browser, timeout = _browser(), _timeout()
    # Keep only inline formatting. The interactive page's scripts never need to run.
    policy = """<meta charset="utf-8"><meta http-equiv="Content-Security-Policy"
        content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">"""
    html = _print_html(html)
    head = re.search(r"<head\b[^>]*>", html, re.I)
    pos = head.end() if head else 0
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TMPDIR", "TEMP", "SYSTEMROOT")
           if k in os.environ}
    try:
        with tempfile.TemporaryDirectory(prefix="knit-print-") as directory:
            root = Path(directory).resolve()
            page, output = root / "report.html", root / "report.pdf"
            page.write_text(html[:pos] + policy + html[pos:], encoding="utf-8")
            subprocess.run([
                browser, *headless_args(root),
                "--host-resolver-rules=MAP * ~NOTFOUND", "--no-pdf-header-footer",
                f"--print-to-pdf={output}", page.as_uri()
            ], check=True, timeout=timeout, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            data = output.read_bytes()
            if data.startswith(b"%PDF-") and data.rstrip().endswith(b"%%EOF"):
                return data
    except (OSError, OverflowError, subprocess.SubprocessError) as exc:
        raise PDFUnavailable("Не удалось собрать PDF. Откройте отчёт и выберите «Печать» → PDF.") from exc
    raise PDFUnavailable("PDF повреждён. Откройте отчёт и выберите «Печать» → PDF.")
