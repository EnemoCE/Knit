# SPDX-License-Identifier: AGPL-3.0-only
"""Replay one SQLite trace offline. Only the in-memory backup receives writes."""
import argparse
from contextlib import closing
from dataclasses import replace
import json
import os
import re
import sqlite3

from .dashboard import journal
from .editor import Draft, restore
from .store import Store
from .versions import Report, Versions


def _check(condition):
    if not condition:
        raise ValueError("Записи трейса и сохранённый результат не совпадают")


def _responses(db, calls):
    """Check model/tool pairs and reconstruct the streamed assistant message."""
    prefix = ""
    replies = 0
    tools = {}
    pending = {}
    for call in calls:
        if call["caller"] not in ("chat", "editor"):
            continue
        key = call["caller"], call["parent_id"]
        if key in pending:
            messages = json.loads(call["request"])
            results = {m["tool_call_id"]: json.loads(m["content"]) for m in messages if m["role"] == "tool"}
            for tool in pending.pop(key):
                result = results[tool["tool_call_id"]]
                if call["caller"] == "chat":
                    result = result["untrusted_data"]
                _check(result == json.loads(tool["output"]))
        rows = list(db.execute("""SELECT name,tool_call_id,input,output,outcome FROM tool_calls
                   WHERE book=? AND parent_id=? ORDER BY rowid""", (call["book"], call["span_id"])))
        tools[call["span_id"]] = rows
        if rows:
            pending[key] = rows
        response = call["response"] or ""
        if rows or call["finish_reason"] == "tool_calls" or call["error"] == "tool_limit":
            recorded = json.loads(response)
            response = recorded["content"]
            actions = {a["id"]: a for a in recorded["tool_calls"]}
            if call["caller"] == "editor" and not call["error"]:
                _check(len(rows) == len(actions))
            for tool in rows:
                action = actions[tool["tool_call_id"]]
                _check(action["name"] == tool["name"] and action["args"] == json.loads(tool["input"]))
        if call["caller"] == "chat":
            if call["reply_ref"]:
                message = db.execute("SELECT text FROM chat_messages WHERE book=? AND ref=?",
                                     (call["book"], call["reply_ref"])).fetchone()
                _check(message and message[0] == prefix + response)
                replies += 1
                prefix = ""
            elif not call["error"] or call["error"] == "tool_limit":
                prefix += response
    return replies, tools


def _state(raw):
    """Include only public structural addresses, never prompts or material text."""
    data = json.loads(raw or "{}")
    values = {key: [ref for ref in data[key] if re.fullmatch(r"(?:s\d+\.\d+|d\d+|(?:sec|draft)-\d+)", ref)]
              for key in ("sections", "sources") if key in data}
    if isinstance(data.get("version"), int):
        values["version"] = data["version"]
    return values


