# SPDX-License-Identifier: AGPL-3.0-only
"""Minimal chat client for an OpenAI-compatible API. Standard library only.

Settings come from the environment, or from a git-ignored ``.env`` file in the
repository root (see ``.env.example``):

    KNIT_BASE     base URL ending in /v1
    KNIT_API_KEY  bearer token
    KNIT_MODEL    default model id
    KNIT_ALLOW_REMOTE  set to 1 to allow external HTTPS requests

Smoke test from the repository root:

    python3 -m knit.report.llm --models mimo
    python3 -m knit.report.llm "Расскажи короткий факт про космос."
"""
import argparse
from contextlib import closing
from uuid import uuid4

from . import journal, spend
from .store import Store
import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]


class LLMError(RuntimeError):
    """The provider could not be reached or refused the request."""


class RemoteDisabled(LLMError):
    """The notebook owner has not enabled external model calls."""


def load_env(path=ROOT / ".env"):
    """Read KEY=VALUE lines into os.environ; real environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def settings():
    load_env()
    base = os.environ.get("KNIT_BASE", "").rstrip("/")
    key = os.environ.get("KNIT_API_KEY", "")
    url = urlsplit(base)
    if not url.hostname or url.scheme not in ("http", "https") or url.username is not None:
        raise LLMError("Проверьте KNIT_BASE в .env")
    if url.hostname not in ("localhost", "127.0.0.1", "::1"):
        if os.getenv("KNIT_ALLOW_REMOTE") != "1":
            raise RemoteDisabled("Внешняя модель отключена. Для отправки данных задайте KNIT_ALLOW_REMOTE=1 в .env.")
        if url.scheme != "https":
            raise LLMError("Внешняя модель требует HTTPS")
    if not key:
        raise LLMError("Задайте KNIT_API_KEY в .env")
    return base, key


def _call(method, path, body=None, timeout=120):
    base, key = settings()
    request = Request(
        base + path,
        data=None if body is None else json.dumps(body).encode("utf-8"),
        method=method,
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "User-Agent": "knit/0.1",
        },
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:500]
        raise LLMError(f"HTTP {error.code}: {detail}") from None
    except (URLError, TimeoutError) as error:
        raise LLMError(f"Network error: {error}") from None


def models(contains=""):
    """Model ids the provider offers, optionally filtered by a substring."""
    ids = sorted(item["id"] for item in _call("GET", "/models", timeout=30)["data"])
    return [i for i in ids if contains.casefold() in i.casefold()]


def chat(messages, model=None, temperature=0, max_tokens=1024, timeout=120):
    """Send one chat request and return the reply with its accounting.

    ``messages`` is the usual list of {"role", "content"} dicts. Returns a dict
    with ``text``, ``model`` (as the provider reports it), ``usage`` (the
    provider's token counts, possibly empty) and ``elapsed_ms``. Raises
    LLMError on a network failure, an HTTP error or an empty reply.
    """
    load_env()
    model = model or os.environ.get("KNIT_MODEL")
    if not model:
        raise LLMError("No model: pass model=… or set KNIT_MODEL")
    settings()
    spend.check()
    meta = journal.metadata(uuid4().hex, messages, temperature=temperature, max_tokens=max_tokens,
                            started_ms=round(time.time()*1000))
    started = time.perf_counter()
    reply, text, error = {}, "", None
    try:
        reply = _call("POST", "/chat/completions", dict(
            model=model, messages=messages, temperature=temperature, max_tokens=max_tokens,
        ), timeout)
        try:
            text = reply["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise LLMError("Unexpected reply shape") from None
        if not text:
            raise LLMError("Empty reply")
    except (Exception, KeyboardInterrupt) as exc:
        error = type(exc).__name__
        if isinstance(exc, LLMError) and str(exc).startswith(("HTTP 401:", "HTTP 403:")):
            error = "HTTP_" + str(exc)[5:8]
        raise
    finally:
        elapsed = round((time.perf_counter() - started) * 1000)
        if not isinstance(reply, dict):
            reply = {}
        usage = reply.get("usage") or {}
        with closing(Store()) as store:
            store.finish(None, None, model, messages, text, usage, elapsed, error,
                         caller="dev", meta=meta)
    return dict(text=text, model=reply.get("model", model), usage=usage, elapsed_ms=elapsed)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Smoke test for the Knit chat client")
    parser.add_argument("prompt", nargs="?", help="user message to send")
    parser.add_argument("--model", help="model id (default: KNIT_MODEL)")
    parser.add_argument("--models", nargs="?", const="", metavar="FILTER",
                        help="list model ids, optionally those containing FILTER")
    parser.add_argument("--max-tokens", type=int, default=1024)
    args = parser.parse_args(argv)
    try:
        if args.models is not None:
            print("\n".join(models(args.models)))
        elif args.prompt:
            reply = chat([{"role": "user", "content": args.prompt}],
                         model=args.model, max_tokens=args.max_tokens)
            print(reply["text"])
            print(json.dumps({k: reply[k] for k in ("model", "usage", "elapsed_ms")},
                             ensure_ascii=False), file=sys.stderr)
        else:
            parser.error("give a prompt or --models")
    except (LLMError, spend.BudgetReached) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
