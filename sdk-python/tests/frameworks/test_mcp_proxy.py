"""MCP proxy mode against real MCP servers and clients (17.7)."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("mcp")

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session

from reinly import Reinly, actions
from reinly.mcp_proxy import HALT_MESSAGE, McpProxy, connect_upstream
from reinly.testing import MockReinlyServer

UPSTREAM = Path(__file__).parent / "mcp_upstream" / "notes_server.py"


def notes(tmp_path: Path) -> Path:
    (tmp_path / "todo.md").write_text("ship it\n")
    (tmp_path / "old.md").write_text("stale\n")
    return tmp_path


def deny_deletes(action: dict[str, Any]) -> Any:
    return "deny" if action["target"]["resource"].endswith("/delete_note") else "allow"


async def through_proxy(
    proxy: McpProxy, directory: Path, calls: list[tuple[str, dict[str, Any]]]
) -> Any:
    command = [sys.executable, str(UPSTREAM), str(directory)]
    async with connect_upstream(command) as upstream:
        server = proxy.server(upstream)
        async with create_connected_server_and_client_session(server) as client:
            tools = await client.list_tools()
            results = [await client.call_tool(name, args) for name, args in calls]
            return tools, results


def text(result: Any) -> str:
    return "".join(getattr(c, "text", "") for c in result.content)


def test_lists_upstream_tools_and_governs_calls(tmp_path: Path) -> None:
    directory = notes(tmp_path)
    with MockReinlyServer(decide=deny_deletes) as server:
        reinly = Reinly(server.url, server.api_key, environment="test", enforcement="advisory")
        tools, (read, delete) = asyncio.run(
            through_proxy(
                McpProxy(reinly, "notes"),
                directory,
                [("read_note", {"name": "todo.md"}), ("delete_note", {"name": "old.md"})],
            )
        )
        proposed = [a["payload"] for a in server.actions.values()]
        reports = server.reports
    assert sorted(t.name for t in tools.tools) == ["delete_note", "read_note"]
    assert not read.isError and text(read) == "ship it\n"
    assert delete.isError and "Do not retry" in text(delete)
    assert (directory / "old.md").exists()
    assert proposed[0]["type"] == "other"
    assert proposed[0]["target"] == {"kind": "other", "resource": "mcp:notes/read_note"}
    assert proposed[0]["parameters"] == {"operation": "read_note", "arguments": {"name": "todo.md"}}
    assert proposed[0]["context"]["mcp_server"] == "notes"
    assert [r["status"] for r in reports] == ["succeeded"]


def test_custom_mapping_to_typed_actions(tmp_path: Path) -> None:
    directory = notes(tmp_path)

    def build(tool: str, arguments: dict[str, Any]) -> Any:
        if tool == "delete_note":
            return actions.file_delete("notes", arguments["name"])
        return actions.file_read("notes", arguments["name"])

    deny_file_deletes = lambda a: "deny" if a["type"] == "file_delete" else "allow"  # noqa: E731
    with MockReinlyServer(decide=deny_file_deletes) as server:
        reinly = Reinly(server.url, server.api_key, environment="test", enforcement="advisory")
        _, (delete,) = asyncio.run(
            through_proxy(
                McpProxy(reinly, "notes", build=build),
                directory,
                [("delete_note", {"name": "old.md"})],
            )
        )
        types = [a["payload"]["type"] for a in server.actions.values()]
    assert delete.isError
    assert types == ["file_delete"]
    assert (directory / "old.md").exists()


def test_outage_fails_closed(tmp_path: Path) -> None:
    directory = notes(tmp_path)
    with MockReinlyServer() as server:
        reinly = Reinly(
            server.url, server.api_key, environment="test", enforcement="advisory", max_retries=0
        )
        server.fail_next(50, 503)
        _, (delete,) = asyncio.run(
            through_proxy(
                McpProxy(reinly, "notes"), directory, [("delete_note", {"name": "old.md"})]
            )
        )
    assert delete.isError and text(delete) == HALT_MESSAGE
    assert (directory / "old.md").exists()


def test_command_line_proxy_over_stdio(tmp_path: Path) -> None:
    """The real thing: a client starts ``reinly-mcp-proxy``, which starts the real server."""
    directory = notes(tmp_path)

    async def session() -> Any:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "reinly.mcp_proxy", "--name", "notes", "--", sys.executable, str(UPSTREAM)],
            env={
                **os.environ,
                "REINLY_BASE_URL": server.url,
                "REINLY_API_KEY": server.api_key,
                "REINLY_ENV": "test",
                "NOTES_DIR": str(directory),
                "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
            },
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
            await client.initialize()
            return [
                await client.call_tool("read_note", {"name": "todo.md"}),
                await client.call_tool("delete_note", {"name": "old.md"}),
            ]

    with MockReinlyServer(decide=deny_deletes) as server:
        read, delete = asyncio.run(asyncio.wait_for(session(), 60))
    assert text(read) == "ship it\n"
    assert delete.isError
    assert (directory / "old.md").exists()


def test_upstream_does_not_get_the_reinly_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}

    class Params:
        def __init__(self, **kwargs: Any) -> None:
            seen.update(kwargs)
            raise RuntimeError("stop here")

    monkeypatch.setenv("REINLY_API_KEY", "rk_fake_not_a_key")
    fake = "fake-upstream-value"
    monkeypatch.setenv("UPSTREAM_TOKEN", fake)
    monkeypatch.setattr("mcp.StdioServerParameters", Params)

    async def open_it() -> None:
        async with connect_upstream(["server"]):
            pass

    with pytest.raises(RuntimeError, match="stop here"):
        asyncio.run(open_it())
    assert "REINLY_API_KEY" not in seen["env"]
    assert seen["env"]["UPSTREAM_TOKEN"] == fake
