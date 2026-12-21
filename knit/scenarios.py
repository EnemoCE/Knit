# SPDX-License-Identifier: AGPL-3.0-only
"""Scenario playback over a throwaway in-memory notebook."""
from .memory import Memory
from .search import answer

OPS = ("add", "ask", "fail", "budget")


def play(steps, mode="baseline"):
    """Replay scenario steps against a fresh Memory(':memory:', 'dev').

    Each step is a dict keyed by "op":
    add    stores (name, body); result status "added" carries the version.
    ask    queries the search engine; result status "answer" carries the
           answer text and citations.
    fail   simulates a read failure; result status "tool_error"; the next
           step is still executed.
    budget signals exhaustion; result status "budget_exhausted" and playback
           stops, dropping every remaining step.

    Unknown ops raise ValueError. The memory is always closed before
    returning, and every call starts from a clean notebook.
    """
    results = []
    memory = Memory(":memory:", "dev")
    try:
        for index, step in enumerate(steps):
            op = step.get("op") if isinstance(step, dict) else None
            if op not in OPS:
                raise ValueError(f"unknown step op: {op!r}")
            if op == "add":
                version = memory.put(step["name"], step["body"])
                results.append(dict(step=index, op=op, status="added",
                                    version=version))
            elif op == "ask":
                result = answer(memory, step["question"], mode=mode)
                results.append(dict(step=index, op=op, status="answer",
                                    answer_status=result["status"],
                                    answer=result["answer"],
                                    citations=result["citations"]))
            elif op == "fail":
                results.append(dict(step=index, op=op, status="tool_error"))
            else:  # budget: exhaustion stops the playback
                results.append(dict(step=index, op=op,
                                    status="budget_exhausted"))
                break
    finally:
        memory.close()
    return results
