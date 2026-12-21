# SPDX-License-Identifier: AGPL-3.0-only
"""Local notebook API. Each synchronous handler owns its SQLite connection."""

import os
import sqlite3
from contextlib import contextmanager
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .memory import Memory
from .memory_context import MemoryContext
from .research import Book

Name = Annotated[
    str, StringConstraints(min_length=1, max_length=256, pattern=r"^[^\x00-\x1f\x7f]+$")
]
Positive = Annotated[int, Field(gt=0, le=2**63 - 1)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Source(Input):
    name: Name
    body: str = Field(min_length=1, max_length=1_000_000)


class Search(Input):
    question: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=50)
    char_budget: int = Field(default=4000, ge=1, le=50000)


class Claim(Input):
    source: Name
    version: Positive
    line: Positive
    subject: Name
    mention: Name | None = None
    value_mention: Name | None = None
    key: Name
    value: Name
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    confidence: float = Field(ge=0, le=1)


class Decision(Input):
    reason: str = Field(min_length=1, max_length=1000)


def create_app(path=None, book=None):
    path = path or os.getenv("KNIT_DB", "knit.sqlite")
    book = book or os.getenv("KNIT_BOOK", "demo")
    api = FastAPI(title="Knit local API", version="1.0", docs_url=None, redoc_url=None)
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @api.middleware("http")
    async def local(request, call_next):
        if (
            request.headers.get("origin")
            or request.headers.get("sec-fetch-site") == "cross-site"
        ):
            return JSONResponse({"detail": "Use a local client"}, 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @api.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "Invalid request"}, 422)

    @contextmanager
    def connect():
        try:
            mem = Memory(path, book)
            try:
                yield mem
            finally:
                mem.close()
        except sqlite3.OperationalError as exc:
            raise HTTPException(503, "Storage unavailable") from exc
        except ValueError as exc:
            raise HTTPException(
                409, "Invalid evidence or incompatible notebook state"
            ) from exc

    @api.get("/health")
    def health():
        return {"status": "ok"}

    @api.put("/v1/sources")
    def put(data: Source):
        if not data.name.strip() or not data.body.strip():
            raise HTTPException(422, "Empty source")
        with connect() as mem:
            return {"name": data.name, "version": mem.put(data.name, data.body)}

    @api.get("/v1/sources")
    def current():
        with connect() as mem:
            return [{"name": n, "version": v, "body": b} for n, v, b in mem.current()]

    @api.get("/v1/history")
    def history(name: Name):
        with connect() as mem:
            rows = mem.history(name)
            if not rows:
                raise HTTPException(404, "Unknown source")
            return [{"version": v, "body": b} for v, b in rows]

    @api.get("/v1/citation")
    def citation(
        name: Name, version: int = Query(gt=0, le=2**63 - 1), line: int = Query(gt=0)
    ):
        with connect() as mem:
            body = dict(mem.history(name)).get(version, "")
            lines = body.splitlines()
            if line > len(lines):
                raise HTTPException(404, "Unknown citation")
            return {
                "source": name,
                "version": version,
                "line": line,
                "quote": lines[line - 1],
            }

    @api.post("/v1/search")
    def search(data: Search):
        if not data.question.strip():
            raise HTTPException(422, "Empty question")
        with connect() as mem:
            mem.db.execute("BEGIN")
            return MemoryContext(mem, data.top_k, data.char_budget).build(data.question)

    @api.post("/v1/facts")
    def confirm(data: Claim):
        with connect() as mem:
            return {"id": Book(mem).confirm(**data.model_dump())}

    @api.get("/v1/facts")
    def inspect(subject: Name, key: Name):
        with connect() as mem:
            view = Book(mem)
            mem.db.execute("BEGIN")
            return view.inspect(subject.strip(), key.strip())

    @api.post("/v1/facts/{fid}/choose")
    def choose(fid: Positive, data: Decision):
        with connect() as mem:
            return Book(mem).choose(fid, data.reason)

    @api.post("/v1/facts/{fid}/retract")
    def retract(fid: Positive):
        with connect() as mem:
            return {"changed": Book(mem).facts.retract(fid)}

    return api


app = create_app()
