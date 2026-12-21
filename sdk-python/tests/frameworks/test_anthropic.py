"""Anthropic tool runner adapter against the real SDK (17.6), with a mocked API."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

pytest.importorskip("anthropic")

import httpx2 as httpx
from anthropic import Anthropic
from anthropic.lib.tools import ToolError, beta_tool

from reinly import Reinly, actions
from reinly.actions import Action
from reinly.adapters.anthropic import govern_beta_tool
from reinly.adapters.base import GovernanceHalt
from reinly.adapters.conformance import check_adapter
from reinly.testing import MockReinlyServer


def wrap(client: Reinly, func: Callable[..., Any], build: Callable[..., Action], mode: Any) -> Any:
    @beta_tool
    def shell(command: str) -> str:
        """Run a shell command.

        Args:
            command: The command line.
        """
        return str(func(command=command))

    return govern_beta_tool(client, shell, build, mode=mode)


def invoke(wrapped: Any, arguments: dict[str, Any]) -> tuple[str, Any]:
    try:
        return "ok", wrapped.call(arguments)
    except ToolError as refused:
        return "refused", str(refused.content if hasattr(refused, "content") else refused)
    except GovernanceHalt as halt:
        raise halt.error from halt


def test_anthropic_adapter_conforms() -> None:
    check_adapter(wrap, invoke)


def test_schema_is_kept() -> None:
    @beta_tool
    def deploy(service: str, version: str) -> str:
        """Deploy a service.

        Args:
            service: Which service.
            version: Which version.
        """
        return "ok"

    with MockReinlyServer() as server:
        client = Reinly(server.url, server.api_key, environment="test", enforcement="advisory")
        governed = govern_beta_tool(client, deploy, lambda **kw: actions.terminal(shell="deploy"))
    assert governed.to_dict() == deploy.to_dict()


def message(content: list[dict[str, Any]], stop: str) -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-test",
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


def fake_api(replies: list[dict[str, Any]], seen: list[Any]) -> Anthropic:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=replies.pop(0))

    return Anthropic(
        api_key="test-not-a-key", http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )


def runner(reinly: Reinly, api: Anthropic, ran: list[str]) -> Any:
    @beta_tool
    def delete_path(path: str) -> str:
        """Delete a file.

        Args:
            path: The file.
        """
        ran.append(path)
        return "deleted"

    safe = govern_beta_tool(reinly, delete_path, lambda path: actions.file_delete("ws", path))
    return api.beta.messages.tool_runner(
        model="claude-test",
        max_tokens=100,
        tools=[safe],
        messages=[{"role": "user", "content": "tidy up"}],
    )


TOOL_USE = message(
    [{"type": "tool_use", "id": "tu_1", "name": "delete_path", "input": {"path": "old.log"}}],
    "tool_use",
)
DONE = message([{"type": "text", "text": "done"}], "end_turn")


def test_runner_returns_refusals_as_tool_errors() -> None:
    ran: list[str] = []
    seen: list[Any] = []
    with MockReinlyServer(decide=lambda _a: "deny") as server:
        reinly = Reinly(server.url, server.api_key, environment="test", enforcement="advisory")
        final = runner(reinly, fake_api([TOOL_USE, DONE], seen), ran).until_done()
    assert final.content[0].text == "done"
    assert ran == []
    result = seen[-1]["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and result["is_error"] is True
    assert "Do not retry" in json.dumps(result)


def test_runner_stops_when_reinly_is_down() -> None:
    ran: list[str] = []
    seen: list[Any] = []
    with MockReinlyServer() as server:
        reinly = Reinly(
            server.url, server.api_key, environment="test", enforcement="advisory", max_retries=0
        )
        server.fail_next(50, 503)
        with pytest.raises(GovernanceHalt):
            runner(reinly, fake_api([TOOL_USE, DONE], seen), ran).until_done()
    assert ran == []
    assert len(seen) == 1  # the error never went back to the model