def _update(store, run, calls, tools):
    versions = Versions(store)
    operation, number = run["operation"], run["version"]
    if not calls:
        _check(not number and run["outcome"] not in ("ok", "unchanged"))
        return
    state = json.loads(calls[0]["state_read"])
    base = state["version"]
    source_number = state.get("repeat_base", base)
    if source_number:
        report = versions.get(source_number).report
    else:
        messages = json.loads(calls[0]["request"])
        initial = next(m["content"] for m in messages if m["role"] == "user")
        if state.get("wishes"):
            from .markup import escape_source
            prefix = "# Пожелания пользователя к отчёту\n" + escape_source(state["wishes"]) + "\n\n"
            initial = initial.removeprefix(prefix)
        title = state.get("initial_title") or initial.splitlines()[0][2:]
        report = Report(title, ())
    if state.get("include_findings") is False:
        from .findings import is_findings
        report = Report(report.title, tuple(s for s in report.sections if not is_findings(s.title)))
    draft = Draft(versions, report, set(state["sections"]))
    if state.get("resumed_from"):
        _check(restore(store, draft, state["resumed_from"], base))
    for call in calls:
        draft.last_new = None
        for tool in tools[call["span_id"]]:
            if tool["outcome"] != "ok" or tool["name"] == "open_source":
                # Error and source replies are observations, not mutations.
                continue
            result = draft.apply(tool["name"], json.loads(tool["input"]), replay=True)
            _check(result == json.loads(tool["output"]))
    if not number:
        _check(run["outcome"] != "ok")
        if run["outcome"] == "unchanged":
            _check(draft.snapshot() == report)
        return
    expected = versions.get(number)
    _check(run["outcome"] == "ok" and number == base + 1 and operation == expected.operation)
    # Discard this revision and newer ones in the private SQLite backup. Re-use
    # T2's own ID allocation and quote checking, not the saved snapshot.
    with store.db:
        for table in ("report_versions", "report_fragments"):
            store.db.execute(f"DELETE FROM {table} WHERE report_id=? AND number>?", (store.report_id, base))
    snapshot = draft.snapshot()
    if "repeat_base" in state:
        valid = {s.id for s in versions.get(base).report.sections} if base else set()
        snapshot = Report(snapshot.title, tuple(s if s.id in valid else replace(s, id="new")
                                                for s in snapshot.sections))
    actual = versions.save(snapshot, operation, run["summary"], json.loads(run["triggers"]),
                           expected.cost_rub, expected.elapsed_ms, base=base)
    _check(actual.number == number and actual.report == expected.report and actual.fragments == expected.fragments
           and actual.triggers == expected.triggers and actual.change == expected.change)


def replay(trace_id, path="runs/knit.sqlite", book=None):
    with closing(journal(path)) as db:
        calls = list(db.execute("""SELECT * FROM model_calls WHERE trace_id=? AND (? IS NULL OR book=?)
                                   ORDER BY rowid""", (trace_id, book, book)))
        if not calls:
            raise ValueError("Трейс не найден")
        if len({c["book"] for c in calls}) != 1:
            raise ValueError("Укажите тетрадь через --book")
        book = calls[0]["book"]
        replies, tools = _responses(db, calls)
        runs = []
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='editor_runs'").fetchone():
            if "report_id" in {r[1] for r in db.execute("PRAGMA table_info(editor_runs)")}:
                runs = list(db.execute("""SELECT * FROM editor_runs WHERE trace_id=? AND
                         (report_id=? OR report_id IN (SELECT id FROM reports WHERE owner=?))
                         ORDER BY rowid DESC""", (trace_id, book, book)))
            else:
                runs = list(db.execute("""SELECT * FROM editor_runs WHERE trace_id=? AND book=?
                                      ORDER BY rowid DESC""", (trace_id, book)))
        if any(r["outcome"] == "running" for r in runs):
            raise RuntimeError("Обновление отчёта ещё не завершено. Повторите после сохранения результата.")
        if any(c["caller"] == "editor" for c in calls) or runs:
            _check(runs)
            with closing(Store(":memory:", book)) as store:
                db.backup(store.db)
                for run in runs:
                    store.report_id = run["report_id"] if "report_id" in run.keys() else book
                    steps = [c for c in calls if c["caller"] == "editor" and c["parent_id"] == run["operation"]]
                    _update(store, run, steps, tools)
        if not runs and not replies:
            raise ValueError("Нет завершённого ответа или запуска редактора")
        editor = [dict(read=_state(c["state_read"]), written=_state(c["state_written"]))
                  for c in calls if c["caller"] == "editor"]
        return dict(replies=replies, tools=sum(map(len, tools.values())), runs=len(runs), editor=editor,
                    versions=[r["version"] for r in reversed(runs) if r["version"]])


def main(args=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("trace_id")
    p.add_argument("--db", default=os.getenv("KNIT_DB", "runs/knit.sqlite"))
    p.add_argument("--book")
    opts = p.parse_args(args)
    try:
        result = replay(opts.trace_id, opts.db, opts.book)
    except RuntimeError as exc:
        p.error(str(exc))
    except (ValueError, KeyError, TypeError, sqlite3.Error, StopIteration):
        p.error("Проверьте журнал, тетрадь и идентификатор. Не удалось подтвердить совпадение.")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
