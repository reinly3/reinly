"""CrewAI adapter against the real framework (17.1). Runs in the adapter compatibility job."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

pytest.importorskip("crewai")

from crewai.tools import BaseTool, tool

from reinly import Reinly, actions
from reinly.actions import Action
from reinly.adapters.base import GovernanceHalt
from reinly.adapters.conformance import check_adapter
from reinly.adapters.crewai import CrewAIAdapter, govern_tool
from reinly.testing import MockReinlyServer


def as_crewai_tool(func: Callable[..., Any]) -> BaseTool:
    @tool("shell")
    def shell(command: str) -> str:
        """Run a shell command."""
        return str(func(command=command))

    return shell


def wrap(client: Reinly, func: Callable[..., Any], build: Callable[..., Action], mode: Any) -> Any:
    return govern_tool(client, as_crewai_tool(func), build, mode=mode)


def invoke(wrapped: Any, arguments: dict[str, Any]) -> tuple[str, Any]:
    try:
        result = wrapped.run(**arguments)
    except GovernanceHalt as halt:
        raise halt.error from halt  # the conformance suite expects the SDK error
    if isinstance(result, str) and "do not retry" in result.lower():
        return "refused", result
    return "ok", result


def test_crewai_adapter_conforms() -> None:
    check_adapter(wrap, invoke)


def test_keeps_name_description_and_schema_and_never_caches() -> None:
    original = as_crewai_tool(lambda command: command)
    with MockReinlyServer() as server:
        client = Reinly(server.url, server.api_key, environment="test", enforcement="advisory")
        governed = CrewAIAdapter(client).wrap(
            original, lambda command: actions.terminal(shell=command)
        )
        assert governed.name == original.name
        assert governed.description == original.description
        assert governed.args_schema.model_json_schema() == original.args_schema.model_json_schema()
        assert governed.cache_function({"command": "ls"}, "x") is False
        assert isinstance(governed, BaseTool)


def test_halt_is_not_swallowed_by_crewai_structured_tool() -> None:
    """CrewAI catches Exception around tools; the halt must get through its own wrapper."""
    ran: list[str] = []
    with MockReinlyServer() as server:
        client = Reinly(
            server.url, server.api_key, environment="test", enforcement="advisory", max_retries=0
        )
        governed = wrap(
            client,
            lambda command: ran.append(command),
            lambda command: actions.terminal(shell=command),
            "advisory",
        )
        server.fail_next(10, 503)
        with pytest.raises(GovernanceHalt):
            governed.to_structured_tool().invoke({"command": "ls"})
    assert ran == []
