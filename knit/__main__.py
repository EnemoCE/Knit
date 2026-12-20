# SPDX-License-Identifier: Apache-2.0
"""Knit CLI. Licensed under Apache-2.0."""
import argparse
import json
import sqlite3
from pathlib import Path
from .memory import Memory
from .search import answer
from .bench import run


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="knit.sqlite")
    parser.add_argument("--book", default="demo")
    parser.add_argument("--mode", choices=["baseline", "system"], default="baseline")
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("bench")
    commands.add_parser("add").add_argument("path", type=Path)
    commands.add_parser("ask").add_argument("question")
    commands.add_parser("history").add_argument("name")
    args = parser.parse_args()
    try:
        if args.cmd == "bench":
            result = run(args.mode)
        else:
            mem = Memory(args.db, args.book)
            try:
                if args.cmd == "add":
                    result = dict(source=args.path.name, version=mem.put(
                        args.path.name, args.path.read_text(encoding="utf-8")))
                elif args.cmd == "history":
                    result = mem.history(args.name)
                else:
                    result = answer(mem, args.question, args.mode)
            finally:
                mem.close()
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
