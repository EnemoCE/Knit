# SPDX-License-Identifier: AGPL-3.0-only
"""Bridge T14 tools to the T7 journal and append-only material store."""
import os
import time
from uuid import uuid4

from .. import claims, journal
from ..papers import QueryError, failure


def schema(sources):
    if not sources.names or os.getenv("KNIT_ALLOW_REMOTE") != "1":
        return []

    def tool(name, **properties):
        return dict(type="function", function=dict(name=name, parameters=dict(
            type="object", properties=properties, required=list(properties), additionalProperties=False)))

    string = {"type": "string"}
    return [tool("search", query=string, source=dict(type="string", enum=["any", *sources.names])),
            tool("open", id=string), tool("open_page", url=string)]


async def execute(store, source, user_ref, call, show, parent, model):
    name, args = call["name"], call["args"]
    started = time.monotonic()
    info = dict(parent, parent_id=parent["span_id"], span_id=uuid4().hex,
                started_ms=round(time.time()*1000))
    read, written, costs = {}, {}, []
    error = None

    def record(event):
        usage = event["usage"]
        costs.append(usage.get("cost_rub", usage.get("cost")))
        meta = journal.metadata(info["trace_id"], event["messages"], temperature=None, max_tokens=None,
                                started_ms=event["started_ms"], parent_id=info["span_id"])
        store.finish(int(user_ref[1:].split(".")[0]), user_ref, event["model"], event["messages"],
                     event["response"], usage, event["elapsed_ms"], event["error"], caller="search",
                     tools=event["tools"], meta=meta, state_read={"source": event["source"]},
                     state_written={"server_tool_use": usage.get("server_tool_use")})

    try:
        if name == "facts":
            from .. import fact_options, ledger
            if not fact_options.enabled(store):
                raise QueryError("Учёт фактов выключен.")
            result = ledger.facts(store, args["subject"])
            read["subject"] = args["subject"]
        elif name == "note":
            try:
                result = claims.note(store, user_ref, args["text"], args["kind"])
            except (ValueError, KeyError) as exc:
                raise QueryError(str(exc)) from None
            written["claim"] = result["id"]
        elif name == "search":
            result = await source.search(args["query"], args["source"], record=record)
            written["found"] = len(result)
            written["sources"] = sorted({hit["source"] for hit in result})
        elif name in ("open", "open_page"):
            key = args.get("id") if name == "open" else None
            result = store.paper(key) if key else None
            if result and (result["full"] or key not in source.ids):
                read["sources"] = [result["ref"]]
            else:
                paper = await source.open(key) if name == "open" else await source.open_page(args["url"])
                result = store.save_paper(user_ref, paper)
                written.update(material=result["ref"], source=paper["source"], url=paper["url"])
                if paper.get("warning"):
                    error = result["warning"] = paper["warning"]
        else:
            raise QueryError("Неизвестный инструмент.")
    except Exception as exc:
        error = failure(exc)
        result = dict(error=error, message=str(exc) if isinstance(exc, QueryError) else
                      f"Источник недоступен ({error}). Попробуйте другой источник.")
    output = journal.pack(result)
    outcome = "ok"
    if error:
        outcome = "partial" if result.get("ref") else ("timeout" if "timeout" in error.lower() else "tool_error")
    with store.db:
        journal.insert(store.db, "tool_calls", book=store.book, user_ref=user_ref, name=name,
                       input=journal.pack(args), output=output, elapsed_ms=round((time.monotonic()-started)*1000),
                       error=error, model=model, kind="tool", tool_call_id=call["id"],
                       state_read=journal.pack(read), state_written=journal.pack(written),
                       cost_rub=None if None in costs else sum(map(float, costs)), outcome=outcome, **info)
    if show:
        await show(name, args, result)
    return dict(role="tool", tool_call_id=call["id"], content=output)
