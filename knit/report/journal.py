# SPDX-License-Identifier: AGPL-3.0-only
"""Shared fields for model and tool rows. Only allow-listed metadata enters SQLite."""
import hashlib
import json
import sqlite3
import os
from uuid import uuid4

COLUMNS = dict(trace_id="TEXT", span_id="TEXT", parent_id="TEXT", kind="TEXT", prompt_sha="TEXT",
               temperature="REAL", max_tokens="INTEGER", ttft_ms="INTEGER", state_read="TEXT",
               state_written="TEXT", outcome="TEXT", started_ms="INTEGER")


def migrate(db):
    for table in ("model_calls", "tool_calls"):
        fields = dict(COLUMNS)
        if table == "model_calls":
            fields.update(finish_reason="TEXT", tools="TEXT", stage="TEXT",
                          cached_tokens="INTEGER", balance_rub="REAL")
        else:
            fields.update(tool_call_id="TEXT", model="TEXT", input_tokens="INTEGER", output_tokens="INTEGER",
                          reasoning_tokens="INTEGER", cost_rub="REAL")
        existing = {c[1] for c in db.execute(f"PRAGMA table_info({table})")}
        for name, kind in fields.items():
            if name not in existing:
                try:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
                except sqlite3.OperationalError:
                    if name not in {c[1] for c in db.execute(f"PRAGMA table_info({table})")}:
                        raise


def outcome(error):
    if not error:
        return "ok"
    if "timeout" in error.lower():
        return "timeout"
    if error in ("content_filter", "refusal"):
        return "refusal"
    if error in ("length", "budget", "tool_limit"):
        return error
    return "error"


def pack(data):
    value = json.dumps(data, ensure_ascii=False)
    secret = os.getenv("KNIT_API_KEY")
    return value.replace(secret, "[redacted]") if secret and len(secret) > 5 else value


def metadata(trace_id, messages, *, temperature, max_tokens, started_ms, parent_id=None):
    prompt = messages[0]["content"] if messages and messages[0]["role"] == "system" else ""
    return dict(trace_id=trace_id, span_id=uuid4().hex, parent_id=parent_id or trace_id,
                prompt_sha=hashlib.sha256(prompt.encode()).hexdigest(), temperature=temperature,
                max_tokens=max_tokens, started_ms=started_ms)


def insert(db, table, **row):
    db.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
               tuple(row.values()))
