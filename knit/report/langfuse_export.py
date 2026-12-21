# SPDX-License-Identifier: AGPL-3.0-only
"""Export a structural trace to local JSON. No model content, SDK or network by default.

Optional --send-local requires a local Langfuse host, all three credentials/settings
and the Langfuse SDK with its LangChain callback. Only original IDs and timing,
prices, counts and outcomes are copied. The journal remains authoritative.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
from uuid import UUID

from .dashboard import journal

_ID = re.compile("[0-9a-f]{32}")
_NUMBERS = ("started_ms", "ttft_ms", "elapsed_ms", "cost_rub", "input_tokens",
            "output_tokens", "reasoning_tokens", "max_tokens", "temperature")
_OUTCOMES = {"ok", "tool_error", "partial", "timeout", "refusal", "length", "budget",
             "tool_limit", "interrupted", "error", "rejected"}
_LABELS = {"chat", "editor", "title", "reader", "simulator", "examiner", "search", "open",
           "search_papers", "open_paper", "open_page", "open_source", "read_section",
           "write_section", "delete_section", "set_title", "finish"}


def export(db, trace_id):
    """Select a strict allowlist. No inputs, responses, tool arguments or free-form state."""
    if not _ID.fullmatch(trace_id) or not int(trace_id, 16):
        raise ValueError("Нужен 32-значный идентификатор трейса из журнала.")
    result = {"trace_id": trace_id, "spans": []}
    for table, kind in (("model_calls", "model"), ("tool_calls", "tool")):
        label = "caller" if kind == "model" else "name"
        fields = ",".join((label, "span_id", "parent_id", "outcome", *_NUMBERS))
        for row in db.execute(f"SELECT {fields} FROM {table} WHERE trace_id=? ORDER BY rowid", (trace_id,)):
            span = row["span_id"]
            if not _ID.fullmatch(span or ""):
                raise ValueError("Не хватает идентификатора шага.")
            parent = row["parent_id"]
            stats = {k: row[k] for k in _NUMBERS if isinstance(row[k], (int, float))}
            stats["outcome"] = row["outcome"] if row["outcome"] in _OUTCOMES else "unknown"
            result["spans"].append(dict(id=span, kind=kind, stats=stats,
                                        name=row[label] if row[label] in _LABELS else kind,
                                        parent=parent if _ID.fullmatch(parent or "") else None))
    if not result["spans"]:
        raise ValueError("Трейс не найден.")
    return result


def _callbacks(handler, payload):
    """Feed metadata to LangChain using the journal's model → tool relationships."""
    root = UUID(hex=payload["trace_id"])
    handler.on_chain_start({"name":"Knit"}, {}, run_id=root, name="Knit")
    for model in payload["spans"]:
        if model["kind"] != "model":
            continue
        run = UUID(hex=model["id"])
        handler.on_chain_start({"name":model["name"]}, {}, run_id=run, parent_run_id=root, name=model["name"])
        for tool in payload["spans"]:
            if tool["kind"] == "tool" and tool["parent"] == model["id"]:
                child = UUID(hex=tool["id"])
                handler.on_tool_start({"name":tool["name"]}, "{}", run_id=child, parent_run_id=run)
                handler.on_tool_end(tool["stats"], run_id=child, parent_run_id=run)
        handler.on_chain_end(model["stats"], run_id=run, parent_run_id=root)
    handler.on_chain_end({"spans":len(payload["spans"])}, run_id=root)


def send_local(payload):
    host = os.getenv("LANGFUSE_HOST", "")
    public = os.getenv("LANGFUSE_PUBLIC_KEY")
    secret = os.getenv("LANGFUSE_SECRET_KEY")
    if not (host and public and secret):
        raise ValueError("Нужны LANGFUSE_HOST, LANGFUSE_PUBLIC_KEY и LANGFUSE_SECRET_KEY.")
    if (not re.fullmatch(r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?/?", host)
            or os.getenv("LANGFUSE_BASE_URL", host) != host):
        raise ValueError("Для локального экспорта укажите адрес Langfuse на этом компьютере.")
    from langfuse import Langfuse
    from langfuse.langchain import CallbackHandler

    try:
        client = Langfuse(public_key=public, secret_key=secret, host=host)
        handler = CallbackHandler(public_key=public, trace_context={"trace_id": payload["trace_id"]})
        _callbacks(handler, payload)
        client.flush()
    except Exception:
        raise ValueError("Не удалось передать метаданные в локальный Langfuse.") from None


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace_id")
    parser.add_argument("--db", default=os.getenv("KNIT_DB", "runs/knit.sqlite"))
    parser.add_argument("--output", type=Path, default=Path("runs/langfuse.json"))
    parser.add_argument("--send-local", action="store_true")
    opts = parser.parse_args(args)
    try:
        with closing(journal(opts.db)) as db:
            payload = export(db, opts.trace_id)
        if opts.output.suffix != ".json" or opts.output.resolve() == Path(opts.db).resolve():
            parser.error("Укажите отдельный выходной файл .json.")
        opts.output.parent.mkdir(exist_ok=True, parents=True)
        opts.output.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        if opts.send_local:
            send_local(payload)
    except ValueError as exc:
        parser.error(str(exc))
    except ImportError:
        parser.error("Для --send-local установите Langfuse с обработчиком LangChain.")


if __name__ == "__main__":
    main()
