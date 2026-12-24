#!/usr/bin/env python3
"""Start the Jev / InquiryOS stdio MCP server from any working directory.

MCP clients (Cursor, Claude Desktop, and others) start a server as a child
process whose working directory is often not the repository root, and some
clients ignore the "cwd" setting. Running ``python3 -m jev mcp`` then fails
with "No module named jev".

This launcher lives in ``plugin/`` inside the clone, so it can locate the
repository root from its own path, put it on ``sys.path``, and pin a relative
database path to the repository root instead of the client's working
directory. It only uses the Python standard library, speaks MCP over stdio,
and binds no network port.

Usage (absolute paths recommended in client configuration):

    python3 /path/to/jev-decision/plugin/run_mcp.py
    python3 /path/to/jev-decision/plugin/run_mcp.py --db /absolute/path/inquiryos.db

Extra arguments are passed through to ``python3 -m jev mcp``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = REPO_ROOT / "data" / "inquiryos.db"


def _anchor(path: str) -> str:
    """Resolve a relative database path against the repository root."""
    if path == ":memory:" or os.path.isabs(path):
        return path
    return str(REPO_ROOT / path)


def build_argv(argv: list[str]) -> list[str]:
    out: list[str] = []
    saw_db = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--db" and i + 1 < len(argv):
            saw_db = True
            out.extend(["--db", _anchor(argv[i + 1])])
            i += 2
            continue
        if arg.startswith("--db="):
            saw_db = True
            out.append("--db=" + _anchor(arg[len("--db="):]))
            i += 1
            continue
        out.append(arg)
        i += 1
    if not saw_db:
        env_db = os.environ.get("JEV_DB_PATH")
        out = ["--db", _anchor(env_db) if env_db else str(DEFAULT_DB), *out]
    return out


def main(argv: list[str] | None = None) -> int:
    root = str(REPO_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    from jev.mcp_server import main as mcp_main

    return mcp_main(build_argv(list(sys.argv[1:] if argv is None else argv)))


if __name__ == "__main__":
    raise SystemExit(main())
