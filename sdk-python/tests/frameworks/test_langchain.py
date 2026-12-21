"""LangChain adapter against real langchain-core (12.2.2, checked by 17.12)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

pytest.importorskip("langchain_core")

from langchain_core.tools import tool

from reinly import Reinly
from reinly.actions import Action
from reinly.adapters.conformance import check_adapter
from reinly.adapters.langchain import govern_tool


def wrap(client: Reinly, func: Callable[..., Any], build: Callable[..., Action], mode: Any) -> Any:
    @tool
    def shell(command: str) -> str:
        """Run a shell command."""
        return str(func(command=command))

    return govern_tool(client, shell, build, mode=mode)


def invoke(wrapped: Any, arguments: dict[str, Any]) -> tuple[str, Any]:
    result = wrapped.invoke(arguments)  # handle_tool_error turns refusals into text
    return ("refused", result) if "not retry" in str(result).lower() else ("ok", result)


def test_langchain_adapter_conforms_with_real_langchain() -> None:
    check_adapter(wrap, invoke)


def test_schema_is_kept() -> None:
    @tool
    def deploy(service: str, version: str) -> str:
        """Deploy a service."""
        return "ok"

    from reinly import actions
    from reinly.testing import MockReinlyServer

    with MockReinlyServer() as server:
        client = Reinly(server.url, server.api_key, environment="test", enforcement="advisory")
        governed = govern_tool(client, deploy, lambda **_kw: actions.terminal("deploy"))
    assert governed.name == "deploy"
    assert governed.args == deploy.args
