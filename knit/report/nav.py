# SPDX-License-Identifier: AGPL-3.0-only
"""Read models for the three sections below Chainlit's thread history."""
from contextlib import closing
from urllib.parse import quote

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from . import claims, findings
from .store import Store


def _report_url(report_id):
    return "/report/" + quote(report_id, safe="")


def _entry(store, item, titles):
    from .web import message_link
    key = item["report_id"]
    result = {k: item[k] for k in ("id", "report_id", "text", "kind", "status", "version", "updated")}
    result["title"] = titles.get(key, "")
    if item["version"] and key in titles:
        result["url"] = f'{_report_url(key)}/{item["version"]}#{item["section"]}'
    else:
        ref = next((r for r in item["refs"] if r.startswith("s")), None)
        if ref:
            result["url"] = message_link(store, ref)[0]
    return result


def _disputes(store):
    """Only journals with a core evidence ledger have source disputes."""
    db = store.memory.db
    if not db.execute("PRAGMA table_info(decisions)").fetchone():
        return [], []
    from knit.research import EvidenceView
    evidence = EvidenceView(store.memory)
    url = _report_url(store.book) + "/facts"
    waiting = [dict(text=f"{subject} · {key}", url=url)
               for (subject, key), facts in evidence.groups().items()
               if evidence.resolve(facts)["status"] == "conflict"]
    history = [dict(text=f"{subject} · {key} — {value}", reason=reason, updated=when, url=url)
               for subject, key, value, reason, when in db.execute("""
                   SELECT f.subject,f.key,f.value,d.reason,d.decided FROM decisions d
                   JOIN facts f ON f.book=d.book AND f.id=d.winner
                   WHERE d.book=? ORDER BY d.rowid DESC""", (store.book,))]
    return waiting, history


def snapshot(store, thread):
    from . import reports as catalog
    reports = catalog.list_reports(store)
    current = catalog.for_thread(store, thread) if thread else None
    titles = {r["id"]:r["title"] for r in reports}
    latest = {r["id"]:r["version"] for r in reports}
    accepted = [_entry(store, row, titles) for row in reversed(claims.rows(store))]
    rejected = [_entry(store, row, titles) for row in claims.rows(store, "rejected") if row["kind"]=="finding"]
    history = rejected + [r for r in accepted if r["kind"]=="finding"]
    pending = {}
    if reports and findings.options(store)[0]:
        for row in claims.rows(store, "proposed"):
            key = row["report_id"]
            if key not in titles:
                continue
            if row["version"] != latest[key]:
                continue
            group = pending.setdefault(key, dict(report_id=key, title=titles[key], version=latest[key], items=[]))
            group["items"].append(dict(id=row["id"], text=row["text"]))
    conflicts, choices = _disputes(store)
    return dict(reports=[dict(r, url=_report_url(r["id"])) for r in reports], current=current,
                notes=[r for r in accepted if r["kind"]!="decision"],
                decisions=[r for r in accepted if r["kind"]=="decision"], choices=choices, conflicts=conflicts,
                history=sorted(history, key=lambda x:x["updated"], reverse=True),
                pending=list(pending.values()))


def change(store, body):
    if not isinstance(body, dict):
        raise ValueError("Ожидалось действие.")
    action = body.get("action")
    if action == "revoke" and type(body.get("id")) is int and 0 < body["id"] < 2**63:
        claims.revoke(store, body["id"])
        return
    key = body.get("report_id")
    if not isinstance(key, str) or not key:
        raise ValueError("Выберите отчёт.")
    from . import reports as catalog
    catalog.select(store, key)
    if action == "rename" and isinstance(body.get("title"), str) and body["title"].strip():
        catalog.rename(store, key, body["title"].strip())
    elif action == "archive":
        catalog.archive(store, key)
    elif action == "decide":
        findings.decide(store, body.get("version"), body.get("shown"), body.get("selected"))
    else:
        raise ValueError("Проверьте выбранное действие.")


def install(routes):
    # Register before /knit/{action}, sharing the same owner, Origin and cookie checks.
    @routes.api_route("/knit/nav", methods=["GET","POST"])
    async def navigation(request: Request, thread: str = ""):
        with closing(Store()) as store:
            try:
                if request.method == "POST":
                    change(store, await request.json())
                return JSONResponse(snapshot(store, thread), headers={"Cache-Control":"no-store"})
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
