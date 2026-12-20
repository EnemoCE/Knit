# SPDX-License-Identifier: AGPL-3.0-only
"""Read-only MCP adapter for a single notebook."""
import argparse
from contextlib import closing
from pathlib import Path
from sqlite3 import Error

from mcp.server.fastmcp import FastMCP

from .memory import Memory
from .search import answer


def make_server(db, book):
    server = FastMCP("Knit")

    @server.tool()
    def search(question: str) -> dict[str, object]:
        """Find up to three literal excerpts in the active notebook."""
        if not 0 < len(question.strip()) <= 2000:
            raise ValueError("invalid_question")
        try:
            with closing(Memory(db, book)) as memory:
                result = answer(memory, question, mode="system", limit=3)
        except Error:
            raise ValueError("storage_error") from None
        return result

    @server.tool()
    def history(source: str) -> dict[str, object]:
        """List the last ten stored versions of a source by exact name."""
        try:
            with closing(Memory(db, book)) as memory:
                versions = memory.history(source)
        except Error:
            raise ValueError("storage_error") from None
        return {"source": source, "versions": [
            {"version": v, "characters": len(body)} for v, body in versions[-10:]]}

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="knit.sqlite", type=Path)
    parser.add_argument("--book", default="demo")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("Import a document with python -m knit add first")
    make_server(args.db, args.book).run(transport="stdio")
