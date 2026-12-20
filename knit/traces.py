# SPDX-License-Identifier: AGPL-3.0-only
"""JSONL trace storage for the knit.agent CLI (задача 13 «Трассы»).

append(path, report) writes one run report as a single JSON line,
keeping only metadata: trace_id, status, events (including usage),
elapsed_ms and citation identifiers (source/version/line). Quote
texts, questions and secrets are never persisted. replay(path,
trace_id) reads a stored record back by trace_id with no network
access. Only the standard library is used, so the module imports
fine even without mcp installed.
"""
import json
from pathlib import Path

# Keys whose values are content and must never be stored.
_TEXT_KEYS = frozenset({
    "question", "query", "quote", "quotes", "text", "content",
    "body", "prompt", "answer",
})
# Substrings marking secret-looking keys (api_key, client_secret, ...).
_SECRET_HINTS = ("key", "secret", "password", "credential",
                 "authorization", "bearer")


def _is_dropped(key):
    """True if a mapping key holds content or a secret."""
    if not isinstance(key, str):
        return True
    name = key.lower()
    return name in _TEXT_KEYS or any(hint in name for hint in _SECRET_HINTS)


def _scrub(value):
    """Recursively drop texts, questions and secrets from a structure."""
    if isinstance(value, dict):
        return {key: _scrub(item) for key, item in value.items()
                if not _is_dropped(key)}
    if isinstance(value, (list, tuple)):
        return [_scrub(item) for item in value]
    return value


def _citation_ids(citations):
    """Identifiers of citations (source/version/line) without texts."""
    ids = []
    for hit in citations or []:
        if isinstance(hit, dict):
            ids.append({key: hit[key] for key in ("source", "version", "line", "id")
                        if key in hit})
    return ids


def _record(report):
    """Build the persisted record: metadata only, no content or keys."""
    if not isinstance(report, dict):
        raise ValueError("report must be a dict")
    trace_id = report.get("trace_id")
    if not isinstance(trace_id, str) or not trace_id.strip():
        raise ValueError("report must carry a non-empty trace_id")
    record = {"trace_id": trace_id, "status": report.get("status"),
              "elapsed_ms": report.get("elapsed_ms"),
              "events": _scrub(report.get("events", [])),
              "citation_ids": _citation_ids(report.get("citations"))}
    if "usage" in report:
        record["usage"] = _scrub(report["usage"])
    return record


def append(path, report):
    """Append one report as a single JSONL line; return the record."""
    record = _record(report)
    with Path(path).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def replay(path, trace_id):
    """Return the stored record for trace_id, or None. No network."""
    if not isinstance(trace_id, str) or not trace_id.strip():
        raise ValueError("trace_id must be a non-empty string")
    with Path(path).open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            if isinstance(record, dict) and record.get("trace_id") == trace_id:
                return record
    return None