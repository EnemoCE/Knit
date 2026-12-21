# SPDX-License-Identifier: AGPL-3.0-only
"""Display-only size of retrieved content. Never fetch a vocabulary while opening a chat."""
from functools import lru_cache
import hashlib
from pathlib import Path

MIMO_SHA = "ff15eb925890d6b71b5160de4b846fbd13178438ab463b38ecc953e8cd1dcb3e"


@lru_cache(maxsize=1)
def _mimo(path):
    try:
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == MIMO_SHA:
            from tokenizers import Tokenizer
            return Tokenizer.from_file(str(path))
    except (OSError, ImportError):
        return None


def token_label(text, model, total=None):
    if not text and not total:
        return ""
    tokenizer = _mimo(Path("runs/tokenizer.json").resolve()) if "mimo-v2.6-pro" in (model or "").lower() else None
    measured = len(tokenizer.encode(text, add_special_tokens=False).ids) if tokenizer else len(text.encode())/3
    partial = total and total > len(text)
    if partial:
        measured = measured * total / len(text) if text else total/3
    n = max(1, round(measured))
    suffix = "ов" if 11 <= n%100 <= 14 else {1:"", 2:"а", 3:"а", 4:"а"}.get(n%10,"ов")
    prefix = "≈ " if partial or not tokenizer else ""
    return prefix + f"{n:,}".replace(",", " ") + " токен" + suffix
