"""MCP proxy mode (17.7): govern every tool call an agent makes to an MCP server.

Point the agent's MCP client at the proxy instead of the real server. The proxy starts (or
connects to) the real server, lists its tools unchanged, and sends each ``tools/call`` to
Reinly first::

    pip install "reinly[mcp]"
    export REINLY_BASE_URL=... REINLY_API_KEY=... REINLY_ENV=production
    reinly-mcp-proxy --name github -- npx -y @modelcontextprotocol/server-github
    reinly-mcp-proxy --name tickets --url https://mcp.example.com/mcp

In a client's MCP configuration (Claude Desktop, Cursor, an Agents SDK ``MCPServerStdio``)
use ``reinly-mcp-proxy`` as the command, with the arguments above.

Each call becomes an ``other`` action on ``mcp:<name>/<tool>`` with the tool's arguments,
so policies can match on that resource (``mcp:github/*``, ``mcp:github/delete_*``). Pass
``build`` to :class:`McpProxy` to map tools to specific action types instead (a filesystem
server's ``write_file`` as ``file_write``, say).

* **Allowed**: the call goes to the real server and its result comes back unchanged; the
  outcome is reported to Reinly.
* **Refused or needs approval and rejected**: the real server is not called; the agent gets
  an ``isError`` result with a short "do not retry" message.
* **Reinly unavailable**: the real server is not called; the agent gets an ``isError`` result
  saying governance is unavailable and to stop. MCP gives a server no way to end the
  client's run, so the message is the stop signal; every governed call keeps failing closed
  while Reinly is down.

The proxy is advisory enforcement: it governs what goes *through* it. Give agents only the
proxy in their MCP configuration, and keep the real server's credentials (e.g. its tokens in
``env``) out of the agent's reach. The upstream command inherits the proxy's environment
except ``REINLY_*`` variables, so the agent's Reinly key isn't handed to the real server.
Only tools are proxied; resources and prompts aren't exposed. Approvals can take minutes:
raise the client's MCP request timeout if needed.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from reinly import actions
from reinly.actions import Action
from reinly.adapters.base import HALT_ERRORS, AsyncGovernedTool, rejection_message
from reinly.client import Reinly
from reinly.errors import ActionRejected

HALT_MESSAGE = (
    "Reinly governance is unavailable, so this tool call was not made. "
    "Stop now: do not retry and do not try another way."
)


def default_action(server: str) -> Callable[[str, dict[str, Any]], Action]:
    """``other`` action on ``mcp:<server>/<tool>`` carrying the tool's arguments."""

    def build(tool: str, arguments: dict[str, Any]) -> Action:
        return actions.other(f"mcp:{server}/{tool}", tool, arguments)

    return build


def _require_mcp() -> Any:
    try:
        import mcp
    except ImportError as error:  # pragma: no cover - exercised without the extra
        raise ImportError('MCP proxy mode needs the MCP SDK: pip install "reinly[mcp]"') from error
    return mcp


@dataclass
class McpProxy:
    """Governs ``tools/call`` between an MCP client and one upstream MCP server."""

    reinly: Reinly
    name: str
    build: Callable[[str, dict[str, Any]], Action] | None = None
    timeout: float | None = None

    async def call(self, upstream: Any, tool: str, arguments: dict[str, Any]) -> Any:
        """Govern one call; returns the MCP ``CallToolResult`` to send to the client."""
        from mcp import types

        build = self.build or default_action(self.name)
        action = build(tool, arguments).with_context(mcp_server=self.name)

        async def forward(**_kwargs: Any) -> Any:
            return await upstream.call_tool(tool, arguments)

        governed = AsyncGovernedTool(
            self.reinly, tool, forward, lambda **_kw: action, mode="advisory", timeout=self.timeout
        )

        def error(text: str) -> Any:
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=text)], isError=True
            )

        try:
            return await governed(**arguments)
        except ActionRejected as refused:
            return error(rejection_message(refused))
        except HALT_ERRORS:
            return error(HALT_MESSAGE)

    def server(self, upstream: Any) -> Any:
        """A low-level MCP server that lists the upstream's tools and governs their calls."""
        _require_mcp()
        from mcp.server.lowlevel import Server

        server: Any = Server(f"reinly-{self.name}")

        @server.list_tools()  # type: ignore[untyped-decorator]
        async def list_tools() -> Any:
            return (await upstream.list_tools()).tools

        @server.call_tool(validate_input=False)  # type: ignore[untyped-decorator]
        async def call_tool(tool: str, arguments: dict[str, Any]) -> Any:
            return await self.call(upstream, tool, arguments)

        return server

    async def serve(self, upstream: Any, read_stream: Any, write_stream: Any) -> None:
        server = self.server(upstream)
        await server.run(read_stream, write_stream, server.create_initialization_options())


@contextlib.asynccontextmanager
async def connect_upstream(
    command: Sequence[str] | None = None, url: str | None = None, env: dict[str, str] | None = None
) -> AsyncIterator[Any]:
    """An initialised ``ClientSession`` to the real server (a command over stdio, or a URL)."""
    _require_mcp()
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    if url:
        from mcp.client.streamable_http import streamablehttp_client

        transport: Any = streamablehttp_client(url)
    elif command:
        if env is None:  # the proxy's environment (server tokens), minus Reinly's own key
            env = {k: v for k, v in os.environ.items() if not k.startswith("REINLY_")}
        params = StdioServerParameters(command=command[0], args=list(command[1:]), env=env)
        transport = stdio_client(params)
    else:
        raise ValueError("give the upstream server's command or URL")
    async with transport as streams, ClientSession(streams[0], streams[1]) as session:
        await session.initialize()
        yield session


async def run_stdio(proxy: McpProxy, command: Sequence[str] | None, url: str | None) -> None:
    """Serve ``proxy`` on this process's stdin/stdout."""
    _require_mcp()
    from mcp.server.stdio import stdio_server

    async with connect_upstream(command, url) as upstream, stdio_server() as (read, write):
        await proxy.serve(upstream, read, write)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="reinly-mcp-proxy",
        description="Govern an MCP server's tool calls with Reinly. Reinly settings come from "
        "REINLY_* environment variables.",
    )
    parser.add_argument("--name", required=True, help="Short server name used in resources")
    parser.add_argument("--url", help="Upstream MCP server URL (streamable HTTP)")
    parser.add_argument("--timeout", type=float, help="Seconds to wait for a human approval")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- upstream command and args")
    args = parser.parse_args(argv)
    command = [c for c in args.command if c != "--"] or None
    if not command and not args.url:
        parser.error("give the upstream server's command after --, or --url")
    reinly = Reinly.from_env(framework="mcp", enforcement="advisory")
    try:
        asyncio.run(run_stdio(McpProxy(reinly, args.name, timeout=args.timeout), command, args.url))
    finally:
        reinly.close()


if __name__ == "__main__":  # pragma: no cover
    main()
