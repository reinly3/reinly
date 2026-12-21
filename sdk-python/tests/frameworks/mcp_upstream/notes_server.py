"""A tiny upstream MCP server for the proxy tests: notes in a directory."""

import os
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP

ROOT = Path(os.environ.get("NOTES_DIR") or sys.argv[1])
mcp = FastMCP("notes")


@mcp.tool()
def read_note(name: str) -> str:
    """Read a note."""
    return (ROOT / name).read_text()


@mcp.tool()
def delete_note(name: str) -> str:
    """Delete a note."""
    (ROOT / name).unlink()
    return f"deleted {name}"


if __name__ == "__main__":
    mcp.run("stdio")
